"""Regression cases for repeated integer operands on the PER host."""
from types import SimpleNamespace
from unittest import TestCase

from sim.per.host_vm import Frame, Machine
from sim.per.language import ScriptError
from sim.tests.test_host_vm import script


class RegisterTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.program = script("(defrule (true) => (do-nothing))")

    def frame(self, fast=True, approximate=False):
        service = SimpleNamespace(constants={}, allow_approximate=approximate)
        f = Frame(Machine(self.program), 0, service)
        f._fast = fast
        # Warm the same literal table that future visits to a rule will read.
        for token in ("-1", "0", "1", "2", "3", "511", "512", "16000", "16001"):
            f.num(token)
        return f

    def test_signed_write_including_non_int_and_overflow(self):
        for raw, expected in (
                (-2147483648, -2147483648), (2147483647, 2147483647),
                (-2147483649, 2147483647), (2147483648, -2147483648),
                ((1 << 90) + 2, 2), (True, 1), (False, 0), (2.9, 2), ("-13", -13)):
            with self.subTest(raw=raw):
                f = self.frame()
                f.put(16000, raw)
                self.assertIs(type(f.goals[16000]), int)
                self.assertEqual(f.goals, {16000: expected})

    def test_conversion_failure_precedes_address_failure(self):
        f = self.frame()
        with self.assertRaises(TypeError):
            f.put(0, None)
        with self.assertRaisesRegex(ScriptError, "register 0 outside"):
            f.put(0, 15)
        self.assertFalse(f.goals)

    def test_bad_rhs_precedes_bad_destination_on_repeated_reads(self):
        for fast in False, True:
            with self.subTest(fast=fast):
                f = self.frame(fast)
                with self.assertRaisesRegex(ScriptError, "register 16001 outside"):
                    f.dispatch(("up-modify-goal", "0", "g:/", "16001"), False)
                with self.assertRaisesRegex(ScriptError, "register 0 outside"):
                    f.dispatch(("up-compare-goal", "0", "c:==", "1"), True)
                with self.assertRaisesRegex(ScriptError, "register 512 outside"):
                    f.dispatch(("up-modify-sn", "512", "c:=", "1"), False)
                self.assertFalse(f.goals or f.sn)

    def test_current_goal_drives_comparison_and_strategic_writes(self):
        for fast in False, True:
            f = self.frame(fast)
            compare = ("up-compare-const", "2", "g:==", "1")
            add = ("up-modify-sn", "511", "g:+", "1")
            self.assertEqual(f.get(1), -1)
            for value, expected, total in ((2, True, 2), (-3, False, -1), (0, False, -1)):
                f.put(1, value)
                self.assertIs(f.dispatch(compare, True), expected)
                f.dispatch(add, False)
                self.assertEqual(f.sn[511], total)
                self.assertTrue(f.dispatch(("strategic-number", "511", "c:==", str(total)), True))
                self.assertTrue(f.dispatch(("up-compare-sn", "511", "s:==", "511"), True))
            self.assertEqual(f.state.counters["up-modify-sn"], 3)

    def test_flags_and_division_still_report_each_approximation(self):
        results = []
        for fast in False, True:
            f = self.frame(fast, approximate=True)
            f.put(1, 0)
            f.put(2, 2)
            f.dispatch(("up-modify-flag", "1", "g:+", "2"), False)
            for pc in (11, 14):
                f.pc = f._rule = pc
                self.assertTrue(f.dispatch(("up-compare-flag", "1", "g:>=", "2"), True))
                f.dispatch(("up-modify-sn", "1", "c:z/", "0"), False)
                f.dispatch(("up-modify-goal", "3", "c:/", "0"), False)
            self.assertEqual(f.goals, {1: 2, 2: 2})
            self.assertFalse(f.sn)
            self.assertEqual(f.state.counters["skipped-goal-division"], 2)
            self.assertEqual(f.approximation_counts,
                             {"flag:ordered-bitmask": 2, "math:zero-divisor-preserve": 2})
            self.assertEqual(set(f.first_approximation.values()), {11})
            results.append((f.state.trace.snapshot(), f.state.counters))
        self.assertEqual(*results)

    def test_dynamic_scalar_and_diagnostic_tokens_stay_live(self):
        f = self.frame(approximate=True)
        f.put(1, 3)
        for value in (3, 7, 3):
            f.service.constants["unit-id"] = value
            self.assertIs(f.dispatch(("up-compare-goal", "1", "c:==", "unit-id"), True),
                          value == 3)
            self.assertTrue(f.dispatch(("up-compare-goal", "1", "c:==", "3-note"), True))
        self.assertEqual(f.approximation_counts, {"number:numeric-prefix": 3})
        self.assertNotIn("unit-id", f._literals)
        self.assertNotIn("3-note", f._literals)

    def test_invalid_syntax_and_strict_division_are_still_rejected(self):
        for fast in False, True:
            f = self.frame(fast)
            with self.assertRaisesRegex(ScriptError, "invalid operand prefix"):
                f.dispatch(("up-modify-goal", "0", "bad:+", "1"), False)
            with self.assertRaisesRegex(ScriptError, "unknown PER arithmetic"):
                f.dispatch(("up-modify-goal", "1", "c:?", "1"), False)
            with self.assertRaises(ScriptError) as error:
                f.dispatch(("up-modify-sn", "1", "c:/", "0"), False)
            self.assertEqual((error.exception.kind, error.exception.reason),
                             ("approximate", "math:zero-divisor-preserve"))
            self.assertFalse(f.goals or f.sn)
