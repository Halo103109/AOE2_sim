"""Check the offline match observer without using or updating installed data."""
from collections import Counter
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from sim import converted, Grid, Order, Slot, World
from sim.per.host_restart import machine_digest
from sim.per.sources import MappingSource
from sim.rules import digest
from sim.studio.packages import LocalAI
from sim.tests import studio_standin as standin
from tools import worker_windows as windows
from tools.behavior_profile import build_research, freeze_research, restore_research


class WindowTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(standin.pinned())
        book = deepcopy(standin.BOOK)
        book["systems"].pop("navigation", None)
        book["economy"].pop("gather_access", None)
        self.enterContext(patch.object(converted, "BOOK", digest(book)))
        self.profile = replace(standin.profiles()["match"], options=book)
        text = b"(defrule (true) => (set-strategic-number sn-wood-gatherer-percentage 100) (disable-self))"
        pack = LocalAI("PRIVATE LABEL", MappingSource({"script": text}), "script",
                       approximate=True, gather=True)
        self.scripts = {"test": pack}

    def make(self, *, trace=True, limit=180, variant="baseline"):
        config = dict(mode="match", limit_s=limit, seed=91, seats=[dict(ai="test"), dict(ai="test")])
        return build_research(config, self.profile, variant=variant, trace=trace, scripts=self.scripts)

    def test_windows_account_for_every_step_without_changing_any_orders(self):
        b, reference = self.make(), self.make()
        reference.start()
        reference.advance(180)
        rows = []
        result = windows.observe(b, seconds=90, window_s=40, on_window=rows.append)
        self.assertEqual([r["to_tick"] for r in rows], [80, 160, 180])
        self.assertEqual(result["status"], "observation_limit")
        self.assertEqual(result["windows"], rows)
        self.assertTrue(result["reconciliation"]["ok"])
        self.assertEqual(result["seed"], 91)
        self.assertEqual(Counter(e['event'] for e in b.world.events), result["event_types"])
        self.assertFalse(result["training_eligible"])
        self.assertNotIn("PRIVATE LABEL", json.dumps(result))
        self.assertEqual(result["world"], reference.world.checksum())
        self.assertEqual(b.world.events, reference.world.events)
        self.assertEqual(result["event_count"], len(reference.world.events))
        for k, ai in reference.s.controllers.items():
            self.assertEqual(result["controllers"][str(k)], machine_digest(ai))
            records = [row["seats"][str(k)] for row in rows]
            self.assertEqual(sum(r["scans"] for r in records), b.decisions[k])
            self.assertEqual(sum(r["approximation_calls"] for r in records), b.approximations[k])
            self.assertGreater(sum(r["helper_gather_proposals"] for r in records), 0)
            deliveries = sum(r["flows"]["delivered"]["wood"] for r in records)
            self.assertGreater(deliveries, 0)
            self.assertEqual(deliveries, reference.world.players[k].totals["delivered"][1])
            for r in records:
                self.assertEqual(r["last_scan"]["shares"]["wood"], 100)
                self.assertEqual("wood" in r["last_delivery_tick"], r["flows"]["delivered"]["wood"] > 0)
            for key in ("accepted", "rejected"):
                actual = sum((Counter(r[key]) for r in records), Counter())
                expected = Counter(e["verb"] for e in reference.world.events
                                   if e["event"] == key and e["owner"] == k)
                self.assertEqual(actual, expected)

    def test_window_since_restored_point_does_not_recount_earlier_income(self):
        b = self.make(variant="combined")
        earlier = windows.observe(b, seconds=50)
        point = freeze_research(b)
        other = restore_research(point, self.make(variant="combined"))
        left = windows.observe(b, seconds=40)
        right = windows.observe(other, seconds=40)
        self.assertEqual(left["from_tick"], earlier["tick"])
        self.assertEqual(left, right)
        self.assertNotEqual(left["events"], earlier["events"])
        self.assertEqual(sum(row["seats"]["1"]["scans"] for row in right["windows"]),
                         other.decisions[1] - sum(row["seats"]["1"]["scans"] for row in earlier["windows"]))

    def test_truncated_or_disabled_setup_events_are_rejected_before_advancing(self):
        b = self.make(trace=False)
        for trace in (False, True):
            b.world.trace = trace
            with self.assertRaisesRegex(ValueError, "full event"):
                windows.observe(b, seconds=1)
            self.assertEqual(b.world.tick, 0)
        b = self.make()
        b.world.events.pop()
        with self.assertRaises(ValueError):
            windows.observe(b, seconds=2)

    def test_same_length_but_missing_event_type_rejected(self):
        b = self.make()
        b.world.events[0] = dict(b.world.events[0], event="unknown_type")
        with self.assertRaisesRegex(ValueError, "event kinds"):
            windows.observe(b, seconds=5)
        self.assertEqual(b.world.tick, 0)

    def test_only_count_builder_interruptions_on_a_new_scan(self):
        b = self.make()
        ai = SimpleNamespace(last_view=SimpleNamespace(tick=4), orders=[], approximation_counts={},
                             strategic={}, blocked=[("build", "farm", "approach_interrupted"),
                                                    ("build", "house", "approach_interrupted"),
                                                    ("build", "farm", "insufficient_resources")])
        window = windows._Window(b, 1)
        with patch.dict(b.s.controllers, {1: ai}):
            window.scan(b, 4)
            window.scan(b, 5)
        row = window.close(b)
        self.assertEqual(row["build_approach_interruptions"], 2)
        self.assertEqual(row["farm_approach_interruptions"], 1)
        self.assertEqual(row["rejected"], {})

    def test_timeout_is_neither_script_error_nor_observation_limit(self):
        b = self.make(limit=5)
        r = windows.observe(b, seconds=70, window_s=3)
        self.assertEqual((r["tick"], r["status"], r["winners"]), (10, "timeout", []))
        self.assertTrue(r["reconciliation"]["ok"])

    def test_execution_error_has_no_false_clean_ledger_or_script_body(self):
        b = self.make()
        with patch.object(type(b.s.controllers[1]), "__call__", side_effect=ValueError("sensitive path")):
            r = windows.observe(b, seconds=30)
        self.assertEqual((r["tick"], r["status"]), (0, "execution_error"))
        self.assertIsNone(r["reconciliation"])
        self.assertNotIn("sensitive path", json.dumps(r))

    def test_changed_input_or_claim_does_not_produce_a_verified_report(self):
        b = self.make()
        b.s.source["seed"] = 444
        with self.assertRaisesRegex(ValueError, "research match inputs"):
            windows.observe(b, seconds=1)
        self.assertEqual(b.world.tick, 0)
        b = self.make()

        def tamper(_):
            b.s.controllers[2].independent_rally = True

        with self.assertRaisesRegex(ValueError, "research controller settings"):
            windows.observe(b, seconds=2, on_window=tamper)

    def test_bad_limits_are_rejected_and_existing_outputs_preserved(self):
        for x, y in ((0, 1), (1, False), (1.1, 1), (1, -1)):
            with self.assertRaises(ValueError):
                windows.observe(self.make(), seconds=x, window_s=y)
        with TemporaryDirectory() as d:
            path = Path(d) / "report.json"
            path.write_text("keep", encoding="utf8")
            with patch("sys.stderr"), self.assertRaises(SystemExit):
                windows.main(["--ai", "test", "--output", str(path)])
            self.assertEqual(path.read_text(encoding="utf8"), "keep")


class AccountingTests(unittest.TestCase):
    def test_garrison_does_not_count_as_free_labor(self):
        w = World(Grid.plain(36, 24), [Slot(1), Slot(2)], hz=2)
        tc = w.spawn(1, "town_center", (6, 7))
        w.spawn(2, "house", (30, 20))
        u = w.spawn(1, "villager", (9.5, 7.5))
        w.spawn(1, "villager", (13.5, 7.5))
        w.step({1: [Order(u, "board", tc)]})
        w.advance(until=16)
        snap = windows._workforce(w, 1)
        self.assertEqual((snap["inside"], snap["idle_outside"], snap["workers"]), (1, 1, 2))

    def test_last_scan_preserves_distinction_between_seen_and_remembered_food(self):
        view = SimpleNamespace(tick=20, resources=[(-1, "food", (0, 0), 4, "land", 19),
                                                 (-2, "food", (1, 0), 0, "land", 20),
                                                 (-3, "wood", (1, 0), 7, "land", 20)])
        result = windows._script_view(SimpleNamespace(last_view=view, strategic={117: 40}))
        self.assertEqual(result, dict(tick=20, visible_nonempty={"wood": 1},
                                      remembered_nonempty={"food": 1}, shares={"food": 40}))


if __name__ == "__main__":
    unittest.main()
