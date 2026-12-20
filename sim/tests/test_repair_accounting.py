"""Focused tests for paid repair spend events, accounting closure, and visibility isolation."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict
from fractions import Fraction
import json
from math import ceil
from pathlib import Path
import tempfile
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.accounting import SCHEMA, summarize
from sim.economy import audit
from sim.perspectives import export_seat
from sim.session import Session

STANDARD_RULES = Rules.load(Path(__file__).resolve().parents[1] / "standard.json")


def _summarize_clean(tc: unittest.TestCase, world: World) -> dict:
    dirty_before = world._dirty
    events_before = len(world.events)
    counts_before = dict(world.counts)
    rep = summarize(world)
    tc.assertEqual(world._dirty, dirty_before)
    tc.assertEqual(len(world.events), events_before)
    tc.assertEqual(dict(world.counts), counts_before)
    checksum_before = world.checksum()
    tc.assertEqual(rep, summarize(world))
    tc.assertEqual(world.checksum(), checksum_before)
    decoded = json.loads(json.dumps(rep, allow_nan=False))
    tc.assertEqual(decoded["schema"], SCHEMA)
    return decoded


class RepairAccountingTest(unittest.TestCase):
    def test_multi_resource_repair_work_only_ticks_and_atomic_halt(self):
        # Tower costs (0, 50, 0, 125), 850 HP. Repairing 250 HP costs:
        # wood = ceil(25 * 250 / 850) = 8, stone = ceil(62.5 * 250 / 850) = 19.
        w = World(
            Grid.plain(24, 16),
            [Slot(1, age=3, stock=(0, 100, 0, 100)), Slot(2, age=3)],
            rules=STANDARD_RULES,
            systems={"construction": {}},
            trace=True,
        )
        tower = w.spawn(1, "tower", (12, 8), hp=600)
        vil = w.spawn(1, "villager", (5.5, 8.5))  # starts out of repair range
        w.issue({1: [Order(vil, "repair", tower)]})

        # Walking ticks must not emit repair_paid.
        w.advance(until=1)
        self.assertEqual(w.counts["repair_paid"], 0)
        self.assertEqual(w.units[tower].hp, 600)

        w.advance(until=30)
        audit(w)
        self.assertEqual(w.units[tower].hp, 850.0)

        paid_events = [e for e in w.events if e["event"] == "repair_paid"]
        expected_wood = ceil(Fraction(50) * Fraction(1, 2) * Fraction(250, 850))
        expected_stone = ceil(Fraction(125) * Fraction(1, 2) * Fraction(250, 850))
        # Total healing takes 250 / 3.125 = 80 ticks; work-only ticks must not emit events.
        self.assertGreater(len(paid_events), 0)
        self.assertLess(len(paid_events), 80)
        for ev in paid_events:
            self.assertEqual(ev["owner"], 1)
            self.assertEqual(ev["actor"], vil)
            self.assertEqual(ev["worker"], vil)
            self.assertEqual(ev["target"], tower)
            self.assertTrue(any(ev["cost"]))
            self.assertTrue(all(type(v) is int and v >= 0 for v in ev["cost"]))
        self.assertEqual(sum(e["cost"][1] for e in paid_events), expected_wood)
        self.assertEqual(sum(e["cost"][3] for e in paid_events), expected_stone)

        rep = _summarize_clean(self, w)
        self.assertTrue(rep["reconciliation"]["ok"], rep["reconciliation"]["errors"])
        econ = rep["players"]["1"]["economy"]
        self.assertEqual(econ["spent_by_category"]["repair"]["wood"], expected_wood)
        self.assertEqual(econ["spent_by_category"]["repair"]["stone"], expected_stone)
        self.assertEqual(econ["spent_by_category"]["repair"]["total"], expected_wood + expected_stone)
        self.assertEqual(econ["event_totals"]["spent"], econ["spent"])

        # Atomic multi-resource halt: plenty of wood but 0 stone -> 0 debits, 0 repair_paid.
        w_fail = World(
            Grid.plain(24, 16),
            [Slot(1, age=3, stock=(0, 100, 0, 0)), Slot(2, age=3)],
            rules=STANDARD_RULES,
            systems={"construction": {}},
            trace=True,
        )
        t2 = w_fail.spawn(1, "tower", (12, 8), hp=600)
        v2 = w_fail.spawn(1, "villager", (10.5, 8.5))
        w_fail.issue({1: [Order(v2, "repair", t2)]})
        w_fail.step()
        audit(w_fail)
        self.assertEqual(w_fail.counts["repair_halted"], 1)
        self.assertEqual(w_fail.counts["repair_paid"], 0)
        self.assertEqual(w_fail.players[1].stock, [0, 100, 0, 0])
        rep_fail = _summarize_clean(self, w_fail)
        self.assertTrue(rep_fail["reconciliation"]["ok"], rep_fail["reconciliation"]["errors"])
        self.assertEqual(rep_fail["players"]["1"]["economy"]["spent_by_category"]["repair"]["total"], 0)

    def test_multi_worker_repair_and_zero_rate_extra_worker_no_double_charge(self):
        w = World(
            Grid.plain(24, 16),
            [Slot(1, age=3, stock=(0, 500, 0, 0)), Slot(2, age=3)],
            rules=STANDARD_RULES,
            systems={"construction": {}},
            trace=True,
        )
        barracks = w.spawn(1, "barracks", (12.5, 8.5), hp=900)  # missing 300 HP -> 22 wood
        va = w.spawn(1, "villager", (10.5, 8.5))
        vb = w.spawn(1, "villager", (14.5, 8.5))
        w.issue({1: [Order(va, "repair", barracks), Order(vb, "repair", barracks)]})
        w.advance(until=25)
        audit(w)
        self.assertEqual(w.units[barracks].hp, 1200.0)

        paid = [e for e in w.events if e["event"] == "repair_paid"]
        self.assertEqual(sum(e["cost"][1] for e in paid), 22)
        workers_seen = {e["worker"] for e in paid}
        self.assertTrue(workers_seen <= {va, vb})
        self.assertEqual(len(workers_seen), 2)
        rep = _summarize_clean(self, w)
        self.assertTrue(rep["reconciliation"]["ok"], rep["reconciliation"]["errors"])
        self.assertEqual(rep["players"]["1"]["economy"]["spent_by_category"]["repair"]["wood"], 22)

        # Extra worker with repair_extra_worker_rate=0 records presence only and never pays.
        w_zero = World(
            Grid.plain(24, 16),
            [Slot(1, age=3, stock=(0, 500, 0, 0)), Slot(2, age=3)],
            rules=STANDARD_RULES,
            systems={"construction": {"repair_extra_worker_rate": 0}},
            trace=True,
        )
        b2 = w_zero.spawn(1, "barracks", (12.5, 8.5), hp=1100)
        w1 = w_zero.spawn(1, "villager", (10.5, 8.5))
        w2 = w_zero.spawn(1, "villager", (14.5, 8.5))
        w_zero.issue({1: [Order(w1, "repair", b2), Order(w2, "repair", b2)]})
        w_zero.advance(until=15)
        audit(w_zero)
        paid_z = [e for e in w_zero.events if e["event"] == "repair_paid"]
        self.assertTrue(paid_z)
        self.assertTrue(all(e["worker"] == w1 for e in paid_z))
        rep_z = _summarize_clean(self, w_zero)
        self.assertTrue(rep_z["reconciliation"]["ok"], rep_z["reconciliation"]["errors"])

    def test_repair_under_fire_target_destroyed_and_worker_killed_reconcile(self):
        # 1. Target destroyed mid-repair (no repaired event; internal _repair deleted on_death).
        w = World(
            Grid.plain(24, 16),
            [Slot(1, age=3, stock=(0, 200, 0, 0)), Slot(2, age=3)],
            rules=STANDARD_RULES,
            systems={"construction": {}},
            trace=True,
        )
        house = w.spawn(1, "house", (11, 8), hp=60)
        vil = w.spawn(1, "villager", (9.5, 8.0))
        ram = w.spawn(2, "ram", (13.5, 8.0))
        w.issue({
            1: [Order(vil, "repair", house)],
            2: [Order(ram, "attack", w.contact_id(2, house))],
        })
        w.advance(until=10)
        audit(w)
        self.assertNotIn(house, w.units)
        self.assertEqual(w.counts["repaired"], 0)
        self.assertGreater(w.counts["repair_paid"], 0)
        self.assertEqual(w.construction.state()["repair"], {})
        rep = _summarize_clean(self, w)
        self.assertTrue(rep["reconciliation"]["ok"], rep["reconciliation"]["errors"])
        self.assertGreater(rep["players"]["1"]["economy"]["spent_by_category"]["repair"]["wood"], 0)

        # 2. Repairing worker killed mid-repair.
        w2 = World(
            Grid.plain(24, 16),
            [Slot(1, age=3, stock=(0, 200, 0, 0)), Slot(2, age=3)],
            rules=STANDARD_RULES,
            systems={"construction": {}},
            trace=True,
        )
        h2 = w2.spawn(1, "house", (11, 8), hp=200)
        v2 = w2.spawn(1, "villager", (9.5, 8.0), hp=15)
        k = w2.spawn(2, "knight", (8.0, 8.0))
        w2.issue({1: [Order(v2, "repair", h2)], 2: [Order(k, "attack", w2.contact_id(2, v2))]})
        w2.advance(until=8)
        audit(w2)
        self.assertNotIn(v2, w2.units)
        self.assertIn(h2, w2.units)
        self.assertGreater(w2.counts["repair_paid"], 0)
        rep2 = _summarize_clean(self, w2)
        self.assertTrue(rep2["reconciliation"]["ok"], rep2["reconciliation"]["errors"])
        self.assertEqual(
            rep2["players"]["1"]["economy"]["spent_by_category"]["repair"]["wood"],
            w2.players[1].totals["spent"][1],
        )

    def test_visibility_isolation_hidden_and_visible_repairs_never_leak_to_opponent(self):
        # Compare two sessions identical for seat 2; seat 1 repairs a hidden house in only one.
        def build_scenario(damage_hp: int):
            return {
                "schema": "sim.scenario.v1",
                "map": {"width": 48, "height": 24},
                "hz": 4,
                "victory": "conquest",
                "limit_s": 120,
                "systems": {"construction": {}},
                "slots": [
                    {"id": 3, "team": 1, "age": 3, "stock": [200, 200, 200, 200]},
                    {"id": 7, "team": 1, "age": 3, "stock": [200, 200, 200, 200]},
                    {"id": 14, "age": 3, "stock": [200, 200, 200, 200]},
                ],
                "units": [
                    {"label": "tc3", "owner": 3, "kind": "town_center", "pos": [4, 4]},
                    {"label": "h3", "owner": 3, "kind": "house", "pos": [10, 4], "hp": damage_hp},
                    {"label": "v3", "owner": 3, "kind": "villager", "pos": [8.5, 4.5]},
                    {"label": "tc7", "owner": 7, "kind": "town_center", "pos": [4, 18]},
                    {"label": "ram7", "owner": 7, "kind": "ram", "pos": [8.5, 18.5], "hp": 120},
                    {"label": "v7", "owner": 7, "kind": "villager", "pos": [7.5, 18.5]},
                    {"label": "tc14", "owner": 14, "kind": "town_center", "pos": [42, 12]},
                    {"label": "s14", "owner": 14, "kind": "scout", "pos": [38.5, 12.5]},
                ],
            }

        s_repair = Session.scenario(build_scenario(250), rules=STANDARD_RULES.export(), manual=[3, 7, 14], interval=4)
        s_idle = Session.scenario(build_scenario(250), rules=STANDARD_RULES.export(), manual=[3, 7, 14], interval=4)

        v3 = next(u.id for u in s_repair.observe(3).own if u.kind == "villager")
        h3 = next(u.id for u in s_repair.observe(3).own if u.kind == "house")
        v7 = next(u.id for u in s_repair.observe(7).own if u.kind == "villager")
        ram7 = next(u.id for u in s_repair.observe(7).own if u.kind == "ram")

        s_repair.step({3: [Order(v3, "repair", h3)], 7: [Order(v7, "repair", ram7)], 14: []})
        s_idle.step({3: [], 7: [], 14: []})
        for _ in range(12):
            s_repair.step({3: [], 7: [], 14: []})
            s_idle.step({3: [], 7: [], 14: []})

        # Hidden repairs must produce byte-identical opponent observations and receipts.
        self.assertEqual(asdict(s_repair.observe(14)), asdict(s_idle.observe(14)))
        self.assertEqual(s_repair.observe(14).visible, ())
        self.assertEqual(s_repair.observe(14).memory, ())
        self.assertEqual(s_repair.observe(14).building_workers, ())

        # Persisted Session + per-seat perspective export must never leak repair spend or hidden targets.
        with tempfile.TemporaryDirectory() as tmp:
            rec = Path(tmp) / "repair.session.json"
            expected = s_repair.save(rec)
            reloaded = Session.load(rec, expected=expected)
            rep = _summarize_clean(self, s_repair._world)
            self.assertTrue(rep["reconciliation"]["ok"], rep["reconciliation"]["errors"])
            self.assertEqual(rep, _summarize_clean(self, reloaded._world))
            self.assertGreater(rep["players"]["3"]["economy"]["spent_by_category"]["repair"]["wood"], 0)
            self.assertGreater(rep["players"]["7"]["economy"]["spent_by_category"]["repair"]["wood"], 0)
            self.assertGreater(rep["players"]["7"]["economy"]["spent_by_category"]["repair"]["gold"], 0)
            self.assertEqual(
                rep["teams"]["team:1"]["economy"]["spent"]["total"],
                rep["players"]["3"]["economy"]["spent"]["total"]
                + rep["players"]["7"]["economy"]["spent"]["total"],
            )

            opp_doc = export_seat(rec, 14, expected=expected)
            opp_blob = json.dumps(opp_doc)
            self.assertNotIn("repair_paid", opp_blob)
            self.assertNotIn("repair_halted", opp_blob)
            self.assertEqual(opp_doc["summary"]["discovered_enemies"], 0)
            self.assertEqual(opp_doc["frames"][-1]["view"]["stock"], [200, 200, 200, 200])

        # Even when an enemy scout observes the damaged building directly, repair spend/cost stays private.
        w_vis = World(
            Grid.plain(32, 16),
            [Slot(1, age=3, stock=(0, 100, 0, 0)), Slot(2, age=3, stock=(0, 100, 0, 0))],
            rules=STANDARD_RULES,
            systems={"construction": {}},
            trace=True,
        )
        h_vis = w_vis.spawn(1, "house", (10, 8), hp=250)
        v_vis = w_vis.spawn(1, "villager", (8.5, 8.0))
        w_vis.spawn(2, "scout", (13.5, 8.0))
        w_vis.issue({1: [Order(v_vis, "repair", h_vis)]})
        w_vis.advance(until=5)
        opp_view = w_vis.observe(2)
        self.assertEqual(opp_view.building_workers, ())
        self.assertEqual(opp_view.stock, (0, 100, 0, 0))
        self.assertTrue(any(c.kind == "house" and c.hp > 250 for c in opp_view.visible))
        self.assertGreater(w_vis.counts["repair_paid"], 0)
        self.assertTrue(_summarize_clean(self, w_vis)["reconciliation"]["ok"])

    def test_anomalous_and_tampered_repair_paid_events_are_rejected(self):
        w = World(
            Grid.plain(24, 16),
            [Slot(1, age=3, stock=(0, 100, 0, 0)), Slot(2, age=3, stock=(0, 100, 0, 0))],
            rules=STANDARD_RULES,
            systems={"construction": {}},
            trace=True,
        )
        house = w.spawn(1, "house", (10, 8), hp=250)
        vil = w.spawn(1, "villager", (8.5, 8.0))
        enemy_house = w.spawn(2, "house", (18, 8), hp=250)
        enemy_vil = w.spawn(2, "villager", (16.5, 8.0))
        w.issue({1: [Order(vil, "repair", house)]})
        w.advance(until=6)
        audit(w)
        self.assertTrue(_summarize_clean(self, w)["reconciliation"]["ok"])

        def first_repair_ev(world: World) -> dict:
            return next(e for e in world.events if e["event"] == "repair_paid")

        # 1. Structural / semantic payload anomalies must trigger invalid_repair_event.
        anomalies = [
            ("zero_cost", lambda b: first_repair_ev(b).__setitem__("cost", (0, 0, 0, 0))),
            ("negative_cost", lambda b: first_repair_ev(b).__setitem__("cost", (0, -1, 0, 0))),
            ("bool_cost", lambda b: first_repair_ev(b).__setitem__("cost", (False, True, 0, 0))),
            ("float_cost", lambda b: first_repair_ev(b).__setitem__("cost", (0, 1.0, 0, 0))),
            ("short_cost", lambda b: first_repair_ev(b).__setitem__("cost", (0, 1, 0))),
            ("none_cost", lambda b: first_repair_ev(b).__setitem__("cost", None)),
            ("str_cost", lambda b: first_repair_ev(b).__setitem__("cost", "0100")),
            ("unknown_owner", lambda b: first_repair_ev(b).__setitem__("owner", 99)),
            ("bool_owner", lambda b: first_repair_ev(b).__setitem__("owner", True)),
            ("owner_worker_mismatch", lambda b: first_repair_ev(b).__setitem__("owner", 2)),
            ("actor_worker_mismatch", lambda b: first_repair_ev(b).__setitem__("actor", house)),
            ("unknown_worker", lambda b: (first_repair_ev(b).__setitem__("worker", 999), first_repair_ev(b).__setitem__("actor", 999))),
            ("unknown_target", lambda b: first_repair_ev(b).__setitem__("target", 999)),
            ("self_target", lambda b: first_repair_ev(b).__setitem__("target", vil)),
            ("enemy_target", lambda b: first_repair_ev(b).__setitem__("target", enemy_house)),
            ("foreign_worker", lambda b: (first_repair_ev(b).__setitem__("worker", enemy_vil), first_repair_ev(b).__setitem__("actor", enemy_vil))),
        ]
        for name, tamper in anomalies:
            with self.subTest(anomaly=name):
                broken = deepcopy(w)
                tamper(broken)
                rep = _summarize_clean(self, broken)
                self.assertFalse(rep["reconciliation"]["ok"])
                self.assertEqual(rep["reconciliation"]["checks"]["economy"], "error")
                codes = {e["code"] for e in rep["reconciliation"]["errors"]}
                self.assertIn("invalid_repair_event", codes, f"{name}: got {codes}")

        # 2. Injecting an extra zero-cost repair_paid even when spent matches must still fail!
        w_extra_zero = deepcopy(w)
        w_extra_zero.events.append({
            "tick": w_extra_zero.tick,
            "event": "repair_paid",
            "actor": vil,
            "owner": 1,
            "worker": vil,
            "target": house,
            "cost": (0, 0, 0, 0),
        })
        w_extra_zero.counts["repair_paid"] += 1
        rep_zero = _summarize_clean(self, w_extra_zero)
        self.assertFalse(rep_zero["reconciliation"]["ok"])
        self.assertEqual(rep_zero["reconciliation"]["checks"]["economy"], "error")
        self.assertFalse(rep_zero["players"]["1"]["economy"]["balanced"])
        self.assertIn("invalid_repair_event", {e["code"] for e in rep_zero["reconciliation"]["errors"]})

        # 3. Repair event after target or worker death must be rejected as invalid_repair_event.
        for label, victim in (("dead_target", house), ("dead_worker", vil)):
            with self.subTest(after_death=label):
                w_dead = deepcopy(w)
                w_dead.kill(w_dead.units[victim], 0)
                w_dead.events.append({
                    "tick": w_dead.tick,
                    "event": "repair_paid",
                    "actor": vil,
                    "owner": 1,
                    "worker": vil,
                    "target": house,
                    "cost": (0, 1, 0, 0),
                })
                w_dead.counts["repair_paid"] += 1
                rep_dead = _summarize_clean(self, w_dead)
                self.assertFalse(rep_dead["reconciliation"]["ok"])
                self.assertIn("invalid_repair_event", {e["code"] for e in rep_dead["reconciliation"]["errors"]})

        # 4. Partial mode reports missing repair_paid without faking zeros.
        w_trunc = deepcopy(w)
        idx = next(i for i, e in enumerate(w_trunc.events) if e["event"] == "repair_paid")
        w_trunc.events.pop(idx)
        with self.assertRaisesRegex(ValueError, "truncated"):
            summarize(w_trunc)
        rep_partial = summarize(w_trunc, partial=True)
        self.assertFalse(rep_partial["reconciliation"]["ok"])
        self.assertEqual(rep_partial["trace"]["status"], "truncated")
        self.assertEqual(rep_partial["trace"]["missing_events"], {"repair_paid": 1})
        self.assertIsNone(rep_partial["players"]["1"]["economy"]["spent_by_category"])


if __name__ == "__main__":
    unittest.main()
