"""Acceptance entry on self-written packages. No external script takes part.

The positive case is PER to XS to a paid, finished engine action. The verdict
"passed" covers these fixtures only, not a real script or the real game.
"""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from sim.per import host_accept
from sim.per.host import main
from sim.per.host_accept import accept
from sim.per.host_probe import probe
from sim.per.language import ScriptError, parse
from sim.per.xs_host import _Call
from sim.tests.test_host_vm import script

# XS decides: goal 11 is written by Decide only, and only it releases the order.
PER = """
(defrule (true) => (set-goal 10 4) (xs-script-call "Decide") (disable-self))
(defrule (goal 11 9) => (train villager) (disable-self))
"""
XS = "void Decide() { xsSetGoal(11, xsGetGoal(10) * 2 + 1); }"
ROOT = Path(__file__).resolve().parents[2]
TRAIN = "(defrule (true) => (train villager) (disable-self))"
# str.splitlines() breaks at these as well. None of them ends a physical line.
SEPARATORS = ("\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029")
# Expected faults of a constant initializer: division, types and float range.
BAD_GLOBALS = ("int a = 1/0;", "int a = 1%0;", 'bool a = "x" < 1;', 'int a = -"x";',
               "float a = 9999999999999999999999999.0*9999999999999999999999999.0;")


class AcceptTests(TestCase):
    def test_per_to_xs_to_a_finished_engine_action(self):
        report = accept(script(PER, XS), seconds=26, every=2, seed=11)
        self.assertEqual((report["status"], report["ok"]), ("passed", True))
        self.assertFalse(report["training_eligible"])
        self.assertIsNone(report["first_failure"])
        self.assertEqual((report["open_points"], report["static_gaps"]), ([], []))
        self.assertEqual(report["scans"]["committed"], 27)
        self.assertEqual((report["xs"]["calls"], report["xs"]["first_tick"]), (1, 0))
        orders = report["orders"]
        self.assertEqual(orders["sources"],
                         {"script": {"accepted": {"train/villager": 1}, "rejected": {}}})
        self.assertEqual(orders["first_accepted"],
                         {"tick": 0, "source": "script", "command": "train/villager"})
        self.assertEqual(report["completion"]["events"],
                         [{"tick": 50, "event": "trained", "item": "villager"}])
        self.assertEqual(report["completion"]["queued"], {})
        self.assertEqual(report["stock"]["initial"][0] - report["stock"]["final"][0], 50)
        self.assertFalse(report["assistance"]["used"])
        self.assertTrue(report["repeat"]["identical"])

    def test_the_order_depends_on_the_xs_result(self):
        report = accept(script(PER, XS.replace("* 2 + 1", "* 2")))
        self.assertEqual((report["status"], report["open_points"]),
                         ("inconclusive", ["no-accepted-script-order"]))
        self.assertEqual((report["xs"]["calls"], report["orders"]["sources"]), (1, {}))

    def test_order_in_progress_is_not_a_completion(self):
        report = accept(script(PER, XS), seconds=2)
        self.assertEqual(report["completion"],
                         {"events": [], "foundations": {}, "queued": {"villager": 1}})

    def test_missing_xs_names_the_rule_and_tick_in_both_modes(self):
        p = script(PER + '(defrule (game-time >= 2) => (xs-script-call "PrivateName"))', XS)
        for mode in ("strict", "diagnose"):
            with self.subTest(mode=mode):
                report = accept(p, mode=mode, seconds=4, every=2)
                self.assertEqual((report["status"], report["ok"]), ("failed", False))
                self.assertEqual(report["first_failure"], dict(
                    stage="scan", kind="missing-xs", tick=4, rule=2, operation="xs-script-call",
                    reason="", xs_calls_in_scan=1))
                # Evidence before the lost scan survives.
                self.assertEqual((report["scans"]["committed"], report["xs"]["calls"]), (2, 1))
                self.assertEqual(report["orders"]["first_accepted"]["command"], "train/villager")
                self.assertEqual(report["static_gaps"][0]["reason"], "unresolved XS")
                self.assertNotIn("PrivateName", json.dumps(report))

    def test_unsupported_builtin_inside_xs_is_missing_too(self):
        report = accept(script(PER, "void Decide() { xsEffectAmount(1, 2, 3, 4); }"))
        self.assertEqual((report["first_failure"]["kind"], report["first_failure"]["rule"]),
                         ("missing-xs", 0))

    def test_unknown_handler_is_never_a_no_op(self):
        for body, side in (("(true) => (made-up-action 3)", "action"),
                           ("(made-up-fact 3) => (do-nothing)", "fact")):
            p = script(PER + f"(defrule {body})", XS)
            for mode in ("strict", "diagnose"):
                with self.subTest(side=side, mode=mode):
                    report = accept(p, mode=mode)
                    first = report["first_failure"]
                    self.assertEqual((report["status"], first["kind"], first["tick"], first["rule"],
                                      first["operation"]),
                                     ("failed", "missing-handler", 0, 2, "made-up-"+side))
                    self.assertEqual(report["scans"]["committed"], 0)
                    self.assertEqual(report["orders"]["sources"], {})

    def test_unreached_gap_blocks_a_pass(self):
        report = accept(script(PER + "(defrule (false) => (made-up-action 3))", XS))
        self.assertEqual((report["status"], report["open_points"]), ("inconclusive", ["static-gaps"]))
        self.assertIsNone(report["first_failure"])
        self.assertEqual((report["static_gaps"][0]["operation"], report["static_gaps"][0]["first_rule"]),
                         ("made-up-action", 2))

    def test_strict_stops_where_diagnosis_first_deviates(self):
        p = script(PER + "(defrule (game-time >= 1) => (up-modify-goal 1 c:z/ 0))", XS)
        strict, loose = (accept(p, mode=mode, seconds=2) for mode in ("strict", "diagnose"))
        first = strict["first_failure"]
        self.assertEqual((strict["status"], first["kind"], first["reason"], first["tick"], first["rule"]),
                         ("failed", "approximate", "math:zero-divisor-preserve", 2, 2))
        self.assertEqual((loose["status"], loose["ok"]), ("diagnostic", False))
        self.assertIsNone(loose["first_failure"])
        self.assertEqual(loose["first_deviation"], dict(
            reason=first["reason"], calls=3, first_tick=first["tick"], first_rule=first["rule"]))
        self.assertTrue(loose["assistance"]["used"])

    def test_helper_orders_are_separate_and_never_a_pass(self):
        p = script(PER, XS)
        report = accept(p, mode="diagnose", auto_gather=True)
        self.assertEqual((report["status"], report["ok"]), ("diagnostic", False))
        self.assertEqual(report["orders"]["sources"]["script"]["accepted"], {"train/villager": 1})
        self.assertGreater(report["orders"]["sources"]["helper"]["accepted"]["gather"], 0)
        self.assertEqual(report["assistance"]["helper_orders"],
                         sum(report["orders"]["sources"]["helper"]["accepted"].values()))
        self.assertTrue(report["inputs"]["auto_gather"])
        with self.assertRaisesRegex(ValueError, "no labor assistance"):
            accept(p, auto_gather=True)

    def test_defaulted_xs_read_is_an_open_point(self):
        report = accept(script(PER, XS.replace("xsGetGoal(10)", "(4 + xsArrayGetInt(7, 7))")))
        self.assertEqual((report["status"], report["open_points"]), ("inconclusive", ["xs-default-reads"]))

    def test_setup_and_budget_failures_are_cases(self):
        report = accept(script(PER, "void Decide() { int a = 1; "))
        self.assertEqual((report["status"], report["first_failure"]["stage"]), ("failed", "setup"))
        self.assertEqual((report["first_failure"]["tick"], report["static_gaps"]), (None, []))
        report = accept(script("(defrule (true) => (up-jump-rule -1))"), budget=20)
        first = report["first_failure"]
        self.assertEqual((first["kind"], first["rule"], first["tick"]), ("budget", 0, 0))

    def test_unstable_repeat_is_reported(self):
        seeds = iter((1, 2))

        def drifting(program, **options):
            return probe(program, **dict(options, seed=next(seeds)))

        with patch.object(host_accept, "probe", drifting):
            report = accept(script("(defrule (true) => (generate-random-number 9999)"
                                   "(up-get-fact random-number 0 1) (up-log-data 0 0 g: 1) (train villager))"))
        self.assertEqual((report["status"], report["ok"]), ("diverged", False))
        self.assertFalse(report["repeat"]["identical"])

    def test_unlogged_register_drift_diverges_and_equal_seeds_do_not(self):
        p = script("(defrule (true) => (generate-random-number 9999) (up-get-fact random-number 0 1))"
                   + TRAIN)
        same = accept(p, seconds=1, seed=5)
        self.assertEqual((same["status"], same["repeat"]["identical"]), ("passed", True))
        self.assertEqual(same["state"], accept(p, seconds=1, seed=5)["state"])
        seeds = iter((1, 2))
        with patch.object(host_accept, "probe",
                          lambda program, **o: probe(program, **dict(o, seed=next(seeds)))):
            report = accept(p, seconds=1)
        self.assertEqual((report["status"], report["ok"], report["repeat"]["identical"]),
                         ("diverged", False, False))

    def test_a_transient_or_xs_only_difference_is_seen_without_quoting_state(self):
        # The second run gets one altered private value after its first scan.
        # The next scan overwrites goal 77, so only the chain can tell.
        p = script("(defrule (true) => (set-goal 77 1234567)) " + PER, "int hidden = 7654321; " + XS)

        def goal(state):
            state.goals[77] = 42

        def variable(state):
            state.xs.values["hidden"] = ("int", 42, False)

        for change, final_equal in ((goal, True), (variable, False)):
            with self.subTest(change=change.__name__):
                runs, reports = [], []

                class Altered(host_accept.Evidence):
                    def __init__(self):
                        super().__init__()
                        runs.append(self)

                    def settled(self, tick, ai):
                        if len(runs) == 2 and tick == 0:
                            change(ai.state)
                        super().settled(tick, ai)

                with patch.object(host_accept, "Evidence", Altered):
                    reports.append(accept(p, seconds=1))
                self.assertEqual((reports[0]["status"], reports[0]["repeat"]["identical"]),
                                 ("diverged", False))
                self.assertNotEqual(runs[0].state_chain, runs[1].state_chain)
                self.assertEqual(runs[0].state_final == runs[1].state_final, final_equal)
                self.assertEqual(set(reports[0]["state"]), {"chain", "final"})
                for value in reports[0]["state"].values():
                    self.assertRegex(value, r"\A[0-9a-f]{64}\Z")
                for text in ("1234567", "7654321", "hidden"):
                    self.assertNotIn(text, json.dumps(reports[0]))

    def test_expected_global_initializer_faults_are_setup_cases(self):
        for xs in BAD_GLOBALS:
            with self.subTest(xs=xs):
                report = accept(script(PER, xs + XS), seed=11)
                self.assertEqual((report["status"], report["ok"]), ("failed", False))
                self.assertEqual(report["first_failure"], dict(
                    stage="setup", kind="xs", tick=None, rule=None, operation="", reason="",
                    xs_calls_in_scan=0))
                self.assertEqual((report["inputs"]["seed"], len(report["input_digest"])), (11, 64))
                self.assertEqual(report["scans"]["committed"], 0)
                self.assertTrue(report["repeat"]["identical"])
        good = accept(script(PER, "int half = 9/2; float f = 1.0/4.0; bool b = 1 < 2;"
                             + XS.replace("* 2 + 1", "* 2 + half - 3")))
        self.assertEqual(good["status"], "passed")

    def test_unexpected_engine_errors_in_setup_stay_visible(self):
        p = script(PER, "int a = 1; " + XS)
        for error in (TypeError, ZeroDivisionError, RuntimeError):
            with self.subTest(error=error.__name__), patch.object(_Call, "execute", side_effect=error("engine")):
                with self.assertRaisesRegex(error, "engine"):
                    accept(p)

    def test_only_standard_newlines_end_a_comment(self):
        for sep in (*SEPARATORS, " "):
            with self.subTest(sep=ascii(sep)):
                p = script("(defrule (true) => (do-nothing))\n; note" + sep + TRAIN + "\n")
                report = accept(p)
                self.assertEqual((report["inputs"]["rules"], report["status"], report["open_points"]),
                                 (1, "inconclusive", ["no-accepted-script-order"]))
        for end in ("\n", "\r", "\r\n"):
            with self.subTest(end=ascii(end)):
                report = accept(script("(defrule (true) => (do-nothing))" + end + "; note" + end + TRAIN))
                self.assertEqual((report["inputs"]["rules"], report["status"]), (2, "passed"))

    def test_errors_and_rules_keep_their_physical_line(self):
        for end in ("\n", "\r", "\r\n"):
            for sep in SEPARATORS:
                with self.subTest(end=ascii(end), sep=ascii(sep)):
                    head = "; a" + sep + "b" + end + end + "; c" + sep + "#end-if" + end
                    self.assertEqual(script(head + TRAIN).rules[0].location.line, 4)
                    with self.assertRaisesRegex(ScriptError, r"start:4: unexpected bare token"):
                        script(head + "stray" + end + TRAIN)

    def test_the_older_per_subset_already_reads_comments_this_way(self):
        rule = "(defrule (true) => (train villager))"
        for sep in (*SEPARATORS, " "):
            self.assertEqual(len(parse(rule + "\n; note" + sep + rule + "\n").rules), 1)
        for end in ("\n", "\r", "\r\n"):
            self.assertEqual(len(parse(rule + end + "; note" + end + rule).rules), 2)

    def test_skipped_goal_divisions_are_counted_but_keep_the_verdict(self):
        report = accept(script("(defrule (true) => (set-goal 1 5) (up-modify-goal 1 c:/ 0))" + TRAIN),
                        seconds=1, every=1)
        self.assertEqual((report["status"], report["open_points"]), ("passed", []))
        self.assertEqual((report["scans"]["committed"], report["skipped"]), (3, {"goal_divisions": 3}))
        self.assertEqual(accept(script(PER, XS))["skipped"], {"goal_divisions": 0})

    def test_a_zero_second_window_is_one_scan_and_no_teacher_evidence(self):
        report = accept(script(PER, XS), seconds=0)
        self.assertEqual((report["status"], report["scans"]["committed"], report["end_tick"]),
                         ("passed", 1, 0))
        self.assertEqual(report["completion"]["events"], [])
        self.assertFalse(report["training_eligible"])

    def test_observer_leaves_the_probe_report_unchanged(self):
        options = dict(seconds=3, every=2, auto_gather=True, allow_approximate=True, between_scans=True)
        for code in (PER, PER + "(defrule (game-time >= 1) => (made-up-action))"):
            p = script(code, XS)
            self.assertEqual(probe(p, **options), probe(p, observer=host_accept.Evidence(), **options))


class EntryTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "private-folder"
        (self.root / "ai").mkdir(parents=True)
        (self.root / "xs").mkdir()
        self.write(PER)
        (self.root / "xs" / "seat.xs").write_text(XS, encoding="utf-8")

    def write(self, code):
        (self.root / "ai" / "secret-entry.per").write_text('(include "seat.xs")' + code, encoding="utf-8")

    def args(self, mode, *extra):
        return [mode, str(self.root), "ai/secret-entry.per", "--per-root", "ai", "--xs-root", "xs",
                "--roster", "--seed", "11", *extra]

    def call(self, mode, *extra):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(self.args(mode, *extra))
        for text in ("private-folder", "secret-entry", "Decide"):
            self.assertNotIn(text, out.getvalue())
        return code, json.loads(out.getvalue()), err.getvalue()

    def test_exit_codes_only_accept_a_strict_pass(self):
        code, report, err = self.call("strict", "--teams", "1,1,2", "--seat", "3", "--terrain", "coast")
        self.assertEqual((code, report["status"], err), (0, "passed", ""))
        self.assertEqual((report["inputs"]["seat"], report["inputs"]["scenario"]["terrain"]), (3, "coast"))
        self.assertIn("up-player-3", report["inputs"]["defines"])
        code, report, _ = self.call("diagnose")
        self.assertEqual((code, report["status"]), (3, "diagnostic"))
        self.write(PER + "(defrule (true) => (made-up-action))")
        code, report, _ = self.call("strict")
        self.assertEqual((code, report["first_failure"]["operation"]), (1, "made-up-action"))

    def test_strict_refuses_every_assistance_option(self):
        for option in ("--allow-approximate", "--auto-gather", "--between-scans"):
            with self.subTest(option=option), redirect_stderr(StringIO()) as err:
                with self.assertRaises(SystemExit) as stop:
                    main(self.args("strict", option))
                self.assertEqual(stop.exception.code, 2)
                self.assertIn("use diagnose", err.getvalue())

    def test_load_failure_keeps_local_detail_off_stdout(self):
        (self.root / "xs" / "seat.xs").unlink()
        code, report, err = self.call("strict")
        self.assertEqual((code, report["status"], report["first_failure"]["stage"]), (1, "failed", "load"))
        self.assertIn("seat.xs", err)
        self.assertNotIn("seat.xs", json.dumps(report))

    def test_global_initializer_fault_prints_a_report_with_inputs(self):
        for xs in BAD_GLOBALS:
            with self.subTest(xs=xs):
                (self.root / "xs" / "seat.xs").write_text(xs + XS, encoding="utf-8")
                code, report, err = self.call("strict")
                self.assertEqual((code, report["status"], report["first_failure"]["stage"], err),
                                 (1, "failed", "setup", ""))
                self.assertEqual(report["inputs"]["seed"], 11)

    def test_separate_interpreters_print_the_same_report(self):
        outputs = []
        for salt in ("1", "2"):
            done = subprocess.run(
                [sys.executable, "-B", "-m", "sim.per.host", *self.args("diagnose", "--auto-gather",
                                                                         "--seconds", "4")],
                cwd=ROOT, env=dict(os.environ, PYTHONHASHSEED=salt), capture_output=True, timeout=60)
            self.assertEqual(done.returncode, 3, done.stderr)
            outputs.append(done.stdout)
        self.assertEqual(outputs[0], outputs[1])

    def test_strict_cli_reachable_but_unexecuted_xs_gap_and_runtime_location(self):
        per = '(defrule (true) => (set-goal 7 VALUE) (xs-script-call "Gate") (train villager) (disable-self))'
        xs = ('void Leaf(){xsEffectAmount(0,0,0,0);} '
              'void Gate(){if(xsGetGoal(7)==1){Leaf();}}')
        (self.root / "xs" / "seat.xs").write_text(xs, encoding="utf8")
        for value, code, status in ((0, 3, "inconclusive"), (1, 1, "failed")):
            self.write(per.replace("VALUE", str(value)))
            done = subprocess.run([sys.executable, "-B", "-m", "sim.per.host", *self.args("strict")],
                                  cwd=ROOT, capture_output=True, text=True, timeout=20)
            r = json.loads(done.stdout)
            self.assertEqual((done.returncode, r["status"]), (code, status))
            self.assertTrue(r["repeat"]["identical"])
            self.assertEqual(r["static_gaps"], [dict(side="action", operation="xs-script-call",
                                                      reason="unsupported XS call", first_rule=0, count=1)])
            for name in ("Leaf", "Gate", "xsEffectAmount"):
                self.assertNotIn(name, done.stdout)
            if value:
                self.assertEqual((r["first_failure"]["kind"], r["first_failure"]["tick"],
                                  r["first_failure"]["rule"], r["first_failure"]["operation"]),
                                 ("missing-xs", 0, 0, "xs-script-call"))
            else:
                self.assertEqual((r["xs"]["calls"], r["orders"]["sources"]["script"]["accepted"]),
                                 (1, {"train/villager": 1}))
                self.assertIsNone(r["first_failure"])

    def test_reachable_xs_arity_defaults_cycles_and_unreachable_helpers(self):
        per = '(defrule (true) => (xs-script-call "Gate") (train villager) (disable-self))'
        cases = [
            ('void Unused(){notHere();} void Gate(){}', "passed", []),
            ('void Gate(int required){ }', "failed", ["XS operand count"]),
            ('void Leaf(int a){} void Gate(){if(false){Leaf();}}', "inconclusive", ["XS operand count"]),
            ('void Gate(){if(false){xsSetGoal(1);}}', "inconclusive", ["XS operand count"]),
            ('void Gate(){if(false){sqrt(1,2);}}', "inconclusive", ["XS operand count"]),
            ('void Gate(){if(false){int n=int();}}', "inconclusive", ["XS operand count"]),
            ('void Leaf(int a=missing()){} void Gate(){Leaf(1);}', "passed", []),
            ('void Leaf(int a=missing()){} void Gate(){if(false){Leaf();}}', "inconclusive", ["unsupported XS call"]),
            ('void Gate(){if(false){Hop();}} void Hop(){Gate(); notHere();}', "inconclusive", ["unsupported XS call"]),
        ]
        for xs, status, reasons in cases:
            with self.subTest(xs=xs):
                r = accept(script(per, xs))
                self.assertEqual(r["status"], status)
                self.assertEqual([g["reason"] for g in r["static_gaps"]], reasons)

    def test_cli_does_not_echo_literal_misplaced_in_an_operation(self):
        for fact, code, status in (("false", 3, "inconclusive"), ("true", 1, "failed")):
            self.write('(defrule (true) => (train villager) (disable-self))'
                       + f'(defrule ({fact}) => ("TEST LABEL"))')
            done = subprocess.run([sys.executable, "-B", "-m", "sim.per.host", *self.args("strict")],
                                  cwd=ROOT, capture_output=True, text=True, timeout=20)
            self.assertNotIn("TEST LABEL", done.stdout)
            r = json.loads(done.stdout)
            self.assertEqual((done.returncode, r["status"]), (code, status))
            self.assertEqual((r["static_gaps"][0]["operation"], r["static_gaps"][0]["first_rule"]),
                             ("invalid-operation", 1))
            if fact == "true":
                self.assertEqual((r["first_failure"]["operation"], r["first_failure"]["rule"],
                                  r["first_failure"]["tick"]), ("invalid-operation", 1, 0))
