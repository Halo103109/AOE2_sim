"""Native AI decisions against the Python reference, on public synthetic input only.

The comparisons need a library built from this checkout. Name it explicitly:
    SIM_NATIVE_AI_LIBRARY=/absolute/path/to/libaoes_native.so \\
        python -m unittest sim.tests.test_native_ai
Without it only the tests of the optional binding itself run.
"""
from contextlib import nullcontext, redirect_stdout
from copy import deepcopy
from dataclasses import asdict
from io import StringIO
import json
import os
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import patch

from sim import settlement
from sim.map import Grid
from sim.match import Match, openings, setup
from sim.native import ai as native, ai_check
from sim.native.ai import current_ai, use_native_ai
from sim.per import host_restart, host_services, host_snapshot
from sim.per import for_match as subset_for_match, parse
from sim.per.host_loader import load
from sim.per.host_match import Package, Schedule, ScriptMatch
from sim.per.host_vm import Machine
from sim.per.language import ScriptError
from sim.per.sources import MappingSource
from sim.rules import digest
from sim.session import codec
from sim.tests import test_host_process_restart, test_host_snapshot

LIBRARY = os.environ.get("SIM_NATIVE_AI_LIBRARY") or os.environ.get("SIM_NATIVE_LIBRARY", "")
needs_library = skipUnless(LIBRARY, "set SIM_NATIVE_AI_LIBRARY to a library built from this checkout")


def script(text, xs=""):
    source = ('(include "seat")\n' if xs else "") + text
    return load(MappingSource({"start": source.encode(), "seat.xs": xs.encode()}), "start")


def state(machine):
    """Everything a scan can change, with the insertion order of every dict."""
    s, x = machine.state, machine.state.xs
    return dict(
        goals=list(s.goals.items()), strategic=list(s.strategic.items()), timers=list(s.timers.items()),
        kinds=[type(v) for v in (s.goals, s.strategic, s.timers, s.disabled)],
        disabled=sorted(s.disabled), counters=list(s.counters.items()), tags=sorted(s.approximations),
        memory=codec.digest(host_restart._tree(s.memory)), clock=(s.roll, s.ms, s.passes), random=s.random.getstate(),
        trace=s.trace.snapshot(), values=[(k, repr(v)) for k, v in x.values.items()],
        arrays=deepcopy(x.arrays), log=bytes(x.log), messages=list(x.messages),
        reads=x.default_reads, xs_random=x.random.getstate())


def outcome(machine, ms, **options):
    try:
        f = machine.scan(ms, **options)
    except ScriptError as exc:
        result = (str(exc), exc.kind, exc.reason, exc.rule, exc.operation, exc.xs_calls)
    else:
        result = (f.fired, f.steps, f.xs_calls, f.pc, f.batched, dict(f.approximation_counts), type(f.goals),
                  f.next, f.op, f.goals is machine.state.goals, f.sn is machine.state.strategic)
    return result, state(machine)


class Fuzz:
    """Random but mostly valid programs. Bad operands and failures are part of the mix."""
    XS = """
      int total = 0; float share = 1.5; bool on = false; string label = "a"; const int FIX = 7; int list = -1;
      int fib(int n = 5) { if (n < 2) { return (n); } return (fib(n-1) + fib(n-2)); }
      float wave(float x = 0.5) { float y = sin(x) * cos(x) + sqrt(abs(x)); return (y / 3 - y % 0.7); }
      void Arrays() {
        if (list < 0) { list = xsArrayCreateInt(4, 2, "l"); }
        int i = 0;
        while (i < 6) { xsArraySetInt(list, i % 4, xsArrayGetInt(list, i) + i * total); i = i + 1; }
        xsArrayResizeInt(list, 3 + total % 4);
        total = total + xsArrayGetSize(list);
        xsSetGoal(20, xsArrayGetInt(list, 1));
      }
      int Dice() { int r = xsGetRandomNumberMax(6); total = total + r; return (r - 2); }
      bool Flag() { on = on == false; share = share * 1.1 - wave(total % 5); return (on && share > 0.0 || total > 9); }
      void Log() {
        xsSetContextPlayer(1); xsCreateFile(true); xsWriteInt(total); xsWriteInt(fib(7)); xsCloseFile();
        xsSetContextPlayer(-1); xsChatData(total); xsChatData(label); xsChatData(on);
        xsSetStrategicNumber(30, xsGetStrategicNumber(3) - 4); xsSetGoal(21, share * -10);
      }
      void Mod() { int a = xsGetGoal(3); int b = xsGetGoal(4) - 3; xsSetGoal(22, a % b); xsSetGoal(23, a / b); }
      void Broken() { total = 99; xsSetGoal(24, 1); xsArraySetInt(0, 99, 1); }
      void Chatty() { xsChatData(share); }
      void Endless() { while (true) { total = total + 1 - 1; } }
      int Text() { if (label == "a" && label != "b") { return (label < "b"); } return (+true - -FIX); }
    """
    CALLS = ("Arrays", "Dice", "Flag", "Log", "Text") * 40 + ("Mod", "Broken", "Chatty", "Endless", "fib", "None")
    SIGNS = ("==", "!=", "<", "<=", ">", ">=")
    MATH = ("=", "+", "-", "*", "/", "z/", "mod", "%*", "%/", "max", "min", "neg")

    def __init__(self, seed):
        self.r = Random(seed)

    def goal(self):
        r = self.r
        return "bad" if r.random() < .001 else r.choice(("g-one", "g-two", *map(str, range(1, 25))))

    def sn(self):
        return self.r.choice(("sn-target-player", "sn-private", "sn-other", *map(str, range(0, 12))))

    def number(self):
        r = self.r
        return r.choice(("c-five", "yes", "my-player-number", "castle-age", "2147483647", "-2147483648",
                         *map(str, range(-6, 9)), str(r.randint(-10**6, 10**6))))

    def operand(self, signs):
        mode = self.r.choice(("", "c:", "g:", "s:"))
        value = {"g:": self.goal, "s:": self.sn}.get(mode, self.number)()
        return f"{mode}{self.r.choice(signs)} {value}"

    def modify(self):
        name, key = self.r.choice((("up-modify-goal", self.goal), ("up-modify-sn", self.sn)))
        if self.r.random() < .3:
            # A zero divisor ends the scan, so it should stay the exception.
            divisor = self.r.choice((*(1, -1, 2, -3, 7, 100) * 20, 0))
            return f"({name} {key()} c:{self.r.choice(('/', 'z/', 'mod', '%/'))} {divisor})"
        return f"({name} {key()} {self.operand([m for m in self.MATH if m not in ('/', 'z/', 'mod', '%/')])})"

    def fact(self, depth=0):
        r = self.r
        if depth < 3 and r.random() < .25:
            op = r.choice(("and", "or", "not", "nand", "nor", "xor", "xnor"))
            return f"({op} {' '.join(self.fact(depth+1) for _ in range(1 if op == 'not' else 2))})"
        return r.choice((
            lambda: "(true)", lambda: "(false)", lambda: f"(goal {self.goal()} {self.number()})",
            lambda: f"(up-compare-goal {self.goal()} {self.operand(self.SIGNS)})",
            lambda: f"(strategic-number {self.sn()} {self.operand(self.SIGNS)})",
            lambda: f"(up-compare-const {self.number()} {self.operand(self.SIGNS)})",
            lambda: f"(up-compare-flag {self.goal()} {self.operand(('==', '!='))})",
            lambda: f"(timer-triggered {r.randint(1, 4)})",
            lambda: f"(up-timer-status {r.randint(1, 4)} {self.operand(self.SIGNS)})",
            lambda: f"(game-time {self.operand(self.SIGNS)})", lambda: f"(random-number {self.operand(self.SIGNS)})",
            lambda: f"(player-number {r.choice((1, 2))})", self.modify,
            lambda: f"(up-get-fact game-time 0 {self.goal()})",
            lambda: f'(xs-script-call "{r.choice(("Dice", "Flag", "Text") * 40 + ("Log", "fib"))}")'))()

    def action(self):
        r = self.r
        if r.random() < .002:
            return r.choice(("(train villager)", "(up-jump-rule 900)", "(set-goal 0 1)", "(goal 1 1)", "(set-goal 1)"))
        return r.choice((
            self.modify, self.modify, lambda: "(do-nothing)", lambda: f"(set-goal {self.goal()} {self.number()})",
            lambda: f"(set-strategic-number {self.sn()} {self.number()})",
            lambda: f"(up-modify-flag {self.goal()} {self.operand(('+', '-'))})",
            lambda: f"(up-get-indirect-goal c: {self.goal()} {self.goal()})",
            lambda: f"(up-set-indirect-goal c: {self.goal()} {r.choice(('c:', 'g:'))} {r.randint(1, 20)})",
            lambda: f"(up-get-rule-id {self.goal()})", lambda: f"(enable-timer {r.randint(1, 4)} {r.randint(0, 5)})",
            lambda: f"(disable-timer {r.randint(1, 4)})",
            lambda: f"(up-set-timer c: {r.randint(1, 4)} c: {r.choice((-1, 0, 3))})",
            lambda: f"(up-get-timer c: {r.randint(1, 4)} {self.goal()})",
            lambda: f"(up-get-precise-time 0 {self.goal()})", lambda: f"(generate-random-number {r.randint(1, 90)})",
            lambda: f"(up-get-fact random-number 0 {self.goal()})", lambda: '(up-change-name "x")',
            lambda: f'(up-log-data 0 "%d" g: {self.goal()})',
            lambda: f'(xs-script-call "{r.choice(self.CALLS)}")'))()

    def program(self):
        r = self.r
        rows = ["(defconst g-one 1) (defconst g-two 2) (defconst c-five 5)"]
        for _ in range(r.randint(3, 40)):
            facts = " ".join(self.fact() for _ in range(r.choice((1, 1, 2, 3))))
            actions = [self.action() for _ in range(r.choice((1, 1, 2, 3)))]
            if r.random() < .08:
                # Mostly bounded loops, sometimes until the budget or a bad address.
                jump = f"(up-jump-rule {r.randint(-4, 3)})"
                actions.append(jump + r.choice((" (disable-self)",) * 19 + ("",)))
            elif r.random() < .1:
                actions.append("(disable-self)")
            rows.append(f"(defrule {facts} => {' '.join(actions)})")
        return script("\n".join(rows), self.XS)


class BindingTests(TestCase):
    def test_off_by_default_and_paths_are_explicit(self):
        self.assertIsNone(current_ai())
        for bad in ("libaoes_native.so", "", b"/x"):
            with self.subTest(bad), self.assertRaises((TypeError, ValueError)), use_native_ai(bad):
                pass
        with self.assertRaises(ValueError), use_native_ai(os.path.abspath("x"), minimum=0):
            pass
        self.assertIsNone(current_ai())

    def test_an_older_library_is_refused_by_name(self):
        def version():
            return 1
        with patch.object(native.ctypes, "CDLL", return_value=SimpleNamespace(aoes_version=version)):
            with self.assertRaisesRegex(RuntimeError, "no aoes_ai_version"), use_native_ai(os.path.abspath("old.so")):
                pass
        newer = SimpleNamespace(aoes_version=version, aoes_ai_version=lambda: native.AI_VERSION + 1)
        with patch.object(native.ctypes, "CDLL", return_value=newer):
            with self.assertRaisesRegex(RuntimeError, "unsupported aoes_ai_version"), use_native_ai(os.path.abspath("new.so")):
                pass
        self.assertIsNone(current_ai())

    def test_dense_copy_follows_every_dict_operation(self):
        bank = native._Bank({1: 5, "sn-x": 6, ("extended", 600): 1}, 512, 0, ["sn-x"])
        self.assertEqual((bank.dense[1], bank.dense[512]), (5, 6))
        bank[2] = 7
        bank.update({3: 8})
        bank |= {4: 9}
        bank.setdefault(5, 10)
        self.assertEqual(list(bank.dense[1:6]), [5, 7, 8, 9, 10])
        bank[600] = bank[-1] = 4  # Not addressable by a program.
        self.assertEqual((bank.dense[-1], bank.pop(2), bank.dense[2]), (6, 7, 0))
        del bank["sn-x"]
        self.assertEqual(bank.dense[512], 0)
        bank.clear()
        self.assertEqual((dict(bank), any(bank.dense), bank.broken), ({}, False, False))
        bank[1] = 2**40
        self.assertTrue(bank.broken)


@needs_library
class MachineTests(TestCase):
    def compare(self, program, *, clock=range(0, 9000, 1500), minimum=1, budget=3000, seed=5, **options):
        """Scan twice, with a fork in between. Returns the native report."""
        plain, fast = (Machine(program, seed=seed, budget=budget) for _ in range(2))
        with use_native_ai(LIBRARY, minimum=minimum) as ai:
            for ms in clock:
                with python():
                    expected = outcome(plain, ms, **options)
                self.assertEqual(outcome(fast, ms, **options), expected, ms)
                fast = deepcopy(fast)
            return ai.report()

    def test_random_programs(self):
        ran = scripts = 0
        for seed in range(60):
            with self.subTest(seed=seed):
                report = self.compare(Fuzz(seed).program(), minimum=1 + seed % 3 * 4, seed=seed)
                ran += report["rules_native"]
                scripts += report["xs_calls_native"]
        self.assertGreater(ran, 5_000)
        self.assertGreater(scripts, 500)

    def test_a_plain_program_never_returns_to_python(self):
        rows = "\n".join(f"(defrule (up-compare-goal 1 c:< {i}) => (up-modify-goal 1 c:+ 1))" for i in range(1, 60))
        report = self.compare(script(rows), clock=range(3))
        self.assertEqual((report["rules_native"], report["calls"]["scan"], report["python"]), (177, 3, {}))

    def test_budget_errors_and_numbers_at_their_limits(self):
        loop = "(defrule (true) => (up-modify-goal 1 c:+ 1) (up-jump-rule -1))"
        report = self.compare(script(loop), clock=(0,), budget=50_000)
        self.assertEqual((report["rules_native"], report["python"]), (50_000, {"budget": 1}))
        for a in (0, 1, -1, 7, -7, 50, 2**31-1, -2**31):
            rows = [f"(defrule (true) => (set-goal {i} {a}) (up-modify-goal {i} c:{op} {b}))" for i, (op, b) in
                    enumerate(((op, b) for op in Fuzz.MATH for b in (1, -1, 2, -3, 100, 2**31-1, -2**31)), 1)]
            self.compare(script("\n".join(rows)), clock=(0,))
        for command in ("(up-modify-goal 1 c:/ 0)", "(up-modify-goal 1 c:mod 0)", "(up-modify-sn 1 c:/ 0)",
                        "(enable-timer 65536 1)", "(enable-timer 1 -2)", "(generate-random-number 0)",
                        "(up-jump-direct c: -1)", "(up-jump-rule 5)", "(up-jump-rule 0) (up-jump-rule 0)",
                        "(up-get-indirect-goal c: 0 1)", "(xs-script-call \"Missing\")"):
            with self.subTest(command):
                self.compare(script(f"(defrule (true) => (set-goal 1 7) {command})"), clock=(0, 1))

    def test_a_service_without_the_declaration_runs_wholly_in_python(self):
        """Issue 72: a register reference kept since begin() and the frame seen by finish()."""
        class External:
            static_constants, allow_approximate, constants = True, False, {}

            def begin(self, frame):
                self.goals = frame.goals

            def invoke(self, frame, row, fact):
                frame.put(2, self.goals.get(1, -1))
                return True

            def finish(self, frame):
                frame.state.memory["last"] = frame.pc, frame.next, frame.op

        class Derived(host_services.Services):
            """Inherits everything, so also what it may have overridden: not adapted."""

        self.assertTrue(native.adapted(object.__new__(host_services.Services)))
        self.assertFalse(native.adapted(object.__new__(Derived)))
        patched = object.__new__(host_services.Services)
        patched.finish = lambda frame: None
        self.assertFalse(native.adapted(patched))
        for rows, goals, last in (
                ("(defrule (true) => (set-goal 1 7)) (defrule (true) => (outside))", {1: 7, 2: 7}, (1, 2, "outside")),
                ("(defrule (true) => (set-goal 1 7))", {1: 7}, (0, 1, "set-goal"))):
            plain, fast = (Machine(script(rows)) for _ in range(2))
            with use_native_ai(LIBRARY, minimum=1) as ai:
                with python():
                    expected = outcome(plain, 0, service=External())
                self.assertEqual(outcome(fast, 0, service=External()), expected)
                self.assertEqual((ai.calls["scan"], ai.report()["python"]), (0, {"scan:unadapted-service": 1}))
            self.assertEqual((fast.state.goals, fast.state.memory["last"]), (goals, last))

            # The declaration is a promise about the class. This one keeps no reference.
            class Adapted(External):
                native_registers = True

                def invoke(self, frame, row, fact):
                    frame.put(2, frame.goals.get(1, -1))
                    return True

            fast = Machine(script(rows))
            with use_native_ai(LIBRARY, minimum=1) as ai:
                self.assertEqual(outcome(fast, 0, service=Adapted()), expected)
                self.assertEqual(ai.report()["rules_native"], 1)

    def test_probe_and_detail_scans_are_counted_fallbacks(self):
        p = script("(defrule (true) => (set-goal 1 1)) (defrule (true) => (do-nothing))")
        self.assertEqual(self.compare(p, clock=(0,), detail=True)["python"], {"scan:probe-or-detail": 1})
        self.assertEqual(self.compare(p, clock=(0,), until=1)["calls"]["scan"], 0)

    def test_xs_limits(self):
        cases = {
            "deep": "int f(int n = 19) { if (n < 1) { return (0); } return (f(n-1)); } void Go() { f(); }",
            "deeper": "int f(int n = 20) { if (n < 1) { return (0); } return (f(n-1)); } void Go() { f(); }",
            "charge": "void Go() { int i = 0; while (i < 9000) { i = i + 1; } xsSetGoal(1, i); }",
            "spent": "void Go() { int i = 0; while (i < 30000) { i = i + 1; } xsSetGoal(1, i); }",
            "big": "void Go() { if (99999999999999999999 > 1) { xsSetGoal(1, 3); } }",
            "wide": "void Go() { xsSetGoal(1, 2147483647 + 0); } ", "over": "void Go() { xsSetGoal(1, 2147483647 + 1); }",
            "arrays": "void Go() { xsArrayCreateInt(65536, 1, \"a\"); xsArrayCreateInt(1, 1, \"b\"); }",
            "open": "void Go() { xsSetContextPlayer(1); xsCreateFile(true); }",
            "none": "void N() { } void Go() { if (N() == 0) { xsSetGoal(1, 1); } if (N() != 1) { xsSetGoal(2, 2); } }",
            "scope": "int v = 3; void Go() { xsSetGoal(1, v); int v = 4; v = v + 1; xsSetGoal(2, v); }",
            "fixed": "const int V = 3; void Go() { V = 4; }", "empty": "string s; void Go() { if (s == \"\") { xsSetGoal(1, 1); } }",
            "text": "void Go() { xsSetGoal(1, \"a\" + 1); }", "modulo": "void Go() { xsSetGoal(1, -7 % 3); xsSetGoal(2, 7 % -3);"
                                                                      " xsSetGoal(3, 10 * (-7.5 % 2.0)); xsSetGoal(4, 10 * (7.5 % -2)); }",
        }
        for name, xs in cases.items():
            with self.subTest(name):
                self.compare(script('(defrule (true) => (set-goal 9 1) (xs-script-call "Go"))', xs), clock=(0, 1))


PER = test_host_snapshot.PER + b"""
(defconst g-loop 80) (defconst g-food 81)
(defrule (true) => (set-goal g-loop 0) (up-get-fact food-amount 0 g-food))
(defrule (up-compare-goal g-loop c:< 12) => (up-modify-goal g-loop c:+ 1) (up-modify-goal 82 g:+ g-loop)
  (up-jump-rule -1))
(defrule (up-compare-goal g-food c:>= 50) (unit-type-count-total villager < 30) (can-train villager) => (train villager))
(defrule (goal g-loop 12) (or (game-time > 5) (goal 51 2)) => (set-strategic-number sn-food-gatherer-percentage 70)
  (set-strategic-number sn-wood-gatherer-percentage 30))
(defrule (building-type-count-total house < 3) (can-build house) => (build house))
(defrule (current-age >= dark-age) (up-modify-goal 83 c:+ 2) (population > 3) => (up-modify-goal 84 g:max 83))
(defrule (up-set-target-by-id c: 999999) => (up-modify-goal 85 c:+ 1))
(defrule (true) => (set-goal 86 100000))
(defrule (up-modify-goal 86 c:+ 1) (up-set-target-by-id g: 86) => (do-nothing))
(defrule (up-compare-goal 86 c:< 100400) => (up-jump-rule -2))
"""


def scripted(seed=3):
    package = Package(MappingSource({"self.per": PER, "seat.xs": test_host_process_restart.XS}), "self.per")
    book = openings()
    book["start"] = [*book["start"], ["archer", 10, 0], ["archer", 10, 2], ["house", -5, -5]]
    book["systems"] = {"construction": {}, "harvest": {}, "projectiles": {}, "posture": {}, "endgame": {}}
    options = dict(auto_gather=True, allow_approximate=True)
    return ScriptMatch(Match(spacing=25, limit_s=2000, stock=(500, 500, 200, 200)), {1: package, 2: package},
                       book=book, seed=seed, schedules={1: Schedule(every=2, **options), 2: Schedule(every=3, **options)})


def evidence(match):
    game = match._game
    return dict(turn=asdict(match.turn), world=game._world.checksum(), events=digest(game._world.events),
                session=game.checksum, frames={k: asdict(match.frame(k)) for k in game.seats},
                views={k: asdict(match.observe(k)) for k in game.seats}, report=match.report(),
                machines={k: state(match._policy(k).ai.machine) for k in match._scripts},
                scans={k: (match._policy(k).ai.fired, match._policy(k).ai.steps, match._policy(k).ai.batched,
                           match._policy(k).ai.blocked, match.approximation_counts(k)) for k in match._scripts})


def python():
    """Temporarily back to the reference inside a native block."""
    class Reference:
        def __enter__(self):
            self.token = native._CURRENT.set(None)

        def __exit__(self, *_):
            native._CURRENT.reset(self.token)
    return Reference()


@needs_library
class ScriptMatchTests(TestCase):
    maxDiff = 2000

    def test_every_tick_and_branches_across_backends(self):
        with use_native_ai(LIBRARY, minimum=1) as ai, TemporaryDirectory(prefix=".ai-", dir=Path(__file__).parent) as d:
            with python():
                plain, template = scripted(), scripted()
            fast = scripted()
            for tick in range(1, 19):
                with python():
                    plain.run(tick)
                    expected = evidence(plain)
                fast.run(tick)
                self.assertEqual(evidence(fast), expected, tick)
            report = ai.report()
            # The same bytes on disk, and either backend continues the other one's file.
            with python():
                documents = host_snapshot.dumps(plain), host_restart.dumps(plain)
            self.assertEqual((host_snapshot.dumps(fast), host_restart.dumps(fast)), documents)
            digest_ = host_snapshot.save(fast, Path(d) / "match.json")
            with python():
                resumed = host_snapshot.load(template, Path(d) / "match.json", expected=digest_)
                branch = fast.fork()
                for match in (plain, resumed, branch):
                    match.run(27)
                expected = evidence(plain)
                self.assertEqual(evidence(resumed), expected)
                self.assertEqual(evidence(branch), expected)
            for match in (fast, host_snapshot.loads(template, documents[0]), host_restart.loads(template, documents[1])):
                match.run(27)
                self.assertEqual(evidence(match), expected)
        self.assertGreater(report["rules_native"], 100)
        self.assertGreater(report["xs_calls_native"], 5)
        self.assertIn("command:up-set-target-by-id", report["python"])

    def test_the_per_subset_controller_is_a_counted_python_path(self):
        cfg = Match(limit_s=60)
        program = parse("(defrule (can-train villager) => (train villager))")
        with use_native_ai(LIBRARY) as ai:
            world, bots = setup(cfg, seed=9)
            subset_for_match(program, cfg, 1, seed=9)(world.observe(1))
            self.assertEqual(ai.report()["python"], {"controller:per-subset": 1})


@needs_library
class CheckToolTests(TestCase):
    def test_equal_results_without_native_work_do_not_pass(self):
        """The real library is loaded, but every scan hands its rules straight back to Python."""
        with patch.object(native._Session, "run", lambda self, pc, left, loops: (pc, left)):
            row = ai_check.run(LIBRARY, "script-small", 6, 17, 0)
        self.assertEqual((row["equal"], row["covered"]), (True, False))
        self.assertEqual(row["uncovered"], ["scan", "rules_native", "xs_calls_native"])
        with TemporaryDirectory() as d, redirect_stdout(StringIO()) as out:
            with patch.object(ai_check, "run", return_value=row):
                self.assertEqual(ai_check.main([LIBRARY, "--case", "script-small", "--output", d + "/r.json"]), 1)
        self.assertFalse(json.loads(out.getvalue())["covered"])

    def test_every_case_is_covered_and_zero_repeats_play_no_extra_match(self):
        self.assertEqual(set(ai_check.REQUIRED), set(ai_check.cases()))
        real, played = ai_check.play, []

        def play(name, *args, **options):
            played.append(name)
            return real(name, *args, **options)

        with patch.object(ai_check, "play", play):
            for name in ai_check.REQUIRED:
                with self.subTest(name):
                    row = ai_check.run(LIBRARY, name, 20, 17, 0)
                    self.assertEqual((row["equal"], row["uncovered"]), (True, []), row)
                    self.assertNotIn("cpu_seconds", row)
        # One reference and one native match each, and nothing to warm up.
        self.assertEqual(sorted(played), sorted([*ai_check.REQUIRED] * 2))


@needs_library
class SettlementTests(TestCase):
    def follow(self, cfg, seconds, used=(), **options):
        """Both backends in lock step: views, orders, receipts, events and world."""
        with use_native_ai(LIBRARY) as ai:
            with python():
                worlds = [setup(cfg, seed=4, **options) for _ in range(2)]
            end = worlds[0][0].ticks(seconds)
            while worlds[0][0].tick < end and worlds[0][0].outcome is None:
                rows = []
                for (w, bots), scope in zip(worlds, (python(), nullcontext())):
                    with scope:
                        views = {k: w.observe(k) for k in sorted(bots) if not w.players[k].defeated}
                        orders = {k: tuple(bots[k](v)) for k, v in views.items()}
                    receipts = w.issue(orders)
                    start = len(w.events)
                    for _ in range(w.ticks(cfg.interval)):
                        w.step()
                    rows.append((views, orders, receipts, w.events[start:], w.checksum()))
                for a, b in zip(*rows):
                    self.assertEqual(a, b, worlds[0][0].tick)
            report = ai.report()
        for name in used:
            self.assertGreater(report["calls"][name], 0, report)
        return report

    def test_open_map_and_mirror(self):
        for reverse in (False, True):
            self.follow(Match(strategies=("rush", "balanced")), 240, ("sites", "quotas"), reverse=reverse)

    def test_coast_with_docks(self):
        self.follow(Match(terrain="coast", stock=(900, 900, 500, 500)), 150, ("sites", "quotas"))

    def test_battle_targets(self):
        book = openings()
        extra = [[k, 4 + i, j] for i, k in enumerate(("archer", "knight", "ram", "archer")) for j in (-2, 0, 2)]
        book["start"] = [*book["start"], *extra]
        report = self.follow(Match(spacing=30, strategies=("rush", "rush")), 45, ("targets",), book=book)
        self.assertGreater(report["units_native"], 50)

    def test_random_sites_match_the_reference(self):
        spec = {n: SimpleNamespace(footprint=max(d), dimensions=d, medium=m) for n, d, m in
                (("house", (2, 2), "land"), ("mill", (3, 3), "land"), ("wall", (1, 2), "land"), ("dock", (3, 3), "water"))}
        tower = SimpleNamespace(footprint=2, reach=6, attack=5, gathers=False, dimensions=(2, 2))
        soldier = SimpleNamespace(footprint=0, attack=4, gathers=False)
        found = 0
        with use_native_ai(LIBRARY) as ai:
            for seed in range(120):
                r = Random(seed)
                rows = ["".join(r.choices(".~#=", (75, 14, 6, 5), k=30)) for _ in range(28)]
                grid = Grid(rows)
                for _ in range(4):
                    grid.solid[r.randrange(30), r.randrange(28)] = 1
                d = object.__new__(settlement.Decisions)
                d.gov = SimpleNamespace(grid=grid, facing=r.choice((1, -1)), avoid_fire=r.random() < .5,
                                        remember_structures=False, mobile_memory_s=0, placements={})
                d.types = dict(spec, archer=soldier, tower=tower)
                d.book, d.opts = {"field": "farm"}, {"danger": r.choice((4, 5, 6.5))}
                d.enemies = [SimpleNamespace(pos=(r.randrange(60) / 2, r.randrange(56) / 2), kind="archer")
                             for _ in range(r.randrange(3))]
                d.defenses = [((r.randrange(2, 28), r.randrange(2, 26)), tower)]
                own = [SimpleNamespace(pos=(r.randrange(2, 27), r.randrange(2, 25)), kind="house") for _ in range(3)]
                d.view = SimpleNamespace(own=own, visible=(), memory=(), tick=0, hz=2, owner=1,
                                         resources=[(9, "wood", (r.randrange(30) + .5, 7.5), 100, "land", 0)])
                center = r.choice(((15, 14), (r.random() * 30, r.random() * 28), (3.5, 20.5)))
                if d.gov.facing < 0:
                    center = (center[0], center[1])
                for name in spec:
                    with python():
                        expected = d.site(name, center, seed % 3)
                    result = d.site(name, center, seed % 3)
                    self.assertEqual((result, repr(result[0])), (expected, repr(expected[0])), (seed, name))
                    found += result[0] is not None
            self.assertEqual(ai.calls["sites"], 480)
        self.assertGreater(found, 100)
