from copy import deepcopy
from unittest import TestCase

from sim.per.host_loader import load
from sim.per.host_trace import Trace, first_difference
from sim.per.host_vm import Machine
from sim.per.language import ScriptError
from sim.per.register_ops import flag32, flag_test, math32
from sim.per.sources import MappingSource


def script(text, xs=""):
    src = ('(include "seat")\n' if xs else "") + text
    return load(MappingSource({"start": src.encode(), "seat.xs": xs.encode()}), "start")


class MachineTests(TestCase):
    def test_relative_and_indirect_absolute_jump(self):
        p = script("""
          (defrule (true) => (set-goal 1 0) (disable-self))
          (defrule (true) => (up-modify-goal 1 c:+ 1))
          (defrule (up-compare-goal 1 c:< 3) => (up-jump-rule -2))
          (defrule (true) => (up-get-rule-id 2) (up-modify-goal 2 c:+ 2)
                              (up-jump-direct g: 2))
          (defrule (true) => (unreachable))
          (defrule (goal 1 3) => (up-set-indirect-goal g: 2 g: 1)
                                 (up-get-indirect-goal c: 5 6))
        """)
        m = Machine(p)
        a = m.scan(0)
        self.assertEqual(a.fired, [0, 1, 2, 1, 2, 1, 3, 5])
        self.assertEqual(a.goals, {1: 3, 2: 5, 5: 3, 6: 3})
        self.assertEqual(m.scan(1).goals[1], 4)
        self.assertEqual(a.goals[1], 3)

    def test_point_fallbacks_disable_after_scheduling_backward_jumps(self):
        p = script("""
          (defrule (true) => (up-modify-goal 1 c:+ 1))
          (defrule (true) => (up-jump-rule -2) (disable-self))
          (defrule (true) => (up-jump-rule -3) (disable-self))
          (defrule (true) => (set-goal 2 9))
        """)
        m = Machine(p, budget=10)
        m.state.goals[1] = 0
        first = m.scan(1000)
        self.assertEqual((first.fired, first.steps), ([0, 1, 0, 2, 0, 3], 9))
        self.assertEqual(first.goals, {1: 3, 2: 9})
        self.assertEqual(first.state.disabled, {1, 2})
        self.assertEqual(m.scan(2000).fired, [0, 3])

    def test_indirect_destination_latched_before_tail_writes(self):
        p = script("""
          (defrule (true) => (set-goal 1 2) (up-jump-direct g: 1)
                               (up-modify-goal 1 c:- 1) (set-strategic-number 5 22))
          (defrule (true) => (unreachable))
          (defrule (goal 1 1) => (set-goal 2 8))
        """)
        result = Machine(p).scan(0)
        self.assertEqual((result.fired, result.goals, result.sn[5]), ([0, 2], {1: 1, 2: 8}, 22))

    def test_bad_tail_or_ambiguous_second_jump_rolls_back_scan(self):
        for tail in ("(unsupported)", "(up-jump-direct c: 1)"):
            p = script("(defrule (true) => (set-goal 1 3) (up-jump-rule 0) (disable-self) "
                       + tail + ") (defrule (true) => (do-nothing))")
            m = Machine(p)
            with self.assertRaises(ScriptError):
                m.scan(1)
            self.assertEqual(m.state.passes, 0)
            self.assertFalse(m.state.goals or m.state.disabled)

    def test_side_effect_facts_do_not_break_short_circuit(self):
        p = script("""
          (defrule (or (true) (unsupported)) (up-modify-goal 2 c:= 77) (false)
             => (set-goal 3 1))
          (defrule (nor (false) (false)) (xnor (true) (true))
             (nand (false) (unsupported)) (xor (false) (true)) (goal 2 77)
             => (set-goal 4 88))""")
        f = Machine(p).scan(0)
        self.assertEqual(f.goals, {2: 77, 4: 88})
        self.assertEqual(f.fired, [1])

    def test_bad_or_excessive_scans_are_atomic(self):
        for cmd in ("(unsupported)", "(up-jump-rule -1)", "(up-jump-direct c: 1)",
                    "(set-goal 0 5)", "(up-modify-goal 1 c:z/ 0)", "(up-modify-sn 1 c:/ 0)",
                    "(up-modify-goal 1 c:%/ 0)", "(up-modify-goal 1 c:mod 0)", "(up-modify-sn 1 x:+ 2)"):
            m = Machine(script("(defrule (true) => (set-goal 1 7) "+cmd+")"), budget=5)
            with self.subTest(cmd=cmd), self.assertRaisesRegex(ScriptError, "start:1 #0"):
                m.scan(1, detail=True)
            self.assertFalse(m.state.goals)
            self.assertEqual(m.state.trace.total, 0)
            self.assertEqual(m.state.ms, -1)

    def test_zero_rhs_skips_only_division_and_continues_with_unchanged_goal(self):
        p = script("""
          (defrule (true) => (set-goal 101 0) (set-goal 102 43)
                  (up-modify-goal 102 g:/ 101) (up-modify-goal 103 c:/ 0)
                  (up-modify-goal 104 g:= 102) (up-modify-goal 102 c:/ 2))
          (defrule (goal 104 43) => (set-goal 105 1))
        """)
        m = Machine(p)
        a = m.scan(0)
        self.assertEqual(a.goals, {101: 0, 102: 22, 104: 43, 105: 1})
        self.assertEqual(a.state.counters["skipped-goal-division"], 2)
        self.assertFalse(a.state.approximations)
        with self.assertRaises(ScriptError):
            math32(43, "/", 0)
        broken = Machine(script("(defrule (true) => (up-modify-goal 11 c:/ 0) (unsupported))"))
        with self.assertRaises(ScriptError):
            broken.scan(0)
        self.assertEqual(broken.state.counters["skipped-goal-division"], 0)
        self.assertFalse(broken.state.trace.total)

    def test_clock_and_state_are_local(self):
        p = script("""
          (defrule (true) => (set-goal 4 my-player-number) (enable-timer 2 2) (disable-self))
          (defrule (timer-triggered 2) => (up-get-precise-time 0 5) (disable-timer 2))
          (defrule (true) => (up-get-timer c: 2 6) (generate-random-number 8))""")
        a, b = Machine(p, seat=5), Machine(p, seat=9)
        self.assertEqual(a.scan(100).goals, {4: 5, 6: 2100})
        clone = deepcopy(a)
        self.assertEqual(a.scan(2099).goals[6], 2100)
        self.assertEqual(a.state.roll, clone.scan(2099).state.roll)
        self.assertEqual(a.scan(2100).goals, {4: 5, 5: 2100, 6: -1})
        self.assertEqual(b.scan(2100).goals, {4: 9, 6: 4100})
        with self.assertRaises(ScriptError):
            a.scan(999)

    def test_zero_interval_reads_absolute_simulation_milliseconds(self):
        p = script("(defrule (true) => (up-set-timer c: 8 c: 0) (up-get-timer c: 8 9))")
        m = Machine(p)
        self.assertEqual(m.scan(500).goals[9], 500)
        self.assertEqual(m.scan(1500).goals[9], 1500)

    def test_signed_math_flags_and_trace(self):
        self.assertEqual(math32(2**31-1, "+", 1), -(2**31))
        for k, v in (("z/", -2), ("/", -3), ("mod", -1), ("%/", -250)):
            self.assertEqual(math32(-5, k, 2), v)
        self.assertEqual(math32(-201, "%*", 50), -100)
        self.assertEqual(flag32(7, "-", 3), 4)
        self.assertTrue(flag_test(7, "==", 5))
        t = Trace(1)
        t.add(2, 3, 4, "f", value=2)
        a = t.snapshot()
        t.add(3, 3, 4, "f", value=3)
        b = t.snapshot()
        self.assertEqual(b["total"], 2)
        self.assertNotEqual(a["sha256"], b["sha256"])
        self.assertEqual(first_difference(a["events"], b["events"])["index"], 0)
        self.assertIsNone(first_difference(a["events"], a["events"]))
