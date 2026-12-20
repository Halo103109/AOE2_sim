"""Tests for post-match referee accounting and reconciliation."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.accounting import SCHEMA, summarize
from sim.arena import Arena, Army, setup as arena_setup
from sim.batch import _Trajectory
from sim.match import Match, setup as match_setup
from sim.run import run
from sim.session import Session

STANDARD_RULES = Path(__file__).resolve().parents[1] / "standard.json"


def _assert_json_clean(testcase: unittest.TestCase, report: dict) -> dict:
    raw = json.dumps(report, allow_nan=False)
    decoded = json.loads(raw)
    testcase.assertEqual(decoded["schema"], SCHEMA)
    return decoded


class AccountingTest(unittest.TestCase):
    def test_arena_combat_overkill_and_readonly(self):
        cfg = Arena(
            left=Army("knight:3", tactic="focus"),
            right=Army("archer:4", tactic="kite"),
            distance=10,
            limit_s=45,
        )
        w, controllers = arena_setup(cfg, seed=11, trace=True)
        run(w, controllers, interval=cfg.interval)

        dirty_before = w._dirty
        events_before = len(w.events)
        report = _assert_json_clean(self, summarize(w))
        self.assertEqual(w._dirty, dirty_before)
        self.assertEqual(len(w.events), events_before)
        checksum_before = w.checksum()
        report_again = summarize(w)
        self.assertEqual(w.checksum(), checksum_before)
        self.assertEqual(report, report_again)

        self.assertTrue(report["trace"]["complete"])
        self.assertTrue(report["reconciliation"]["ok"])
        self.assertEqual(report["reconciliation"]["errors"], [])
        self.assertEqual(set(report["players"]), {"1", "2"})
        self.assertEqual(set(report["teams"]), {"solo:1", "solo:2"})

        p1, p2 = report["players"]["1"], report["players"]["2"]
        self.assertEqual(p1["entities"]["summary"]["initial"], 3)
        self.assertEqual(p2["entities"]["summary"]["initial"], 4)
        self.assertGreater(p1["combat"]["damage_dealt"]["total"]["actual"], 0)
        self.assertEqual(
            p1["combat"]["damage_dealt"]["total"]["raw"],
            round(
                p1["combat"]["damage_dealt"]["total"]["actual"]
                + p1["combat"]["damage_dealt"]["total"]["overkill"],
                6,
            ),
        )
        # Damage dealt by player 1 must equal damage taken by player 2 in a 1v1 arena.
        self.assertEqual(
            p1["combat"]["damage_dealt"]["total"]["actual"],
            p2["combat"]["damage_taken"]["total"]["actual"],
        )
        self.assertEqual(p1["idle_and_stuck"]["idle_time"]["status"], "unknown")
        self.assertIsNone(p1["idle_and_stuck"]["idle_time"]["ticks"])

    def test_three_seat_match_and_session_reload(self):
        cfg = Match(
            teams=(1, 1, 2),
            strategies=("rush", "balanced", "boom"),
            terrain="open",
            limit_s=90,
            hz=2,
            interval=3,
        )
        w, bots = match_setup(cfg, seed=19, trace=True)
        run(w, bots, interval=cfg.interval)
        report = _assert_json_clean(self, summarize(w))

        self.assertTrue(report["reconciliation"]["ok"])
        self.assertEqual(set(report["players"]), {"1", "2", "3"})
        self.assertEqual(set(report["teams"]), {"team:1", "team:2"})
        self.assertEqual(report["teams"]["team:1"]["players"], [1, 2])
        self.assertEqual(report["teams"]["team:2"]["players"], [3])
        for pid in ("1", "2", "3"):
            prow = report["players"][pid]
            self.assertTrue(prow["economy"]["balanced"])
            self.assertTrue(prow["entities"]["summary"]["balanced"])
            self.assertGreater(prow["economy"]["delivered"]["total"], 0)
            self.assertGreater(prow["economy"]["spent"]["total"], 0)
        self.assertEqual(
            report["teams"]["team:1"]["economy"]["delivered"]["total"],
            report["players"]["1"]["economy"]["delivered"]["total"]
            + report["players"]["2"]["economy"]["delivered"]["total"],
        )

        # Session save/reload preserves full events and reproduces the exact same report.
        sess = Session.match(cfg, seed=23)
        for _ in range(10):
            if sess.done:
                break
            sess.step()
        reloaded = Session.loads(sess.dumps())
        orig_report = _assert_json_clean(self, summarize(sess._world))
        reload_report = _assert_json_clean(self, summarize(reloaded._world))
        self.assertTrue(orig_report["reconciliation"]["ok"])
        self.assertEqual(orig_report, reload_report)

    def test_standard_rules_tc_castle_vs_cavalry_and_ram_production_attack(self):
        rules = Rules.load(STANDARD_RULES)
        slots = [
            Slot(3, team=0, age=4, stock=(1000, 1000, 1000, 1000)),
            Slot(7, team=0, age=4, stock=(1000, 1000, 1000, 1000)),
            Slot(42, team=None, age=4, stock=(1000, 1000, 1000, 1000)),
        ]
        w = World(Grid.plain(48, 32), slots, rules=rules, seed=5, hz=4, victory="sandbox", limit_s=120, trace=True)

        # Seat 3 (team:0): TC with villager crew + castle shooting enemy cavalry.
        tc = w.spawn(3, "town_center", (10, 10))
        vil = w.spawn(3, "villager", (13, 10))
        castle = w.spawn(3, "castle", (10, 22))
        # Seat 7 (team:0): extra house for ram to smash later.
        house = w.spawn(7, "house", (24, 16))
        # Seat 42 (solo:42): knights attacking TC/castle + workshop training a ram.
        k_tc = w.spawn(42, "knight", (15, 10), hp=30)
        k_castle = w.spawn(42, "knight", (16, 22), hp=35)
        ws = w.spawn(42, "workshop", (30.5, 16.5))
        w.spawn(42, "house", (34, 16))
        w.spawn(42, "house", (34, 20))

        # Board villager into TC so TC can fire, and queue a ram at seat 42's workshop.
        w.advance({3: [Order(vil, "board", tc)], 42: [Order(ws, "train", item="ram")]}, until=10)
        # Advance until ram spawns (36s training time -> 46s total) and TC/castle finish cavalry.
        w.advance(until=48)

        rams = [u for u in w.units.values() if u.owner == 42 and u.kind == "ram"]
        self.assertEqual(len(rams), 1)
        ram_id = rams[0].id
        # Send ram to attack seat 7's house.
        w.advance({42: [Order(ram_id, "assault", point=(24, 16))]}, until=75)

        report = _assert_json_clean(self, summarize(w))
        self.assertTrue(report["reconciliation"]["ok"], report["reconciliation"]["errors"])
        self.assertEqual(set(report["players"]), {"3", "7", "42"})
        self.assertEqual(set(report["teams"]), {"team:0", "solo:42"})

        p3_dmg = report["players"]["3"]["combat"]["damage_dealt"]
        self.assertIn("town_center", p3_dmg["buildings"])
        self.assertIn("castle", p3_dmg["buildings"])
        self.assertGreater(p3_dmg["buildings"]["town_center"]["by_victim_group"]["cavalry"]["actual"], 0)
        self.assertGreater(p3_dmg["buildings"]["castle"]["by_victim_group"]["cavalry"]["actual"], 0)
        # Castle 5-arrow volley against 35 HP knight must produce overkill > 0.
        self.assertGreater(p3_dmg["buildings"]["castle"]["overkill"], 0)
        # Team aggregation also shows building damage against cavalry.
        t0_dmg = report["teams"]["team:0"]["combat"]["damage_dealt"]
        self.assertGreater(t0_dmg["buildings"]["castle"]["by_victim_group"]["cavalry"]["actual"], 0)
        self.assertGreater(t0_dmg["buildings"]["town_center"]["by_victim_group"]["cavalry"]["actual"], 0)

        p42 = report["players"]["42"]
        self.assertEqual(p42["entities"]["by_kind"]["ram"]["trained"], 1)
        self.assertGreater(p42["economy"]["spent_by_category"]["train"]["wood"], 0)
        self.assertGreater(p42["combat"]["damage_dealt"]["by_attacker_kind"]["ram"]["by_victim_group"]["building"]["actual"], 0)
        self.assertGreater(p42["combat"]["damage_dealt"]["by_attacker_kind"]["ram"]["by_victim_kind"]["house"]["actual"], 0)
        self.assertNotIn(house, w.units)
        self.assertNotIn(k_tc, w.units)
        self.assertNotIn(k_castle, w.units)

    def test_transport_carrying_and_sinking(self):
        grid = Grid.plain(24, 16, water_y=8)
        w = World(grid, [Slot(1, age=3), Slot(2, age=3)], seed=3, hz=4, victory="sandbox", limit_s=120, trace=True)

        # Surviving transport holding 1 knight; doomed transport holding 2 knights sunk by galleys.
        safe_ship = w.spawn(1, "transport", (4.5, 8.5))
        safe_rider = w.spawn(1, "knight", (4.5, 7.5))
        doomed_ship = w.spawn(1, "transport", (12.5, 8.5), hp=20)
        r1 = w.spawn(1, "knight", (12.5, 7.5))
        r2 = w.spawn(1, "knight", (13.5, 7.5))

        g1 = w.spawn(2, "galley", (12.5, 13.5))
        g2 = w.spawn(2, "galley", (13.5, 13.5))

        w.advance({
            1: [
                Order(safe_rider, "board", safe_ship),
                Order(r1, "board", doomed_ship),
                Order(r2, "board", doomed_ship),
            ],
        }, until=4)
        self.assertEqual(w.units[safe_ship].capacity_used, 1)
        self.assertEqual(w.units[doomed_ship].capacity_used, 2)

        # Move galleys into range and sink doomed_ship.
        w.advance({
            2: [Order(g1, "assault", point=(12.5, 10.5)), Order(g2, "assault", point=(13.5, 10.5))],
        }, until=25)
        self.assertNotIn(doomed_ship, w.units)
        self.assertNotIn(r1, w.units)
        self.assertNotIn(r2, w.units)
        self.assertIn(safe_ship, w.units)
        self.assertIn(safe_rider, w.units)

        report = _assert_json_clean(self, summarize(w))
        self.assertTrue(report["reconciliation"]["ok"], report["reconciliation"]["errors"])
        c1 = report["players"]["1"]["carriers"]
        self.assertEqual(c1["boarded"], 3)
        self.assertEqual(c1["currently_inside"], 1)
        self.assertEqual(c1["currently_inside_by_kind"], {"knight": 1})
        self.assertEqual(c1["carrier_lost_deaths"], 2)
        self.assertEqual(c1["carrier_lost_by_kind"], {"knight": 2})
        self.assertEqual(len(c1["destroyed_carriers"]), 1)
        self.assertEqual(c1["destroyed_carriers"][0]["id"], doomed_ship)
        self.assertEqual(c1["destroyed_carriers"][0]["passengers_lost"], 2)
        self.assertEqual(c1["destroyed_carriers"][0]["passenger_kinds"], {"knight": 2})

        d1 = report["players"]["1"]["combat"]["deaths"]
        self.assertEqual(d1["by_reason"], {"carrier_lost": 2, "combat": 1})
        self.assertEqual(d1["by_kind_and_reason"]["knight"], {"carrier_lost": 2})
        k2 = report["players"]["2"]["combat"]["kills"]
        self.assertEqual(k2["by_reason"], {"carrier_lost": 2, "combat": 1})
        self.assertEqual(k2["total"], 3)

    def test_upgrades_not_deaths_and_cancellations_and_interrupted_queue(self):
        w = World(
            Grid.plain(24, 24),
            [Slot(1, age=3, stock=(1000, 1000, 1000, 1000)), Slot(2, age=3)],
            seed=9,
            hz=4,
            victory="sandbox",
            limit_s=150,
            trace=True,
        )
        rng_b = w.spawn(1, "range", (6.5, 6.5))
        rng_b2 = w.spawn(1, "range", (12.5, 6.5))
        w.spawn(1, "house", (4, 12))
        w.spawn(1, "house", (8, 12))
        a1 = w.spawn(1, "archer", (9, 9))
        a2 = w.spawn(1, "archer", (4, 10))
        # Queue crossbows upgrade on rng_b, and queue an archer on rng_b2 (upgraded mid-queue) + another to cancel.
        w.advance({
            1: [
                Order(rng_b, "research", item="crossbows"),
                Order(rng_b2, "train", item="archer"),
            ],
        }, until=2)
        # Queue a second archer on rng_b2 and immediately cancel the front job.
        w.advance({1: [Order(rng_b2, "train", item="archer")]}, until=3)
        w.advance({1: [Order(rng_b2, "cancel")]}, until=4)
        # Finish crossbows (35s) and the remaining queued archer (upgraded to crossbowman).
        w.advance(until=45)

        # Destroy rng_b2 while it has a newly queued crossbowman to test interrupted cost reconciliation.
        w.advance({1: [Order(rng_b2, "train", item="crossbowman")]}, until=46)
        w.units[rng_b2].hp = 5
        enemy = w.spawn(2, "knight", (15, 6.5))
        w.observe(2)
        w.advance({2: [Order(enemy, "attack", w.contact_id(2, rng_b2))]}, until=52)
        self.assertNotIn(rng_b2, w.units)
        # Also kill one upgraded crossbowman to verify upgraded unit deaths reconcile cleanly.
        w.units[a1].hp = 5
        w.observe(2)
        w.advance({2: [Order(enemy, "assault", point=(9, 9))]}, until=65)
        self.assertNotIn(a1, w.units)
        self.assertIn(a2, w.units)

        report = _assert_json_clean(self, summarize(w))
        self.assertTrue(report["reconciliation"]["ok"], report["reconciliation"]["errors"])
        p1 = report["players"]["1"]
        # Archers converted to crossbowman: upgraded_out=2, deaths=0!
        self.assertEqual(p1["entities"]["by_kind"]["archer"]["initial"], 2)
        self.assertEqual(p1["entities"]["by_kind"]["archer"]["upgraded_out"], 2)
        self.assertEqual(p1["entities"]["by_kind"]["archer"]["deaths"], 0)
        self.assertEqual(p1["entities"]["by_kind"]["archer"]["alive"], 0)
        self.assertEqual(p1["entities"]["by_kind"]["crossbowman"]["upgraded_in"], 2)
        self.assertEqual(p1["entities"]["by_kind"]["crossbowman"]["trained"], 1)
        self.assertGreaterEqual(p1["entities"]["by_kind"]["crossbowman"]["deaths"], 1)
        self.assertEqual(
            p1["entities"]["by_kind"]["crossbowman"]["alive"],
            3 - p1["entities"]["by_kind"]["crossbowman"]["deaths"],
        )
        self.assertEqual(len(p1["entities"]["upgrades"]), 1)
        self.assertEqual(p1["entities"]["upgrades"][0]["from"], "archer")
        self.assertEqual(p1["entities"]["upgrades"][0]["to"], "crossbowman")
        self.assertEqual(p1["entities"]["upgrades"][0]["count"], 2)
        # Cancellation & interrupted queue tracked and reconciled.
        self.assertEqual(p1["economy"]["cancellations"]["count"], 1)
        self.assertEqual(p1["economy"]["cancellations"]["refund"]["gold"], 45)
        self.assertEqual(p1["economy"]["refund"]["gold"], 45)
        self.assertEqual(p1["economy"]["interrupted"]["gold"], 45)
        self.assertEqual(p1["economy"]["event_totals"]["interrupted"]["gold"], 45)

    def test_optional_trade_and_objective_ledgers(self):
        w = World(Grid.plain(16, 16), [Slot(1, team=1, stock=(100, 100, 0, 0)), Slot(2, team=1), Slot(3, team=2)], trace=True)
        w.spawn(1, "villager", (4, 4))
        w.spawn(2, "villager", (6, 4))
        w.spawn(3, "villager", (12, 12))
        # Simulate trade_out from seat 1 -> trade_in to seat 2, plus objective_in for seat 3.
        p1, p2, p3 = w.players[1], w.players[2], w.players[3]
        p1.stock[1] -= 40
        p1.log_cost("trade_out", (0, 40, 0, 0))
        p2.stock[1] += 40
        p2.log_cost("trade_in", (0, 40, 0, 0))
        p3.stock[2] += 25
        p3.log_cost("objective_in", (0, 0, 25, 0))

        report = _assert_json_clean(self, summarize(w))
        self.assertTrue(report["reconciliation"]["ok"], report["reconciliation"]["errors"])
        self.assertEqual(report["players"]["1"]["economy"]["trade_out"]["wood"], 40)
        self.assertTrue(report["players"]["1"]["economy"]["optional_ledgers"]["trade_out"])
        self.assertEqual(report["players"]["2"]["economy"]["trade_in"]["wood"], 40)
        self.assertEqual(report["players"]["3"]["economy"]["objective_in"]["gold"], 25)
        self.assertEqual(report["teams"]["team:1"]["economy"]["trade_in"]["wood"], 40)
        self.assertEqual(report["teams"]["team:1"]["economy"]["trade_out"]["wood"], 40)

    def test_splash_sharing_damage_event_and_unknown_source(self):
        w = World(
            Grid.plain(24, 24),
            [Slot(1, team=1), Slot(2, team=1), Slot(3, team=2)],
            rules=Rules.load(STANDARD_RULES),
            trace=True,
        )
        m = w.spawn(1, "mangonel", (6, 12))
        ally = w.spawn(2, "militia", (11, 12))
        e1 = w.spawn(3, "militia", (12, 12))
        e2 = w.spawn(3, "archer", (12.4, 12.2))

        w.step()
        # Pattern A: fire aimed at e1 followed by shared "damage" events for primary, secondary enemy, and allied friendly fire.
        w.event("fire", m, target=e1, shots=1, impact=w.tick, aim=(12, 12), flight_ticks=0)
        w.event("damage", m, target=e1, damage=30, weapon="mangonel", overkill=0, hp=10)
        w.event("damage", m, target=e2, damage=20, weapon="mangonel", overkill=5, hp=10)
        w.event("damage", m, target=ally, damage=15, weapon="mangonel", overkill=0, hp=25)
        # Pattern B: multi-hit splash payload inside a single "damage" event.
        w.event("damage", m, weapon="mangonel", hits=[
            {"target": e1, "damage": 5, "overkill": 0, "hp": 5, "splash": False},
            {"target": e2, "damage": 4, "overkill": 0, "hp": 6, "splash": True},
        ])
        # Unknown source (actor=0) must be reported explicitly as unknown, never guessed.
        w.event("damage", 0, target=e1, damage=3, weapon="", overkill=0, hp=2)

        report = _assert_json_clean(self, summarize(w))
        self.assertTrue(report["reconciliation"]["ok"], report["reconciliation"]["errors"])
        d1 = report["players"]["1"]["combat"]["damage_dealt"]
        self.assertEqual(d1["total"]["actual"], 74)
        self.assertEqual(d1["total"]["overkill"], 5)
        self.assertEqual(d1["enemy"]["actual"], 59)
        self.assertEqual(d1["friendly_fire"]["actual"], 15)
        self.assertEqual(d1["splash"]["actual"], 39)
        self.assertEqual(d1["splash"]["overkill"], 5)
        self.assertEqual(report["unknown_source_damage"]["actual"], 3)
        self.assertEqual(report["players"]["3"]["combat"]["damage_taken"]["by_attacker_player"]["unknown"]["actual"], 3)
        self.assertTrue(any(u["kind"] == "damage_source" for u in report["unknowns"]))

    def test_idle_blocked_stalled_and_stranded_detection(self):
        rows = [
            "................",
            "....###.........",
            "....#.#.........",
            "....###.........",
            "................",
            "................",
            "................",
            "................",
        ]
        w = World(Grid(rows), [Slot(1, stock=(200, 200, 0, 0)), Slot(2)], hz=4, trace=True)
        trapped = w.spawn(1, "knight", (5.5, 2.5))
        idle_vil = w.spawn(1, "villager", (1.5, 1.5))
        idle_mil = w.spawn(1, "militia", (2.5, 1.5))
        builder = w.spawn(1, "villager", (10.5, 5.5))
        gatherer = w.spawn(1, "villager", (12.5, 6.5))
        depot = w.spawn(1, "mill", (14, 6))
        node = w.resource("food", (12.5, 5.5), 50)
        w.spawn(2, "knight", (1.5, 6.5))

        # Order trapped knight out of walled box, builder to start a house then abandon it,
        # and gatherer to collect food before the mill is destroyed.
        w.observe(1)
        g_handle = w.resource_handle(1, node)
        w.advance({
            1: [
                Order(trapped, "move", point=(12.5, 2.5)),
                Order(builder, "build", point=(10, 2), item="house"),
                Order(gatherer, "gather", g_handle),
            ],
        }, until=1)
        w.advance({1: [Order(builder, "idle")]}, until=10)
        # Ensure gatherer has cargo and is returning, then destroy depot so gatherer is stranded.
        u_g = w.units[gatherer]
        if not u_g.cargo:
            w.advance(until=18)
        u_g.returning = True
        w.kill(w.units[depot], 0, "combat")

        report = _assert_json_clean(self, summarize(w))
        self.assertTrue(report["reconciliation"]["ok"], report["reconciliation"]["errors"])
        stuck = report["players"]["1"]["idle_and_stuck"]
        self.assertGreaterEqual(stuck["end_idle_units"], 3)
        self.assertIn(idle_vil, stuck["end_idle_ids"])
        self.assertIn(idle_mil, stuck["end_idle_ids"])
        self.assertEqual(stuck["end_blocked_units"], 1)
        self.assertEqual(stuck["end_blocked"][0]["id"], trapped)
        self.assertGreater(stuck["end_blocked"][0]["blocked_ticks"], 0)
        self.assertGreater(stuck["blocked_events"], 0)
        self.assertEqual(stuck["end_stalled_foundations"], 1)
        self.assertEqual(stuck["end_stranded_gatherers"], 1)
        self.assertEqual(stuck["end_stranded_gatherer_ids"], [gatherer])
        self.assertEqual(stuck["idle_time"]["status"], "unknown")
        self.assertIsNone(stuck["idle_time"]["ticks"])
        self.assertEqual(stuck["blocked_time_total"]["status"], "unknown")
        self.assertIsNone(stuck["blocked_time_total"]["ticks"])
        self.assertEqual(report["players"]["1"]["combat"]["deaths"]["by_killer_player"]["unknown"], 1)
        self.assertTrue(any(u["kind"] == "death_source" for u in report["unknowns"]))

    def test_trace_disabled_and_batch_cleared_reject_or_partial_without_fake_zeros(self):
        # 1. trace=False
        cfg = Arena(left=Army("knight:2"), right=Army("pikeman:3"), distance=8, limit_s=30)
        w_off, ctrls = arena_setup(cfg, seed=4, trace=False)
        run(w_off, ctrls, interval=cfg.interval)
        with self.assertRaisesRegex(ValueError, "disabled"):
            summarize(w_off)

        partial_off = _assert_json_clean(self, summarize(w_off, partial=True))
        self.assertFalse(partial_off["trace"]["complete"])
        self.assertEqual(partial_off["trace"]["status"], "disabled")
        self.assertFalse(partial_off["reconciliation"]["ok"])
        self.assertTrue(partial_off["reconciliation"]["state_ok"])
        self.assertIsNone(partial_off["unknown_source_damage"])
        self.assertIsNone(partial_off["players"]["1"]["combat"]["damage_dealt"])
        self.assertIsNone(partial_off["players"]["1"]["combat"]["kills"])
        self.assertIsNone(partial_off["players"]["1"]["entities"]["summary"]["initial"])
        self.assertIsNone(partial_off["players"]["1"]["idle_and_stuck"]["blocked_events"])
        self.assertIsNone(partial_off["teams"]["solo:1"]["combat"]["damage_dealt"])

        # 2. batch _Trajectory clears world.events every interval
        w_batch, ctrls_b = arena_setup(cfg, seed=4, trace=True)
        run(w_batch, ctrls_b, interval=cfg.interval, sample=_Trajectory())
        self.assertEqual(len(w_batch.events), 0)
        self.assertGreater(sum(w_batch.counts.values()), 0)
        with self.assertRaisesRegex(ValueError, "truncated"):
            summarize(w_batch)

        partial_batch = _assert_json_clean(self, summarize(w_batch, partial=True))
        self.assertFalse(partial_batch["trace"]["complete"])
        self.assertEqual(partial_batch["trace"]["status"], "truncated")
        self.assertGreater(partial_batch["trace"]["expected_events"], 0)
        self.assertEqual(partial_batch["trace"]["recorded_events"], 0)
        self.assertTrue(partial_batch["trace"]["missing_events"])
        self.assertIsNone(partial_batch["players"]["1"]["combat"]["damage_dealt"])
        self.assertIsNone(partial_batch["players"]["1"]["economy"]["spent_by_category"])

    def test_corrupted_books_are_detected(self):
        cfg = Match(teams=(1, 2, 2), strategies=("rush", "balanced", "boom"), limit_s=45, hz=2, interval=3)
        base, bots = match_setup(cfg, seed=31, trace=True)
        run(base, bots, interval=cfg.interval)
        self.assertTrue(summarize(base)["reconciliation"]["ok"])

        cases = [
            ("stock_imbalance", lambda w: w.players[1].stock.__setitem__(0, w.players[1].stock[0] + 17)),
            ("cargo_imbalance", lambda w: w.players[1].totals["collected"].__setitem__(0, w.players[1].totals["collected"][0] + 5)),
            (
                "event_spent_mismatch",
                lambda w: (
                    w.players[1].totals["spent"].__setitem__(1, w.players[1].totals["spent"][1] + 10),
                    w.players[1].stock.__setitem__(1, max(0, w.players[1].stock[1] - 10)),
                ),
            ),
            ("removed_without_death", lambda w: w.units.pop(next(u.id for u in w.units.values() if u.owner == 1))),
            ("losses_counter_mismatch", lambda w: w.losses.__setitem__((1, "villager"), w.losses[(1, "villager")] + 1)),
            ("produced_counter_mismatch", lambda w: w.produced.__setitem__((1, "villager"), w.produced[(1, "villager")] + 1)),
            ("population_mismatch", lambda w: setattr(w.players[1], "pop", w.players[1].pop + 3)),
            ("housing_mismatch", lambda w: setattr(w.players[1], "housing", w.players[1].housing + 5)),
            ("unclassified_total_ledger", lambda w: w.players[1].log_cost("mystery_bonus", (10, 0, 0, 0))),
            (
                "carrier_capacity_mismatch",
                lambda w: setattr(next(u for u in w.units.values() if u.owner == 1 and u.kind == "town_center"), "capacity_used", 2),
            ),
            (
                "invalid_damage_event",
                lambda w: (
                    w.events.append({"tick": w.tick, "event": "damage", "actor": 0, "target": next(iter(w.units)), "damage": -5, "weapon": "sword", "overkill": 0, "hp": 10}),
                    w.counts.update({"damage": 1}),
                ),
            ),
        ]
        for expected_code, tamper in cases:
            with self.subTest(expected_code=expected_code):
                broken = deepcopy(base)
                tamper(broken)
                report = _assert_json_clean(self, summarize(broken))
                self.assertFalse(report["reconciliation"]["ok"])
                codes = {err["code"] for err in report["reconciliation"]["errors"]}
                self.assertIn(expected_code, codes, f"got {codes}")

    def test_asymmetric_team_win_civs_multi_conversion_renew_and_edge_inputs(self):
        with self.assertRaises(TypeError):
            summarize({"not": "a world"})

        rules = Rules.load(STANDARD_RULES)
        grid = Grid.plain(32, 24, water_y=12)
        slots = [
            Slot(5, team=2, age=3, civ="agrarian", stock=(600, 600, 600, 0)),
            Slot(9, team=2, age=3, civ="maritime", stock=(600, 600, 600, 0)),
            Slot(14, team=None, age=3, civ="cavalry", stock=(200, 200, 200, 0)),
        ]
        w = World(grid, slots, rules=rules, seed=13, hz=4, victory="conquest", limit_s=180, trace=True)
        # Seat 5 (agrarian): farm renewal test.
        w.spawn(5, "mill", (6, 6))
        farm = w.spawn(5, "farm", (8, 6))
        vil = w.spawn(5, "villager", (8, 7.5))
        # Drain farm node so villager can renew it immediately.
        w.nodes[w.units[farm].resource_id].amount = 0
        # Seat 9 (maritime): dock researching naval_drill (converts both galley & fire_ship).
        dock = w.spawn(9, "dock", (14.5, 13.5))
        w.spawn(9, "galley", (14.5, 17.5))
        w.spawn(9, "fire_ship", (16.5, 17.5))
        # Seat 14 (solo, cavalry): lone militia defeated by seat 5's knight.
        w.spawn(5, "knight", (20, 6))
        foe = w.spawn(14, "militia", (23, 6), hp=8)

        # Fresh tick-0 report checks zero-duration idle note and full balance.
        tick0 = _assert_json_clean(self, summarize(w))
        self.assertTrue(tick0["reconciliation"]["ok"])
        self.assertEqual(tick0["players"]["5"]["idle_and_stuck"]["idle_time"]["status"], "zero_duration")

        # Start farm renewal (15s) and naval_drill (55s) first, then defeat seat 14 after both complete.
        w.advance({5: [Order(vil, "renew", farm)], 9: [Order(dock, "research", item="naval_drill")]}, until=60)
        knight_id = next(u.id for u in w.units.values() if u.owner == 5 and u.kind == "knight")
        w.observe(5)
        w.advance({5: [Order(knight_id, "attack", w.contact_id(5, foe))]}, until=80)

        report = _assert_json_clean(self, summarize(w))
        self.assertTrue(report["reconciliation"]["ok"], report["reconciliation"]["errors"])
        self.assertEqual(report["match"]["status"], "win")
        self.assertEqual(report["match"]["winners"], [5, 9])
        self.assertEqual(report["match"]["winning_sides"], ["team:2"])
        self.assertEqual(report["match"]["defeated"], [14])
        self.assertTrue(report["teams"]["team:2"]["winner"])
        self.assertTrue(report["teams"]["solo:14"]["defeated"])
        # Agrarian farm renewed (wood cost discounted to 48).
        p5 = report["players"]["5"]
        self.assertEqual(p5["civ"], "agrarian")
        self.assertEqual(p5["entities"]["by_kind"]["farm"]["renewed"], 1)
        self.assertEqual(p5["economy"]["spent_by_category"]["renew"]["wood"], 48)
        # Maritime naval_drill converted both ship lines with 0 deaths.
        p9 = report["players"]["9"]
        self.assertEqual(p9["entities"]["by_kind"]["galley"]["upgraded_out"], 1)
        self.assertEqual(p9["entities"]["by_kind"]["war_galley"]["upgraded_in"], 1)
        self.assertEqual(p9["entities"]["by_kind"]["fire_ship"]["upgraded_out"], 1)
        self.assertEqual(p9["entities"]["by_kind"]["heavy_fire_ship"]["upgraded_in"], 1)
        self.assertEqual(p9["entities"]["summary"]["deaths"], 0)
        self.assertEqual(len(p9["entities"]["upgrades"]), 2)


if __name__ == "__main__":
    unittest.main()
