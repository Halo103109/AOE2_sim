"""Cross-module accounting and reconciliation tests for World(systems=...)."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.accounting import SCHEMA, summarize
from sim.economy import audit
from sim.session import Session

STANDARD_RULES = Rules.load(Path(__file__).resolve().parents[1] / "standard.json")


def _small_farm_rules(amount: int = 2) -> Rules:
    data = STANDARD_RULES.export()
    data["supplies"]["farm"] = ["food", amount]
    return Rules.from_dict(data)


def _summarize_immutable(tc: unittest.TestCase, world: World) -> dict:
    dirty_before = world._dirty
    events_before = len(world.events)
    counts_before = dict(world.counts)
    sys_before = deepcopy(world.systems.state()) if world.systems is not None else None
    report = summarize(world)
    tc.assertEqual(world._dirty, dirty_before)
    tc.assertEqual(len(world.events), events_before)
    tc.assertEqual(dict(world.counts), counts_before)
    if sys_before is not None:
        tc.assertEqual(world.systems.state(), sys_before)
    checksum_before = world.checksum()
    again = summarize(world)
    tc.assertEqual(world.checksum(), checksum_before)
    tc.assertEqual(report, again)
    decoded = json.loads(json.dumps(report, allow_nan=False))
    tc.assertEqual(decoded["schema"], SCHEMA)
    return decoded


class SystemAccountsTest(unittest.TestCase):
    def test_multi_worker_renew_cancel_destroy_and_foundation_cancel(self):
        rules = _small_farm_rules(2)
        systems = {"construction": {}, "harvest": {"farm_sources": {"farm": "farm"}}}

        # 1. Multi-worker farm renewal cancelled mid-way + house foundation cancelled mid-way.
        w = World(Grid.plain(24, 16), [Slot(1, stock=(100, 300, 0, 0)), Slot(2)],
                  rules=rules, systems=systems, trace=True)
        w.spawn(1, "mill", (6, 6))
        farm = w.spawn(1, "farm", (9, 6))
        v1 = w.spawn(1, "villager", (9.5, 7.5))
        v2 = w.spawn(1, "villager", (8.5, 7.5))
        v3 = w.spawn(1, "villager", (11.5, 6.5))
        node = w.units[farm].resource_id
        w.issue({1: [Order(v1, "gather", w.resource_handle(1, node))]})
        while w.nodes[node].amount:
            w.step()
        w.advance(until=w.time + 5)

        w.issue({1: [Order(v1, "renew", farm), Order(v3, "build", point=(14.0, 6.0), item="house")]})
        house = next(u.id for u in w.units.values() if u.kind == "house")
        w.issue({1: [Order(v2, "finish", farm)]})
        w.advance(until=w.time + 3)
        w.issue({1: [Order(farm, "cancel_build"), Order(house, "cancel_build")]})
        w.step()
        audit(w)

        rep = _summarize_immutable(self, w)
        self.assertTrue(rep["reconciliation"]["ok"], rep["reconciliation"]["errors"])
        p1 = rep["players"]["1"]
        econ = p1["economy"]
        self.assertEqual(econ["spent_by_category"]["renew"]["wood"], 60)
        self.assertEqual(econ["spent_by_category"]["build"]["wood"], 25)
        self.assertGreater(econ["refund"]["wood"], 0)
        self.assertEqual(econ["refund"], econ["event_totals"]["refund"])
        self.assertEqual(econ["stock"]["wood"], 300 - 85 + econ["refund"]["wood"])
        self.assertEqual(econ["cancellations"]["count"], 2)
        self.assertEqual(econ["cancellations"]["by_item"], {"farm": 1, "house": 1})
        self.assertEqual(p1["entities"]["by_kind"]["farm"]["alive"], 1)
        self.assertEqual(p1["entities"]["by_kind"]["farm"]["removed"], 0)
        self.assertEqual(p1["entities"]["by_kind"]["house"]["foundations"], 1)
        self.assertEqual(p1["entities"]["by_kind"]["house"]["removed"], 1)
        self.assertEqual(p1["entities"]["by_kind"]["house"]["deaths"], 0)
        self.assertEqual(p1["entities"]["by_kind"]["house"]["alive"], 0)

        # 2. Multi-worker damaged farm renewal destroyed mid-way by enemy knight.
        w2 = World(Grid.plain(24, 16), [Slot(1, stock=(100, 300, 0, 0)), Slot(2)],
                   rules=rules, systems=systems, trace=True)
        w2.spawn(1, "mill", (6, 6))
        farm2 = w2.spawn(1, "farm", (9, 6), hp=15)
        b1 = w2.spawn(1, "villager", (9.5, 7.5))
        b2 = w2.spawn(1, "villager", (8.5, 7.5))
        node2 = w2.units[farm2].resource_id
        w2.issue({1: [Order(b1, "gather", w2.resource_handle(1, node2))]})
        while w2.nodes[node2].amount:
            w2.step()
        w2.advance(until=w2.time + 5)
        k2 = w2.spawn(2, "knight", (11.5, 6.0))
        w2.issue({1: [Order(b1, "renew", farm2)]})
        w2.issue({1: [Order(b2, "finish", farm2)], 2: [Order(k2, "attack", w2.contact_id(2, farm2))]})
        w2.advance(until=w2.time + 5)
        self.assertNotIn(farm2, w2.units)
        audit(w2)

        rep2 = _summarize_immutable(self, w2)
        self.assertTrue(rep2["reconciliation"]["ok"], rep2["reconciliation"]["errors"])
        f2 = rep2["players"]["1"]["entities"]["by_kind"]["farm"]
        self.assertEqual((f2["initial"], f2["deaths"], f2["renewed"], f2["alive"]), (1, 1, 0, 0))
        self.assertEqual(rep2["players"]["1"]["economy"]["spent_by_category"]["renew"]["wood"], 60)

    def test_exchange_market_tribute_trade_route_and_tamper_via_session(self):
        scenario = {
            "schema": "sim.scenario.v1",
            "map": {"width": 64, "height": 24},
            "hz": 4,
            "victory": "conquest",
            "limit_s": 240,
            "systems": {"exchange": {}, "relations": {"locked_teams": False}, "endgame": {"detail": True}},
            "slots": [
                {"id": 2, "team": 1, "age": 3, "stock": [500, 500, 500, 500]},
                {"id": 5, "team": 1, "age": 3, "stock": [500, 500, 500, 500]},
                {"id": 9, "age": 3, "stock": [500, 500, 500, 500]},
            ],
            "units": [
                {"label": "m2", "owner": 2, "kind": "market", "pos": [6, 6]},
                {"label": "m5", "owner": 5, "kind": "market", "pos": [46, 6]},
                {"label": "cart", "owner": 2, "kind": "trade_cart", "pos": [9, 6]},
                {"label": "eye", "owner": 2, "kind": "scout", "pos": [42, 6]},
                {"label": "m9", "owner": 9, "kind": "market", "pos": [30, 18]},
            ],
        }
        sess = Session.scenario(scenario, rules=STANDARD_RULES.export(), manual=[2, 5, 9], interval=1)
        m2 = next(u.id for u in sess.observe(2).own if u.kind == "market")
        cart = next(u.id for u in sess.observe(2).own if u.kind == "trade_cart")
        ally_m5 = next(c.id for c in sess.observe(2).visible if c.owner == 5 and c.kind == "market")

        sess.step({2: [Order(m2, "buy", item="food"), Order(cart, "trade", ally_m5)], 5: [], 9: []})
        sess.step({2: [Order(m2, "sell", item="wood")], 5: [], 9: []})
        sess.step({2: [Order(m2, "tribute", 5, item="stone")], 5: [], 9: []})
        for _ in range(95):
            sess.step({2: [], 5: [], 9: []})
        # Role change: interrupt active trade route with a move command.
        sess.step({2: [Order(cart, "move", point=(12.0, 12.0))], 5: [], 9: []})

        rep = _summarize_immutable(self, sess._world)
        self.assertTrue(rep["reconciliation"]["ok"], rep["reconciliation"]["errors"])
        reloaded = Session.loads(sess.dumps(), expected=sess.checksum)
        self.assertEqual(rep, _summarize_immutable(self, reloaded._world))

        e2, e5 = rep["players"]["2"]["economy"], rep["players"]["5"]["economy"]
        self.assertEqual(e2["trade_in"], e2["event_totals"]["trade_in"])
        self.assertEqual(e2["trade_out"], e2["event_totals"]["trade_out"])
        self.assertEqual(e5["trade_in"], e5["event_totals"]["trade_in"])
        self.assertEqual(e2["trade_in"]["food"], 100)
        self.assertEqual(e2["trade_out"]["wood"], 100)
        self.assertEqual(e2["trade_out"]["stone"], 100)
        self.assertEqual(e5["trade_in"]["stone"], 70)
        self.assertGreater(e2["trade_in"]["gold"], 67)  # sell earnings + route gold
        self.assertEqual(e2["stock"]["food"], 600)
        self.assertEqual(e2["stock"]["wood"], 400)
        self.assertEqual(e2["stock"]["stone"], 400)
        self.assertEqual(e5["stock"]["stone"], 570)

        # Tampering trade_in + stock together without a trace event must fail reconciliation.
        tampered = deepcopy(sess._world)
        tampered.players[5].stock[2] += 25
        tampered.players[5].log_cost("trade_in", (0, 0, 25, 0))
        bad = summarize(tampered)
        self.assertFalse(bad["reconciliation"]["ok"])
        self.assertIn("event_trade_in_mismatch", {e["code"] for e in bad["reconciliation"]["errors"]})

    def test_cancel_job_active_queue_upgrade_and_role_diplomacy_changes(self):
        w = World(
            Grid.plain(32, 20),
            [Slot(2, age=3, stock=(1000, 1000, 1000, 0)), Slot(5, age=3, stock=(200, 200, 200, 0))],
            rules=STANDARD_RULES,
            victory="sandbox",
            limit_s=150,
            systems={"construction": {}, "relations": {"locked_teams": False, "truce_s": 40}},
            trace=True,
        )
        tc = w.spawn(2, "town_center", (6, 6))
        r1 = w.spawn(2, "range", (12.5, 6.5))
        r2 = w.spawn(2, "range", (12.5, 11.5))
        w.spawn(2, "house", (4, 12))
        w.spawn(2, "house", (8, 12))
        v = w.spawn(2, "villager", (8.5, 8.5))
        berry = w.resource("food", (9.5, 8.5), 30)
        k2 = w.spawn(2, "knight", (20, 10))
        k5 = w.spawn(5, "knight", (22, 10), hp=15)
        v5 = w.spawn(5, "villager", (28, 10))

        # 1. Heterogeneous active queue -> cancel_job(1) cancels loom, leaving 2 villagers queued.
        w.issue({2: [Order(tc, "rally", point=(10.5, 15.5)),
                     Order(v, "gather", w.resource_handle(2, berry)),
                     Order(k2, "attack", w.contact_id(2, k5))]})
        w.step()
        w.issue({2: [Order(tc, "train", item="villager"),
                     Order(r1, "research", item="crossbows"),
                     Order(r2, "train", item="archer")]})
        w.step()
        w.issue({2: [Order(tc, "research", item="loom"), Order(r2, "train", item="archer")]})
        w.step()
        w.issue({2: [Order(tc, "train", item="villager"), Order(r2, "train", item="archer")]})
        w.step()
        w.issue({2: [Order(tc, "cancel_job", 1)]})  # cancel loom (50 gold) behind villager (50 food)
        w.advance(until=w.time + 5)
        self.assertNotIn(k5, w.units)

        # 2. Role switch: gatherer carrying cargo switches to move; then form alliance with seat 5.
        self.assertGreater(w.units[v].cargo, 0)
        w.issue({2: [Order(v, "move", point=(6.5, 14.5)), Order(k2, "offer_alliance", 5)]})
        w.step()
        w.issue({5: [Order(v5, "accept_alliance", 2)]})
        w.advance(until=40)
        # crossbows finished -> queued archers upgraded to crossbowman; cancel index 1!
        self.assertGreaterEqual(len(w.units[r2].queue), 2)
        w.issue({2: [Order(r2, "cancel_job", 1)]})
        w.step()
        audit(w)

        rep = _summarize_immutable(self, w)
        self.assertTrue(rep["reconciliation"]["ok"], rep["reconciliation"]["errors"])
        p2 = rep["players"]["2"]
        self.assertEqual(p2["economy"]["refund"]["gold"], 95)  # 50 (loom) + 45 (crossbowman)
        self.assertEqual(p2["economy"]["refund"]["wood"], 25)
        self.assertEqual(p2["economy"]["cancellations"]["by_item"], {"crossbowman": 1, "loom": 1})
        self.assertGreater(p2["economy"]["queued_active"]["total"], 0)
        self.assertGreater(p2["economy"]["carrying"]["food"], 0)
        # Pre-alliance damage and kill must stay enemy, not friendly fire/kill!
        self.assertEqual(p2["combat"]["damage_dealt"]["enemy"]["actual"], 15)
        self.assertEqual(p2["combat"]["damage_dealt"]["friendly_fire"]["actual"], 0)
        self.assertEqual(p2["combat"]["kills"]["enemy"], 1)
        self.assertEqual(p2["combat"]["kills"]["friendly"], 0)

    def test_objectives_passive_income_and_tamper_via_session(self):
        scenario = {
            "schema": "sim.scenario.v1",
            "map": {"width": 32, "height": 20},
            "hz": 4,
            "victory": "conquest",
            "limit_s": 120,
            "systems": {
                "objectives": {
                    "sites": [{"id": 1, "pos": [16.0, 10.0], "radius": 2.0,
                               "capture_s": 1.0, "income": [0, 0, 2.0, 0]}],
                    "site_rules": {"required": 1, "hold_s": 60.0},
                    "relics": [{"id": 7, "pos": [9.5, 6.5]}],
                    "relic_rules": {"carriers": ["villager"], "depositories": ["town_center"],
                                    "required": 1, "hold_s": 60.0, "income": [0, 0, 3.0, 0]},
                },
            },
            "slots": [
                {"id": 3, "team": 1, "stock": [100, 100, 50, 0]},
                {"id": 7, "team": 1, "stock": [100, 100, 50, 0]},
                {"id": 11, "stock": [100, 100, 50, 0]},
            ],
            "units": [
                {"label": "tc3", "owner": 3, "kind": "town_center", "pos": [4, 4]},
                {"label": "tc7", "owner": 7, "kind": "town_center", "pos": [4, 16]},
                {"label": "tc11", "owner": 11, "kind": "town_center", "pos": [28, 10]},
                {"label": "s3", "owner": 3, "kind": "scout", "pos": [16.0, 10.0]},
                {"label": "v3", "owner": 3, "kind": "villager", "pos": [8.5, 6.5]},
            ],
        }
        sess = Session.scenario(scenario, rules=STANDARD_RULES.export(), manual=[3, 7, 11], interval=1)
        tc3 = next(u.id for u in sess.observe(3).own if u.kind == "town_center")
        v3 = next(u.id for u in sess.observe(3).own if u.kind == "villager")
        sess.step({3: [Order(v3, "take_relic", 7)], 7: [], 11: []})
        while not sess.observe(3).objectives.own_carried:
            sess.step({3: [], 7: [], 11: []})
        sess.step({3: [Order(v3, "store_relic", tc3)], 7: [], 11: []})
        for _ in range(18):
            sess.step({3: [], 7: [], 11: []})

        rep = _summarize_immutable(self, sess._world)
        self.assertTrue(rep["reconciliation"]["ok"], rep["reconciliation"]["errors"])
        reloaded = Session.loads(sess.dumps(), expected=sess.checksum)
        self.assertEqual(rep, _summarize_immutable(self, reloaded._world))

        e3, e7 = rep["players"]["3"]["economy"], rep["players"]["7"]["economy"]
        self.assertGreater(e3["objective_in"]["gold"], e7["objective_in"]["gold"])
        self.assertGreater(e7["objective_in"]["gold"], 0)
        self.assertEqual(e3["objective_in"], e3["event_totals"]["objective_in"])
        self.assertEqual(e7["objective_in"], e7["event_totals"]["objective_in"])
        self.assertEqual(e3["stock"]["gold"], 50 + e3["objective_in"]["gold"])
        self.assertEqual(e7["stock"]["gold"], 50 + e7["objective_in"]["gold"])

        # Tampering objective_in + stock without objective_income event must fail.
        tampered = deepcopy(sess._world)
        tampered.players[7].stock[2] += 10
        tampered.players[7].log_cost("objective_in", (0, 0, 10, 0))
        bad = summarize(tampered)
        self.assertFalse(bad["reconciliation"]["ok"])
        self.assertIn("event_objective_in_mismatch", {e["code"] for e in bad["reconciliation"]["errors"]})

    def test_non_contiguous_resign_remove_and_kill_with_transport_casualties(self):
        for mode in ("remove", "kill"):
            with self.subTest(mode=mode):
                w = World(
                    Grid.plain(32, 20, water_y=10),
                    [
                        Slot(3, team=1, age=3, stock=(500, 500, 500, 0)),
                        Slot(7, team=1, age=3, stock=(500, 500, 500, 0)),
                        Slot(19, team=None, age=3, stock=(500, 500, 500, 0)),
                    ],
                    rules=STANDARD_RULES,
                    victory="conquest",
                    limit_s=120,
                    systems={"endgame": {"resign": {"mode": mode}, "detail": True}},
                    trace=True,
                )
                w.spawn(3, "town_center", (4, 4))
                tc7 = w.spawn(7, "town_center", (14, 4), garrison=2)
                w.spawn(7, "house", (10, 4))
                w.spawn(19, "town_center", (26, 4))
                ship_safe = w.spawn(7, "transport", (14.5, 10.5))
                v_cargo = w.spawn(7, "villager", (14.5, 9.5))
                berry = w.resource("food", (14.5, 8.5), 20)
                ship_sunk = w.spawn(7, "transport", (22.5, 10.5), hp=15)
                k1 = w.spawn(7, "knight", (22.5, 9.5))
                k2 = w.spawn(7, "knight", (23.5, 9.5))
                g19 = w.spawn(19, "galley", (22.5, 14.5))

                rc = w.issue({7: [Order(v_cargo, "gather", w.resource_handle(7, berry)),
                                  Order(k1, "board", ship_sunk),
                                  Order(k2, "board", ship_sunk),
                                  Order(tc7, "train", item="villager")]})
                self.assertTrue(all(reason == "" for _, _, reason in rc), rc)
                w.advance(until=5)
                self.assertGreater(w.units[v_cargo].cargo, 0)
                w.issue({7: [Order(v_cargo, "board", ship_safe)],
                         19: [Order(g19, "assault", point=(22.5, 11.5))]})
                w.advance(until=14)
                self.assertNotIn(ship_sunk, w.units)
                self.assertEqual(w.units[v_cargo].inside, ship_safe)

                w.issue({7: [Order(tc7, "resign")]})
                w.step()
                audit(w)

                rep = _summarize_immutable(self, w)
                self.assertTrue(rep["reconciliation"]["ok"], rep["reconciliation"]["errors"])
                self.assertEqual(set(rep["players"]), {"3", "7", "19"})
                self.assertEqual(set(rep["teams"]), {"team:1", "solo:19"})
                p7 = rep["players"]["7"]
                self.assertTrue(p7["defeated"])
                self.assertEqual(p7["entities"]["summary"]["alive"], 0)
                self.assertEqual(p7["economy"]["interrupted"]["food"], 50)
                self.assertEqual(p7["economy"]["cargo_lost"]["food"], p7["economy"]["collected"]["food"])
                self.assertEqual(p7["carriers"]["carrier_lost_deaths"], 2)
                self.assertEqual(p7["carriers"]["carrier_lost_by_kind"], {"knight": 2})
                if mode == "remove":
                    self.assertEqual(p7["entities"]["summary"]["removed"], 4)  # tc7, house, ship_safe, v_cargo
                    self.assertEqual(p7["entities"]["summary"]["deaths"], 3)   # ship_sunk, k1, k2
                else:
                    self.assertEqual(p7["entities"]["summary"]["removed"], 0)
                    self.assertEqual(p7["entities"]["summary"]["deaths"], 7)
                    self.assertEqual(p7["combat"]["deaths"]["by_reason"],
                                     {"carrier_lost": 2, "combat": 1, "resigned": 4})

    def test_paid_repair_engine_trace_gap_repro_and_free_repair_reconciles(self):
        # Paid repair emits a repair_paid event on each actual non-zero debit so
        # mid-repair, completed, and halted repairs reconcile cleanly without
        # duplicating cost on repaired or relying on the transient _repair ledger.
        w = World(Grid.plain(24, 16), [Slot(1, stock=(0, 100, 0, 0)), Slot(2)],
                  rules=STANDARD_RULES, systems={"construction": {}}, trace=True)
        house = w.spawn(1, "house", (10, 8), hp=200)
        vil = w.spawn(1, "villager", (8.5, 8.5))
        w.issue({1: [Order(vil, "repair", house)]})
        w.advance(until=10)
        audit(w)
        paid_mid = w.players[1].totals["spent"][1]
        self.assertGreater(paid_mid, 0)
        self.assertLess(w.units[house].hp, 550)

        paid_mid_ev = [e for e in w.events if e["event"] == "repair_paid"]
        self.assertEqual(len(paid_mid_ev), paid_mid)
        self.assertTrue(all(
            e["owner"] == 1 and e["actor"] == vil and e["worker"] == vil
            and e["target"] == house and e["cost"] == (0, 1, 0, 0)
            for e in paid_mid_ev
        ))
        rep_mid = _summarize_immutable(self, w)
        self.assertTrue(rep_mid["reconciliation"]["ok"], rep_mid["reconciliation"]["errors"])
        self.assertEqual(rep_mid["reconciliation"]["checks"]["economy"], "ok")
        self.assertEqual(rep_mid["players"]["1"]["economy"]["stock_diff"]["total"], 0)
        self.assertEqual(rep_mid["players"]["1"]["economy"]["spent"]["wood"], paid_mid)
        self.assertEqual(rep_mid["players"]["1"]["economy"]["event_totals"]["spent"]["wood"], paid_mid)
        self.assertEqual(rep_mid["players"]["1"]["economy"]["spent_by_category"]["repair"]["wood"], paid_mid)

        # Completing repair deletes the internal repair ledger while keeping repaired cost-free.
        w.advance(until=40)
        audit(w)
        self.assertEqual(w.units[house].hp, 550.0)
        self.assertEqual(w.construction.state()["repair"], {})
        repaired_ev = [e for e in w.events if e["event"] == "repaired"]
        self.assertEqual(len(repaired_ev), 1)
        self.assertNotIn("cost", repaired_ev[0])
        paid_done = w.players[1].totals["spent"][1]
        self.assertEqual(paid_done, 8)
        paid_done_ev = [e for e in w.events if e["event"] == "repair_paid"]
        self.assertEqual([e["cost"] for e in paid_done_ev], [(0, 1, 0, 0)] * paid_done)
        self.assertEqual(sum(e["cost"][1] for e in paid_done_ev), paid_done)
        rep_done = _summarize_immutable(self, w)
        self.assertTrue(rep_done["reconciliation"]["ok"], rep_done["reconciliation"]["errors"])
        self.assertEqual(rep_done["reconciliation"]["checks"]["economy"], "ok")
        self.assertEqual(rep_done["players"]["1"]["economy"]["spent"]["wood"], paid_done)
        self.assertEqual(rep_done["players"]["1"]["economy"]["event_totals"]["spent"]["wood"], paid_done)
        self.assertEqual(rep_done["players"]["1"]["economy"]["spent_by_category"]["repair"]["wood"], paid_done)

        # Insufficient resources: pay exact affordable debits, then halt without extra debit event.
        w_halt = World(Grid.plain(24, 16), [Slot(1, stock=(0, 2, 0, 0)), Slot(2)],
                       rules=STANDARD_RULES, systems={"construction": {}}, trace=True)
        h_halt = w_halt.spawn(1, "house", (10, 8), hp=200)
        v_halt = w_halt.spawn(1, "villager", (8.5, 8.5))
        w_halt.issue({1: [Order(v_halt, "repair", h_halt)]})
        w_halt.advance(until=15)
        audit(w_halt)
        self.assertEqual(w_halt.players[1].stock, [0, 0, 0, 0])
        self.assertEqual(w_halt.units[v_halt].order.verb, "idle")
        self.assertEqual(w_halt.counts["repair_halted"], 1)
        self.assertEqual(w_halt.counts["repair_paid"], 2)
        self.assertEqual(
            [e["cost"] for e in w_halt.events if e["event"] == "repair_paid"],
            [(0, 1, 0, 0), (0, 1, 0, 0)],
        )
        rep_halt = _summarize_immutable(self, w_halt)
        self.assertTrue(rep_halt["reconciliation"]["ok"], rep_halt["reconciliation"]["errors"])
        self.assertEqual(rep_halt["players"]["1"]["economy"]["spent"]["wood"], 2)
        self.assertEqual(rep_halt["players"]["1"]["economy"]["event_totals"]["spent"]["wood"], 2)
        self.assertEqual(rep_halt["players"]["1"]["economy"]["spent_by_category"]["repair"]["wood"], 2)

        # Dropping or tampering repair_paid must still raise the original reconciliation failures.
        w_trunc = deepcopy(w)
        drop_idx = next(i for i, e in enumerate(w_trunc.events) if e["event"] == "repair_paid")
        w_trunc.events.pop(drop_idx)
        with self.assertRaisesRegex(ValueError, "truncated"):
            summarize(w_trunc)

        w_dropped = deepcopy(w_trunc)
        w_dropped.counts["repair_paid"] -= 1
        rep_dropped = summarize(w_dropped)
        self.assertFalse(rep_dropped["reconciliation"]["ok"])
        self.assertEqual(rep_dropped["reconciliation"]["checks"]["economy"], "error")
        self.assertIn("event_spent_mismatch", {e["code"] for e in rep_dropped["reconciliation"]["errors"]})
        self.assertEqual(rep_dropped["players"]["1"]["economy"]["stock_diff"]["total"], 0)
        self.assertEqual(rep_dropped["players"]["1"]["economy"]["spent"]["wood"], paid_done)
        self.assertEqual(rep_dropped["players"]["1"]["economy"]["event_totals"]["spent"]["wood"], paid_done - 1)

        w_tampered = deepcopy(w)
        tamper_ev = next(e for e in w_tampered.events if e["event"] == "repair_paid")
        tamper_ev["cost"] = (0, 2, 0, 0)
        rep_tampered = summarize(w_tampered)
        self.assertFalse(rep_tampered["reconciliation"]["ok"])
        self.assertEqual(rep_tampered["reconciliation"]["checks"]["economy"], "error")
        self.assertIn("event_spent_mismatch", {e["code"] for e in rep_tampered["reconciliation"]["errors"]})

        w_invalid = deepcopy(w)
        invalid_ev = next(e for e in w_invalid.events if e["event"] == "repair_paid")
        invalid_ev["cost"] = (0, -1, 0, 0)
        rep_invalid = summarize(w_invalid)
        self.assertFalse(rep_invalid["reconciliation"]["ok"])
        self.assertEqual(rep_invalid["reconciliation"]["checks"]["economy"], "error")
        invalid_codes = {e["code"] for e in rep_invalid["reconciliation"]["errors"]}
        self.assertIn("invalid_repair_event", invalid_codes)
        self.assertIn("event_spent_mismatch", invalid_codes)

        # Contrast: free repair (repair_cost_ratio=0) + damaged building HP value reconcile cleanly.
        w_free = World(Grid.plain(24, 16), [Slot(1, stock=(0, 100, 0, 0)), Slot(2)],
                       rules=STANDARD_RULES,
                       systems={"construction": {"repair_cost_ratio": 0}}, trace=True)
        h_free = w_free.spawn(1, "house", (10, 8), hp=200)
        v_free = w_free.spawn(1, "villager", (8.5, 8.5))
        w_free.issue({1: [Order(v_free, "repair", h_free)]})
        w_free.advance(until=10)
        audit(w_free)
        self.assertEqual(w_free.counts["repair_paid"], 0)
        rep_free = _summarize_immutable(self, w_free)
        self.assertTrue(rep_free["reconciliation"]["ok"], rep_free["reconciliation"]["errors"])
        self.assertEqual(rep_free["players"]["1"]["economy"]["spent"]["total"], 0)
        self.assertEqual(rep_free["players"]["1"]["economy"]["spent_by_category"]["repair"]["total"], 0)
        self.assertGreater(rep_free["players"]["1"]["hp"]["by_kind"]["house"]["hp"], 200)
        self.assertLess(rep_free["players"]["1"]["hp"]["by_kind"]["house"]["hp"], 550)


if __name__ == "__main__":
    unittest.main()
