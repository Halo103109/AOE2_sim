"""Offline public PER study, including a synthetic Studio registry and optional real AI ABI."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sim.model import Row
from sim.tests import studio_standin
from tools import per_scan_study as study

LIBRARY = os.environ.get("SIM_NATIVE_AI_LIBRARY", "")


class Study(unittest.TestCase):
    def invoke(self, *options, status=0):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = study.main(["--seconds", "1", "--repeats", "1", *options])
        self.assertEqual(err.getvalue(), "")
        report = json.loads(out.getvalue())
        self.assertEqual(code, status, report)
        self.assertFalse(report["training_eligible"])
        return report

    def partition(self, timing, ticks, scans):
        count = timing["pairs"]
        self.assertEqual(timing["samples"]["step"], count * ticks)
        self.assertEqual(timing["samples"].get("scan", 0), count * scans)
        self.assertEqual(len(timing["plain_ns"]), count)
        self.assertEqual(len(timing["probed_ns"]), count)
        self.assertEqual(len(timing["plain_cpu_ns"]), count)
        self.assertEqual(len(timing["probed_cpu_ns"]), count)
        self.assertEqual(timing["probe_delta_ns"], [
            b-a for a, b in zip(timing["plain_ns"], timing["probed_ns"], strict=True)])
        self.assertEqual(sum(timing["probed_ns"]), sum(timing["exclusive_ns"].values()))
        self.assertTrue(all(n >= 0 for n in timing["exclusive_ns"].values()))
        inside = timing["inclusive_ns"]
        own = timing["exclusive_ns"]
        self.assertEqual(inside["controller"], inside["scan"] + own.get("controller", 0))
        self.assertEqual(inside["native_run"], own.get("native_run", 0) + own.get("native_scan_call", 0))
        self.assertEqual(inside["scan"], sum(n for k, n in own.items() if k not in {
            "step", "driver", "issue", "observe", "acknowledge", "controller"}))

    def test_public_windows_include_ticks_without_scans_and_partial_tail(self):
        with patch.object(study.converted, "load", side_effect=AssertionError):
            report = self.invoke("--case", "script-small", "--seconds", "5", "--window", "2")
        self.assertEqual(report["status"], "matched")
        self.assertEqual(report["checked_ticks"], 10)
        self.assertEqual(report["native"], "not_loaded")
        self.assertEqual(len(report["trace_sha256"]), 64)
        self.assertEqual(report["seats"]["2"]["period"], 6)
        self.assertEqual([row["start_tick"] for row in report["windows"]], [0, 4, 8])
        for row, scans, ticks in zip(report["windows"], [2, 2, 0], [4, 4, 2], strict=True):
            self.assertEqual(row["execution"]["status"], "not_loaded")
            self.assertEqual(row["ticks"], ticks)
            self.assertEqual(row["end"]["tick"], row["end_tick"])
            self.assertEqual(sum(s["scans"] for s in row["seats"].values()), scans)
            self.assertEqual(set(row["timing"]), {"python"})
            self.partition(row["timing"]["python"], ticks, scans)

    def test_actual_approximation_and_command_are_distinct_from_fallback(self):
        report = self.invoke("--case", "services", "--repeats", "2")
        row, = report["windows"]
        self.assertEqual(row["execution"]["steps_outside_rust"], 4)
        self.assertNotIn("fallback", row["execution"])
        for seat in row["seats"].values():
            self.assertEqual((seat["commands"], seat["receipts"], seat["rejected"]), (1, 1, 0))
            self.assertEqual((seat["approximations"], seat["unavailable_or_unknown"]), (1, 1))
        timing = row["timing"]["python"]
        self.partition(timing, 2, 2)
        samples = timing["samples"]
        self.assertEqual((samples["service_fact"], samples["service_action"], samples["fact_approximation"]),
                         (8, 4, 4))
        again = self.invoke("--case", "services")
        self.assertEqual(report["trace_sha256"], again["trace_sha256"])
        self.assertEqual(row["end"], again["windows"][0]["end"])

    def test_strict_refusal_is_not_a_completed_scan_or_a_fallback(self):
        result = self.invoke("--case", "services-strict", status=2)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["native"], "not_loaded")
        error = result["failed_run"]
        self.assertEqual((error["phase"], error["seat"], error["tick"]), ("script", 1, 0))
        self.assertTrue(error["approximation_required"])
        self.assertNotIn("windows", result)

    def test_receipt_serial_alone_can_reject_an_otherwise_equal_probe(self):
        ack, scan = study._Tap.acknowledge, study.Machine.scan
        original = study.Services.invoke

        def perturb(tap, tick, receipts):
            ack(tap, tick, receipts)
            if study.Machine.scan is not scan:
                tap.receipts = tuple(Row.of(*r, serial=(123456, tick)) for r in receipts)

        with patch.object(study._Tap, "acknowledge", perturb):
            result = self.invoke("--case", "services", status=1)
        self.assertEqual(result["first_difference"], {"tick": 0, "parts": ["receipts"]})
        self.assertNotIn("windows", result)
        self.assertIs(study.Machine.scan, scan)
        self.assertIs(study.Services.invoke, original)

    def test_timed_control_has_no_tap_or_probe_and_must_match_validation(self):
        advance, scan = study.Battle.advance, study.Machine.scan

        def perturb(battle, count):
            advance(battle, count)
            if count > 1 and study.Machine.scan is scan:
                if isinstance(battle.s.controllers[1], study.HostController):
                    battle.world.commanded.clear()

        with patch.object(study.Battle, "advance", perturb):
            result = self.invoke("--case", "services", status=1)
        self.assertEqual(result["first_difference"], {"tick": 2, "parts": ["commanded"]})
        self.assertFalse(result["failed_run"]["probed"])
        self.assertEqual(result["failed_run"]["round"], 1)

    def test_native_stats_use_deltas_and_fixed_categories_only(self):
        before = {"calls": {"scan": 2}, "python": {"command:private-op": 2}, "rules_native": 10,
                  "units_native": 3, "xs_calls_native": 1}
        after = dict(before, calls={"scan": 3},
                     python={"command:private-op": 5, "private": 2, "sites:custom-grid": 1})
        row = study._native(before, after, 9)
        self.assertEqual(row["calls"]["scan"], 1)
        self.assertEqual(row["status"], "no_rules")
        self.assertEqual(row["steps_outside_rust"], 9)
        self.assertEqual(row["fallback"], {"command": 3, "other": 2, "non_per": 1})
        with self.assertRaises(ValueError):
            study._native(before, dict(after, rules_native=20), 9)
        with self.assertRaises(ValueError):
            study._native(before, dict(before, rules_native=12), 9)
        with self.assertRaises(ValueError):
            study._native(before, dict(after, python={}), 9)

    def test_handoffs_count_resumptions_excluding_non_per_queries(self):
        meter = study.Meter()
        execution = {"fallback": {"short-stretch": 1, "non_per": 7}}
        with self.assertRaises(ValueError):
            meter.verify({}, 0, execution)
        meter.calls["python_resume"] = 1
        meter.verify({}, 0, execution)

    def test_no_silent_fallback_or_echo_of_invalid_arguments(self):
        with TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "secret-library")
            report = self.invoke("--native", path, status=2)
            self.assertEqual(report["native"], "load_failed")
            self.assertNotIn("secret", json.dumps(report))
        for args in (["--window", "0"], ["--seconds", "-1"], ["--repeats", "0"],
                     ["--ai", "secret"], ["--case", "secret"], ["--secret-path"]):
            with self.subTest(args=args):
                error = StringIO()
                with redirect_stderr(error), self.assertRaises(SystemExit) as caught:
                    study.main(args)
                self.assertEqual(caught.exception.code, 2)
                self.assertNotIn("secret", error.getvalue())

    def test_registered_success_load_error_and_script_error_do_not_publish_private_data(self):
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            studio_standin.write(base)
            manifest = base / "secret-registry"
            script = base / "secret-name.per"
            manifest.write_text(json.dumps({"secret-key": {
                "label": "secret-label", "root": ".", "entry": script.name, "approximate": True}}), encoding="utf8")
            options = ["--ai", "secret-key", "--profiles", tmp, "--ai-config", str(manifest)]
            # The unmodified production loader must reject this stand-in.
            refused = self.invoke(*options, status=2)
            with studio_standin.pinned():
                script.write_text('(defrule (true) => (up-change-name "secret-name"))', encoding="utf8")
                good = self.invoke(*options)
                self.assertEqual(good["case"], "registered")
                self.assertNotIn("initial", good)
                self.assertNotIn("trace_sha256", good)
                self.assertNotIn("end", good["windows"][0])
                script.write_text("(defrule (true) => (secret-unknown-operation))", encoding="utf8")
                failed = self.invoke(*options, status=2)
                self.assertEqual(failed["failed_run"]["phase"], "script")
                self.assertFalse(failed["failed_run"]["approximation_required"])
                self.assertNotIn("windows", failed)
                script.unlink()
                missing = self.invoke(*options, status=2)
            for row in (refused, good, failed, missing):
                text = json.dumps(row)
                self.assertNotIn("secret", text)
                self.assertNotIn(base.name, text)

    @unittest.skipUnless(LIBRARY, "requires SIM_NATIVE_AI_LIBRARY")
    def test_native_rule_and_xs_coverage_with_pure_python_last(self):
        run, scan = study.ai._Session.run, study.Machine.scan
        report = self.invoke("--native", LIBRARY, "--repeats", "2", "--seconds", "4", "--window", "3")
        self.assertEqual(report["native"], "executed")
        self.assertIsNone(study.ai.current_ai())
        self.assertIs(study.ai._Session.run, run)
        self.assertIs(study.Machine.scan, scan)
        for row, ticks, builds in zip(report["windows"], (6, 2), (2, 0), strict=True):
            counts = row["execution"]
            self.assertEqual(counts["status"], "executed")
            self.assertEqual(counts["calls"]["compile"], builds)
            self.assertGreater(counts["xs_calls_native"], 0)
            self.assertGreater(counts["rules_native"], 0)
            self.assertEqual(counts["rules_native"] + counts["steps_outside_rust"],
                             sum(s["steps"] for s in row["seats"].values()))
            self.assertNotIn("scan:unadapted-service", counts["fallback"])
            for timing in row["timing"].values():
                self.partition(timing, ticks, 2)
            self.assertEqual(row["timing"]["native"]["samples"]["native_scan_call"],
                             2 * counts["calls"]["scan"])

    @unittest.skipUnless(LIBRARY, "requires SIM_NATIVE_AI_LIBRARY")
    def test_loading_and_even_entering_scan_are_insufficient(self):
        for minimum, calls in (("8", 0), ("1", 2)):
            result = self.invoke("--native", LIBRARY, "--minimum", minimum, "--case", "services", status=3)
            self.assertEqual(result["native"], "no_rules")
            row, = result["windows"]
            execution = row["execution"]
            self.assertEqual(execution["calls"]["scan"], calls)
            self.assertEqual(execution["rules_native"], 0)
            self.assertEqual(sum(execution["fallback"].values()), 4)
            self.assertEqual(row["timing"]["native"]["samples"]["python_resume"], 4)
            self.partition(row["timing"]["native"], 2, 2)
