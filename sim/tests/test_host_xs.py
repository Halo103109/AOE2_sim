from copy import deepcopy
from struct import unpack
from unittest import TestCase

from sim.per.host_vm import Machine
from sim.per.language import ScriptError
from sim.per.xs_host import XS
from sim.per.xs_syntax import compile_xs
from sim.tests.test_host_vm import script


class CallTests(TestCase):
    def test_per_to_xs_to_action_and_ack(self):
        p = script("""
          (defrule (true) => (set-goal 500 9) (set-strategic-number 25 4)
                             (xs-script-call "Score"))
          (defrule (goal 501 2) (strategic-number 25 == 5)
             (up-compare-goal 502 c:> 10) => (up-modify-goal 503 g:= 502))
        """, """
          int count = 0;
          int weight(int x = 1) { return(x + xsGetStrategicNumber(25)); }
          void Score() {
            count = count + 1;
            xsSetGoal(502, weight(xsGetGoal(500)) + count);
            xsSetStrategicNumber(25, 5);
            xsSetGoal(501, 2);
          }
        """)
        m = Machine(p)
        self.assertEqual(m.scan(0).goals[503], 14)
        child = deepcopy(m)
        self.assertEqual(child.scan(1000).goals[503], 15)
        self.assertEqual(m.state.goals[503], 14)
        self.assertEqual(m.scan(1000).goals[503], 15)
        self.assertEqual(Machine(p, seat=2).scan(3000).goals[503], 14)

    def test_arrays_loops_and_missing_read(self):
        p = script('(defrule (xs-script-call "Check") => (set-goal 1 1))', """
          bool Check() {
            int a = xsArrayCreateInt(3, 0, "buffer");
            int i = 0;
            while (i < xsArrayGetSize(a)) {
              xsArraySetInt(a, i, xsArrayGetInt(a, i - 1) + 5);
              i = i + 1;
            }
            xsArrayResizeInt(a, 4);
            return(xsArrayGetInt(a, 2) == 15 && xsArrayGetInt(a, 3) == 0);
          }
        """)
        frame = Machine(p).scan(0)
        self.assertEqual(frame.goals[1], 1)
        self.assertEqual(frame.state.xs.default_reads, 1)

    def test_diagnostics_are_private_and_unpublished(self):
        p = script('(defrule (true) => (xs-script-call "Log"))', """
          void Log() {
            xsSetContextPlayer(3);
            xsCreateFile(true);
            xsWriteInt(-17);
            xsCloseFile();
            xsSetContextPlayer(-1);
            xsChatData("private");
          }
        """)
        ok = Machine(p, seat=3).scan(0)
        self.assertEqual(unpack("<i", ok.state.xs.log), (-17,))
        self.assertNotIn("private", str(ok.state.trace.snapshot()))
        with self.assertRaisesRegex(ScriptError, "cross-seat"):
            Machine(p).scan(0)

    def test_failed_calls_roll_back_all_changes(self):
        for body in ("xsCreateFile(true);", "xsSetContextPlayer(1);", "missing();",
                     "xsArraySetInt(99, 1, 2);", "Fail();", "xsSetGoal(16001, 1);"):
            p = script('(defrule (true) => (xs-script-call "Fail"))',
                       'int seen = 0; void Fail() { seen = 1; xsSetGoal(1, 9); '+body+' }')
            m = Machine(p)
            with self.subTest(body=body), self.assertRaises(ScriptError):
                m.scan(0)
            self.assertEqual(m.state.xs.values["seen"][1], 0)
            self.assertEqual(m.state.goals, {})

    def test_unresolved_call_is_not_an_ack(self):
        p = script('(defrule (true) => (xs-script-call "Missing") (set-goal 10 2))')
        with self.assertRaisesRegex(ScriptError, "undeclared function"):
            Machine(p).scan(0)

    def test_budget_and_parser_guards(self):
        lib = compile_xs({"test": "void Loop() { while(true) {} }"})
        with self.assertRaises(ScriptError):
            XS(lib, 1).call("Loop", {}, {}, limit=50)
        for src in ("/*", "int n = 7; int n = 9;", "void bad() { unknown; }",
                    "int n = 1 + xsGetGoal(10);", "rule Test active {}"):
            with self.subTest(src=src), self.assertRaises(ScriptError):
                XS(compile_xs({"test": src}), 1)
