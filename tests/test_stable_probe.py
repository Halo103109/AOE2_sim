"""Public harness checks only. No private registry, service or original game data."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from unittest import TestCase
from unittest.mock import patch

from tools import stable_probe as probe


class SerialProbe(TestCase):
    def test_public_per_xs_and_fresh_interpreter(self):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = probe.main(["--fixture", "--seconds", "4", "--resume-at", "3"])
        self.assertEqual(code, 0, err.getvalue())
        r = json.loads(out.getvalue())
        self.assertTrue(r["fixture"])
        self.assertIsNone(r["build"])
        self.assertFalse(r["training_eligible"])
        self.assertEqual(r["compared_frames"], 9)
        self.assertEqual(r["scans"], [4, 4])
        self.assertTrue(all(r["xs_calls"]))
        self.assertEqual(r["resumed_ticks"], 5)
        self.assertEqual(r["termination"], "observation_limit")
        self.assertTrue(r["reconciliation"])
        self.assertEqual(r["failed_gates"], [])
        self.assertIsNone(r["research"])
        self.assertEqual([s["passenger_conflicts"]["scans"] for s in r["combat"]["seats"]], [0, 0])
        self.assertTrue(r["combat"]["farm_receipts_match"])
        self.assertEqual(sum(sum(s["damage_by_source"].values()) for s in r["combat"]["seats"]), r["damage_events"])
        self.assertEqual([s["focus_zero"]["uses"] for s in r["combat"]["seats"]], [0, 0])
        self.assertEqual([s["recent_population"]["scans"] for s in r["combat"]["seats"]], [4, 4])
        self.assertEqual([v["tick"] for v in r["combat"]["samples"]], [8])

    def test_experiments_and_outcome_gates_refuse_fixture_and_strict_modes_before_loading(self):
        for flag in ("--research-focus-zero", "--research-posture", "--research-building-guard",
                     "--research-independent-rally", "--research-idle-farms", "--research-spent-search",
                     "--research-site-renewal", "--require-army-damage", "--require-no-rejections"):
            for mode in (["--fixture"], ["--live", "--strict-boundary"]):
                with self.subTest(mode=mode, flag=flag), patch.object(probe, "inputs") as inputs:
                    with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                        probe.main([*mode, flag])
                    inputs.assert_not_called()

    def test_live_requires_independent_inputs_before_building(self):
        with patch.dict(probe.os.environ, {}, clear=True), redirect_stderr(StringIO()) as error:
            self.assertEqual(probe.main(["--live"]), 2)
        self.assertIn("AOE2_TEST_PROFILES", error.getvalue())

    def test_mismatch_is_located_without_exposing_the_observation(self):
        row = dict(tick=14, observations="private", orders_and_receipts="expected")
        for field in ("observations", "orders_and_receipts"):
            with self.subTest(field=field), self.assertRaises(probe.CheckFailed) as error:
                probe.compare(row, {**row, field: "other"})
            self.assertEqual(str(error.exception), field + " at tick 14")
