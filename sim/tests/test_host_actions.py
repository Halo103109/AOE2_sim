"""Decoded actions against the original interpreter. Nothing here checks speed."""
from collections import Counter
from random import Random
from unittest import TestCase
from unittest.mock import patch

from sim.match import Match, setup
from sim.per import host_vm
from sim.per.host_actions import _original, decode_actions
from sim.per.host_controller import for_match
from sim.per.host_restart import machine_digest
from sim.per.host_vm import Machine
from sim.per.language import ScriptError
from sim.tests.test_host_vm import script

LOW, HIGH = -(2**31), 2**31-1


class Service:
    """The smallest adapter with the attributes that Machine.scan reads."""
    static_constants = True
    objects = {}

    def __init__(self, fast, constants=None, approximate=True):
        self.batch_misses, self.allow_approximate = fast, approximate
        self.constants = dict(constants or {})

    def begin(self, f):
        pass

    finish = begin

    def unique(self, f, token):
        raise ScriptError(f"unknown {token}")

    def invoke(self, f, row, fact):
        raise ScriptError(f"no service for {row[0]}")


def picture(machine, frame=None):
    s = machine.state
    out = [list(s.goals.items()), list(s.strategic.items()), list(s.counters.items()),
           list(s.timers.items()), s.disabled, s.approximations, s.trace.chain, s.trace.total,
           s.trace.snapshot(), s.random.getstate(), s.xs.values, s.xs.arrays, s.roll, s.ms, s.passes]
    if frame is not None:
        out += [frame.fired, frame.steps, frame.xs_calls, frame.op, frame.pc, frame.next,
                frame.approximation_counts, frame.first_approximation]
    return out


def decoded(machine):
    return [step for steps in machine._predicates[3] if steps for step in steps if step[0] is not _original]


class ActionTests(TestCase):
    def paired(self, text, *, scans=3, seat=1, constants=None, approximate=True, budget=2000, seed=()):
        """Compare every scan, or the same error with an untouched prior state."""
        program = script(text)
        slow, fast = (Machine(program, seat=seat, budget=budget) for _ in range(2))
        for m in (slow, fast):
            m.state.goals.update(seed)
        error = None
        for tick in range(scans):
            results = []
            for m, flag in ((slow, False), (fast, True)):
                before = picture(m)
                try:
                    results.append(picture(m, m.scan(tick*1000, Service(flag, constants, approximate))))
                except ScriptError as exc:
                    self.assertEqual(picture(m), before)
                    results.append(str(exc))
            self.assertEqual(*results)
            if isinstance(results[0], str):
                error = results[0]
        self.assertIsNone(slow._predicates)
        self.assertIsNotNone(fast._predicates)
        return fast, error

    def test_every_operation_with_each_operand_mode_and_wrapped_values(self):
        values = (LOW, LOW+1, -101, -7, -1, 0, 1, 2, 50, 100, HIGH-1, HIGH)
        signs = ("=", "neg", "+", "-", "*", "/", "z/", "mod", "%*", "%/", "min", "max")
        for sign in signs:
            for rhs in values:
                actions = "".join(f"""
                    (set-goal {10+i} {old}) (set-goal 5 {rhs}) (set-strategic-number 6 {rhs})
                    (up-modify-goal {10+i} c:{sign} {rhs}) (set-goal {30+i} {old})
                    (up-modify-goal {30+i} g:{sign} 5) (set-strategic-number {50+i} {old})
                    (up-modify-sn {50+i} s:{sign} 6) (up-modify-sn {50+i} {sign} {rhs})
                    (up-modify-goal {30+i} s:{sign} 6)""" for i, old in enumerate(values))
                with self.subTest(sign=sign, rhs=rhs):
                    fast, error = self.paired(f"(defrule (true) => {actions})", scans=1)
                    self.assertIsNone(error)
                    self.assertGreaterEqual(len(decoded(fast)), 8*len(values))
        flags = "".join(f"""(set-goal {i+1} {old}) (up-modify-flag {i+1} {spec}{sign} {n})"""
                        for i, (old, spec, sign, n) in enumerate(
                            (old, spec, sign, n) for old in values for sign in "+-"
                            for spec, n in (("c:", LOW), ("c:", 6), ("g:", 1), ("s:", 9))))
        self.assertIsNone(self.paired(f"(defrule (true) => {flags})")[1])

    def test_zero_divisors_keep_diagnostics_first_rule_and_strict_errors(self):
        text = """
            (defrule (true) => (set-goal 1 9) (set-goal 2 0))
            (defrule (true) => (up-modify-goal 1 g:/ 2) (up-modify-goal 77 c:/ 0)
                               (up-modify-goal 1 {spec} 2))
            (defrule (true) => (up-modify-sn 3 c:/ 0) (up-modify-goal 1 s:mod 44))"""
        for spec in ("g:z/", "g:mod", "g:%/"):
            fast, error = self.paired(text.format(spec=spec))
            self.assertIsNone(error)
            self.assertEqual(fast.state.goals, {1: 9, 2: 0})
            self.assertEqual(fast.state.counters["skipped-goal-division"], 6)
            frame = fast.scan(9000, Service(True))
            self.assertEqual(frame.first_approximation, {"math:zero-divisor-preserve": 1})
            self.assertEqual(frame.approximation_counts, {"math:zero-divisor-preserve": 3})
            _, error = self.paired(text.format(spec=spec), approximate=False)
            self.assertIn("#1 up-modify-goal: approximate service required", error)

    def test_jumps_loops_and_budget(self):
        text = """
            (defrule (true) => (set-goal 1 0) (set-goal 2 {target}) (set-strategic-number 7 6))
            (defrule (true) => (up-modify-goal 1 c:+ 1) (up-get-rule-id 9))
            (defrule (up-compare-goal 1 c:< 5) => (up-jump-rule -2) (up-modify-goal 3 c:- 2))
            (defrule (true) => (up-jump-direct g: 2) (set-goal 2 1) (disable-self))
            (defrule (true) => (set-goal 4 99) (do-nothing))
            (defrule (true) => (up-jump-direct s: 7))
            (defrule (true) => (set-goal 5 5))"""
        fast, error = self.paired(text.format(target=5))
        self.assertIsNone(error)
        self.assertEqual(fast.state.disabled, {3})
        for target in (-1, 7, HIGH):
            self.assertIn("invalid jump", self.paired(text.format(target=target))[1])
        for budget in range(1, 18):
            self.paired(text.format(target=5), budget=budget)
        for second in ("(up-jump-rule 0)", "(up-jump-direct c: 1)", "(up-jump-direct g: 2)"):
            _, error = self.paired(f"""(defrule (true) => (set-goal 2 1) (up-jump-rule 0) {second})
                                       (defrule (true) => (do-nothing))""")
            self.assertIn("multiple jumps", error)

    def test_indirect_goals_and_failed_scans_roll_back(self):
        text = """
            (defrule (true) => (set-goal 1 {index}) (set-goal 20 -8) (set-strategic-number 2 20)
              (up-set-indirect-goal g: 1 g: 20) (up-set-indirect-goal c: 21 s: 2)
              (up-get-indirect-goal s: 2 22) (up-get-indirect-goal g: 1 23)
              (up-get-indirect-goal c: 400 24) (up-set-indirect-goal s: 2 c: 7))"""
        for index in (3, 20, 16000):
            self.assertIsNone(self.paired(text.format(index=index))[1])
        for index in (0, -1, 16001, LOW, HIGH):
            self.assertIn("outside 1..16000", self.paired(text.format(index=index))[1])
        for tail in ("(up-get-indirect-goal g: 400 5)", "(up-set-indirect-goal g: 400 c: 5)",
                     "(set-goal 0 1)", "(set-goal 1)", "(set-goal 1 huge)", "(missing 1)",
                     "(set-goal 1 2147483648)", "(up-modify-goal 1 c:? 1)", "(up-modify-goal 1 q:+ 1)",
                     "(set-strategic-number -1 5)", "(up-modify-flag 1 c:* 1)", "(up-modify-goal 1 g:+ 0)"):
            with self.subTest(tail=tail):
                fast, error = self.paired(f"""
                    (defrule (goal 1 50) => (set-goal 1 51) (disable-self) (generate-random-number 9) {tail})
                    (defrule (true) => (set-goal 1 50))""")
                self.assertIsNotNone(error)
                self.assertEqual((fast.state.goals, fast.state.disabled, fast.state.passes), ({1: 50}, set(), 1))

    def test_names_that_must_stay_with_the_interpreter(self):
        constants = {"sn-known": 30, "house": 70, "focus-player": 251, "my-thing": 4, "40": 5, "far": 600}
        rows = ("(set-strategic-number sn-known 1)", "(up-modify-sn sn-unknown c:+ 1)",
                "(set-goal 1 sn-known)", "(up-modify-goal 1 s:+ sn-unknown)",
                "(up-modify-sn focus-player c:= 2)", "(set-strategic-number target-player 2)",
                "(set-goal 1 8-villagers)", "(set-strategic-number wide 3)", "(generate-random-number 8)",
                "(enable-timer 1 5)", "(up-modify-goal 1 c:/ 0)")
        for row in rows:
            with self.subTest(row=row):
                fast, _ = self.paired(f"(defconst wide 700) (defrule (true) => {row} (do-nothing))",
                                      constants=constants)
                self.assertEqual([s[1] for s in decoded(fast)], [("do-nothing",)])
        fast, error = self.paired("""(defconst alias 40) (defconst named house)
            (defrule (true) => (set-goal alias named) (set-goal 2 my-player-number) (set-goal 3 my-thing)
              (set-goal 4 +7) (set-goal 5 gold) (up-modify-sn alias g:+ alias) (set-goal 6 far))""",
                                  constants=constants, seat=3)
        self.assertIsNone(error)
        self.assertEqual(len(decoded(fast)), 7)
        self.assertEqual(fast.state.goals, {40: 70, 2: 3, 3: 4, 4: 7, 5: 3, 6: 600})
        self.assertEqual(fast.state.strategic, {40: 210})

    def test_changed_seat_or_constants_are_decoded_again(self):
        program = script("""(defrule (true) => (set-goal key my-player-number)
            (up-modify-goal 90 c:+ amount) (up-modify-goal amount c:= 1))""")
        slow, fast = Machine(program), Machine(program)
        plans = []
        for tick, (seat, table) in enumerate((
                (1, {"key": 5, "amount": 3}), (1, {"key": 5, "amount": 3}), (2, {"key": 5, "amount": 3}),
                (2, {"key": 6, "amount": 4}), (2, {"key": 0, "amount": 4}), (2, {"amount": 4}),
                (1, {"key": 5, "amount": 3}))):
            results = []
            for m, flag in ((slow, False), (fast, True)):
                m.state.seat = seat
                try:
                    results.append(picture(m, m.scan(tick, Service(flag, table))))
                except ScriptError as exc:
                    results.append((str(exc), picture(m)))
            self.assertEqual(*results)
            plans.append(fast._predicates)
        self.assertIs(plans[0], plans[1])
        self.assertEqual(len({id(p) for p in plans}), 6)
        self.assertEqual(fast.state.goals, {5: 1, 90: 15, 3: 1, 6: 2, 4: 1})

    def test_random_programs(self):
        rng, seen = Random(73), Counter()
        keys = ("1", "2", "3", "7", "+4", "one", "my-player-number", "511", "16000", "512", "sn-known",
                "focus-player", "sn-odd", "0", "-1", "16001", "5-units", "none")
        key_weights = [20]*7 + [3]*2 + [.4]*(len(keys)-9)
        numbers = (*keys[:9], "0", "-1", "-3", "100", str(LOW), str(HIGH), "sn-known", "2147483648", "none")
        weights = [6]*(len(numbers)-2) + [.1]*2
        signs = ("=", "+", "-", "*", "/", "z/", "mod", "%*", "%/", "min", "max", "neg", "?")
        shapes = {"set-goal": "kn", "set-strategic-number": "kn", "up-modify-goal": "kmk",
                  "up-modify-sn": "kmk", "up-modify-flag": "kfk", "up-get-indirect-goal": "tkk",
                  "up-set-indirect-goal": "tktk", "up-get-rule-id": "k", "up-jump-rule": "j",
                  "up-jump-direct": "tk", "do-nothing": "", "disable-self": "",
                  "generate-random-number": "k", "enable-timer": "kk"}

        def row(names):
            op = rng.choice(names)
            prefix = lambda: rng.choices(("c:", "g:", "s:", "", "x:"), (6, 6, 4, 2, .05))[0]
            pick = {"n": lambda: rng.choices(numbers, weights)[0], "t": prefix,
                    "k": lambda: rng.choices(keys, key_weights)[0], "j": lambda: rng.choice("0012"),
                    "m": lambda: prefix()+rng.choices(signs, [9]*12+[.1])[0],
                    "f": lambda: prefix()+rng.choice("+-")}
            args = " ".join(pick[c]() or "c:" for c in shapes[op])
            return f"({op} {args})" if args else f"({op})"

        plain = [op for op in shapes if "jump" not in op]
        for case in range(500):
            rules = []
            for _ in range(rng.randint(1, 6)):
                facts = rng.choice(("(true)", "(true)", "(goal 1 1)", "(up-compare-goal 2 g:> 3)",
                                    "(up-modify-goal 3 c:+ 1)"))
                actions = [row(plain) for _ in range(rng.randint(1, 4))]
                if rng.random() < .3:
                    actions.insert(rng.randint(0, len(actions)), row(("up-jump-rule", "up-jump-direct")))
                rules.append(f"(defrule {facts} => {' '.join(actions)})")
            text = "(defconst one 1)\n" + "\n".join(rules)
            with self.subTest(case=case, text=text):
                fast, error = self.paired(text, constants={"sn-known": 30, "focus-player": 251}, budget=60,
                                          approximate=case % 4 > 0, seed={1: 1, 2: 5})
                seen["error" if error else "ok"] += 1
                seen.update(step[0].__name__ for step in decoded(fast))
        # The generator must reach both outcomes and every kind of step.
        self.assertTrue(min(seen["error"], seen["ok"]) > 50, seen)
        self.assertEqual(set(seen) - {"error", "ok"},
                         {"_nothing", "_disable", "_set_goal", "_set_strategic", "_modify_goal", "_modify",
                          "_jump", "_get_indirect", "_set_indirect"})

    def test_full_controller_and_other_scan_modes(self):
        text = """
            (defrule (true) => (set-goal 1 0) (set-strategic-number sn-food-gatherer-percentage 100)
              (set-strategic-number 118 5) (up-modify-goal 8 c:+ 3))
            (defrule (true) => (up-modify-goal 1 c:+ 1) (up-modify-goal 2 g:* 1) (generate-random-number 50))
            (defrule (up-compare-goal 1 c:< 9) => (up-jump-rule -2))
            (defrule (goal 8 5) => (train villager) (disable-self))"""
        cfg = Match(limit_s=60)
        world, _ = setup(cfg, seed=11)
        program = script(text)
        interpreter = lambda frame, rules, literal: (None,)*len(rules)
        agents = [for_match(program, cfg, 1, seed=11, batch_misses=flag, **more)
                  for flag, more in ((False, {}), (True, {}), (True, {"detail": True}), (True, {}))]
        for _ in range(3):
            rows = []
            for i, ai in enumerate(agents):
                patched = patch.object(host_vm, "decode_actions", interpreter if i == 3 else decode_actions)
                with patched:
                    orders = ai(world.observe(1))
                rows.append((orders, ai.steps, ai.fired, ai.blocked, ai.goals, ai.strategic,
                             ai.state.counters, ai.state.random.getstate(), ai.approximation_counts))
                if i != 2:
                    rows[-1] += (machine_digest(ai),)
            self.assertEqual(rows[0], rows[1])
            self.assertEqual(rows[0], rows[3])
            self.assertEqual(rows[0][:-1], rows[2])
            world.advance(until=(world.tick+world.hz)/world.hz)
        self.assertIsNone(agents[0].machine._predicates)
        self.assertIsNone(agents[2].machine._predicates)
        self.assertTrue(any(agents[1].machine._predicates[3]))
        self.assertFalse(any(agents[3].machine._predicates[3]))
