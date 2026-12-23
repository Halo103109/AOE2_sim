"""Per-scan approximation counts and the first rule responsible for each reason."""
from collections import Counter
from copy import deepcopy
from unittest import TestCase

from sim import Grid, Slot, World
from sim.match import Match, setup
from sim.per import Seat
from sim.per.host_controller import HostController, for_match
from sim.per.host_loader import Script
from sim.per.host_restart import machine_digest
from sim.per.host_vm import Machine
from sim.per.language import ScriptError
from sim.tests.test_host_vm import script

ZERO = "math:zero-divisor-preserve"
PREFIX = "number:numeric-prefix"
MISSING = "unavailable:object:9999"


class Stub:
    """The smallest service. Hooks run where the real callbacks would."""
    constants = {}

    def __init__(self, *, loose=True, begin=(), finish=(), error=None):
        self.allow_approximate = loose
        self.reasons = begin, finish
        self.error = error
        self.frame = None

    def begin(self, f):
        self.frame = f
        for reason in self.reasons[0]:
            f.approximate(reason)

    def finish(self, f):
        for reason in self.reasons[1]:
            f.approximate(reason)
        if self.error:
            raise self.error

    def invoke(self, f, row, fact):
        if row[0] != "mark":
            raise ScriptError("unknown operation or unsupported position")
        f.approximate(row[1])
        return True


def state_of(machine):
    s = machine.state
    return deepcopy((s.goals, s.strategic, s.timers, s.disabled, s.counters, s.approximations,
                     s.memory, s.roll, s.ms, s.passes, s.random.getstate(), s.trace.snapshot()))


def capture(ai):
    """Keep the frames the controller itself does not expose."""
    frames, scan = [], ai.machine.scan

    def record(*args, **kwargs):
        frames.append(scan(*args, **kwargs))
        return frames[-1]

    ai.machine.scan = record
    return frames


class ScanTests(TestCase):
    def check(self, frame, counts, first):
        self.assertIs(type(frame.approximation_counts), Counter)
        self.assertIs(type(frame.first_approximation), dict)
        self.assertEqual(frame.approximation_counts, counts)
        self.assertEqual(frame.first_approximation, first)

    def test_repeats_count_every_call_and_keep_the_first_rule(self):
        p = script("""
          (defrule (true) => (set-goal 1 0))
          (defrule (false) => (mark never))
          (defrule (mark a) (false) => (mark never))
          (defrule (true) => (mark b) (mark a) (mark b) (up-modify-goal 1 c:z/ 0))
          (defrule (true) => (up-modify-goal 1 c:+ 1))
          (defrule (up-compare-goal 1 c:< 3) => (up-jump-rule -3))
          (defrule (or (true) (mark never)) => (mark a))""")
        f = Machine(p).scan(0, Stub())
        # Rule 3 runs once per pass of the loop, a failed rule 2 still counts.
        self.check(f, {"a": 5, "b": 6, ZERO: 3}, {"a": 2, "b": 3, ZERO: 3})
        self.assertEqual(f.state.approximations, {"a", "b", ZERO})

    def test_complete_reasons_stay_distinct(self):
        p = script("""
          (defrule (true) => (set-goal 1 5-units) (mark x:1) (mark x:2))
          (defrule (true) => (set-goal 2 5-units) (set-goal 3 7-units) (mark x:2))""")
        self.check(Machine(p).scan(0, Stub()), {PREFIX: 3, "x:1": 1, "x:2": 2},
                   {PREFIX: 0, "x:1": 0, "x:2": 0})

    def test_scans_are_independent_while_the_state_accumulates(self):
        m = Machine(script("""
          (defrule (true) => (mark once) (disable-self))
          (defrule (true) => (mark each))"""))
        first = m.scan(0, Stub())
        second = m.scan(1, Stub())
        self.check(first, {"once": 1, "each": 1}, {"once": 0, "each": 1})
        self.check(second, {"each": 1}, {"each": 1})
        self.assertEqual(m.state.approximations, {"once", "each"})
        self.check(Machine(script("(defrule (true) => (do-nothing))")).scan(0), {}, {})

    def test_callbacks_belong_to_no_rule(self):
        p = script("""
          (defrule (true) => (mark rule) (mark opening))
          (defrule (true) => (mark last))""")
        f = Machine(p).scan(0, Stub(begin=("opening", "opening"), finish=("closing", "last")))
        self.check(f, {"opening": 3, "rule": 1, "last": 2, "closing": 1},
                   {"opening": None, "rule": 0, "last": 1, "closing": None})
        self.assertEqual(f.pc, 1)

    def test_partial_probe_uses_expanded_rule_numbers(self):
        p = script("""
          (defrule (true) => (mark skipped))
          (defrule (true) => (mark entry))
          (defrule (true) => (up-jump-direct c: 0))""")
        f = Machine(p).scan(0, Stub(finish=("closing",)), pc=1, until=0)
        self.check(f, {"entry": 1, "closing": 1}, {"entry": 1, "closing": None})

    def test_strict_refusal_is_not_an_occurrence(self):
        for service in (Stub(loose=False), None):
            m = Machine(script("(defrule (true) => (set-goal 1 5) (set-strategic-number target-player 1))"))
            before = state_of(m)
            message = (r"^start:1 #0 set-strategic-number: approximate service required: "
                       "register:player-token-as-strategic$")
            with self.subTest(service=service), self.assertRaisesRegex(ScriptError, message):
                m.scan(0, service)
            self.assertEqual(state_of(m), before)
            if service is not None:
                self.check(service.frame, {}, {})

    def test_failed_transactions_leave_nothing_for_the_next_scan(self):
        good = "(defrule (true) => (mark kept))"
        for bad, service in (
                ("(defrule (goal 5 1) => (mark lost) (unsupported))", Stub()),
                ("(defrule (goal 5 1) => (mark lost) (up-jump-rule -1))", Stub()),
                ("(defrule (true) => (mark lost))", Stub(finish=("late",), error=ScriptError("finish")))):
            m = Machine(script(good + bad), budget=50)
            m.scan(0, Stub())
            m.state.goals[5] = 1
            before = state_of(m)
            with self.subTest(bad=bad):
                with self.assertRaises(ScriptError):
                    m.scan(1, service)
                self.assertEqual(state_of(m), before)
                self.assertIn("lost", service.frame.approximation_counts)
                m.state.goals[5] = 0
                f = m.scan(1, Stub())
                self.assertEqual(f.approximation_counts["kept"], 1)
                self.assertEqual(f.first_approximation["kept"], 0)
                self.assertNotIn("late", f.approximation_counts)

    def test_diagnostics_never_enter_the_machine_or_a_clone(self):
        m = Machine(script("(defrule (true) => (mark a))"))
        fields = set(vars(m)), set(vars(m.state))
        f = m.scan(0, Stub())
        self.assertEqual((set(vars(m)), set(vars(m.state))), fields)
        self.assertEqual(m.state.trace.total, 0)
        self.assertEqual(m.state.counters, {"true": 1, "mark": 1})
        before = state_of(m)
        f.approximation_counts["a"] = 99
        f.first_approximation.clear()
        self.assertEqual(state_of(m), before)
        self.check(deepcopy(m).scan(1, Stub()), {"a": 1}, {"a": 0})


# Goal 10 walks unused object ids. Rule 2 is only decided by its last fact once
# the counter passes the guard, so its first query can fall in any iteration.
LOOP = """
(defrule (true) => (set-goal 10 5000))
(defrule (up-set-target-by-id g: 10) => (set-goal 40 1))
(defrule (up-compare-goal 10 c:>= {guard}) (unit-type-count 9999 > 0) => (set-goal 41 1))
(defrule (up-compare-goal 10 c:< 5400) => (up-modify-goal 10 c:+ 1) (up-jump-rule -3))
(defrule (unit-type-count 9999 > 0) => (do-nothing))
"""


class BatchTests(TestCase):
    def run_both(self, code):
        cfg = Match(limit_s=60)
        w, _ = setup(cfg, seed=11)
        out = []
        for fast in (False, True):
            ai = for_match(script(code), cfg, 1, seed=11, batch_misses=fast, allow_approximate=True)
            frames = capture(ai)
            orders = ai(w.observe(1))
            out.append((frames[0], (orders, ai.steps, ai.fired, ai.blocked, machine_digest(ai),
                                    ai.state.trace.snapshot())))
        (slow, a), (fast, b) = out
        self.assertEqual(a, b)
        self.assertEqual(slow.batched, 0)
        return slow, fast

    def test_batched_loop_counts_calls_made_not_iterations_skipped(self):
        slow, fast = self.run_both(LOOP.format(guard=5000))
        self.assertGreater(fast.batched, 1000)
        self.assertEqual(slow.approximation_counts, {MISSING: 402})
        # 401 passes of a three-rule loop, less the skipped ones, plus one dry
        # pass and the final rule.
        passes = 401 - fast.batched // 3
        self.assertEqual(fast.approximation_counts[MISSING], passes + 2)
        self.assertLess(fast.approximation_counts[MISSING], 20)
        for f in (slow, fast):
            self.assertEqual(f.first_approximation, {MISSING: 2})

    def test_first_call_inside_a_dry_pass_names_the_evaluated_rule(self):
        # Four ordinary passes read 5000..5003. The dry pass starts at 5004.
        slow, fast = self.run_both(LOOP.format(guard=5004))
        self.assertGreater(fast.batched, 1000)
        self.assertEqual(slow.approximation_counts, {MISSING: 398})
        for f in (slow, fast):
            self.assertEqual(f.first_approximation, {MISSING: 2})
            self.assertIs(type(f.script), Script)

    def test_abandoned_dry_pass_is_counted_and_keeps_the_rule(self):
        # The random roll makes the body ineligible after rule 2 was queried.
        code = LOOP.format(guard=5004).replace("(up-jump-rule", "(generate-random-number 9) (up-jump-rule")
        slow, fast = self.run_both(code)
        self.assertEqual(fast.batched, 0)
        self.assertEqual(slow.approximation_counts, {MISSING: 398})
        # Real queries of the discarded dry passes are extra calls: one for
        # each fourth jump, 400 jumps in total.
        self.assertEqual(fast.approximation_counts, {MISSING: 398 + 100})
        for f in (slow, fast):
            self.assertEqual(f.first_approximation, {MISSING: 2})


class WorldTests(TestCase):
    def test_real_finish_callback_is_not_the_last_rule(self):
        g = Grid.plain(49, 35)
        w = World(g, [Slot(1, stock=(200, 200, 0, 0)), Slot(2)], hz=2,
                  systems={"construction": {}}, limit_s=100)
        w.spawn(1, "town_center", (6, 9))
        w.spawn(2, "town_center", (40, 23))
        w.spawn(1, "villager", (10.5, 9.5))
        w.spawn(1, "house", (14, 12), foundation=True)
        ai = HostController(script("""
          (defrule (true) => (up-assign-builders c: house c: 0))
          (defrule (true) => (do-nothing))"""), Seat(1, g.rows, {1: (6, 9), 2: (40, 23)}),
            rules=w.rules, allow_approximate=True)
        frames = capture(ai)
        ai(w.observe(1))
        self.assertEqual(frames[0].approximation_counts, {"manager:up-assign-builders": 1})
        self.assertEqual(frames[0].first_approximation, {"manager:up-assign-builders": None})
        self.assertEqual(frames[0].fired, [0, 1])
