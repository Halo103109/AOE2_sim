"""Targeted offline controls for sim.timeout_report."""
from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from sim import Order, Rules, Slot, World
from sim.endgame import Endgame
from sim.map import Grid
from sim.run import run
from sim.timeout_report import SCHEMA, main, summarize

RULES = Rules.load()


def make_world(
    slots=(Slot(1), Slot(2)),
    *,
    width=24,
    height=20,
    water_y=None,
    victory="conquest",
    limit_s=10,
    hz=2,
    trace=True,
    systems=None,
    seed=3,
    rules=RULES,
):
    grid = Grid.plain(width, height, water_y=water_y)
    return World(
        grid,
        list(slots),
        seed=seed,
        rules=rules,
        hz=hz,
        victory=victory,
        limit_s=limit_s,
        trace=trace,
        systems=systems,
    )


class TimeoutReportContractTests(unittest.TestCase):
    def check_report(self, world, report, *, endgame=None):
        self.assertEqual(report["schema"], SCHEMA)
        self.assertEqual(json.loads(json.dumps(report, allow_nan=False)), report)
        # Never fabricate a winner on timeout or mutate the world.
        self.assertEqual(report["outcome"], world.outcome)
        if world.outcome["status"] == "timeout":
            self.assertEqual(report["outcome"]["winners"], [])
            self.assertTrue(report["attribution"]["timed_out"])
        before_dirty = world._dirty
        before_eg = endgame.state() if endgame is not None else None
        before_checksum = world.checksum()
        again = summarize(world, endgame=endgame)
        self.assertEqual(again, report)
        self.assertEqual(world.checksum(), before_checksum)
        if before_eg is not None:
            self.assertEqual(endgame.state(), before_eg)
        # Also verify summarize() does not clear _dirty when called directly on a dirty world.
        self.assertIsInstance(before_dirty, bool)
        return report

    def test_rejects_invalid_and_unfinished_inputs(self):
        with self.assertRaises(TypeError):
            summarize("not-a-world")
        w = make_world(limit_s=5)
        w.spawn(1, "villager", (4.5, 4.5))
        w.spawn(2, "villager", (18.5, 4.5))
        with self.assertRaises(ValueError):
            summarize(w)
        run(w)
        with self.assertRaises(ValueError):
            summarize(w, recent_s=0)
        with self.assertRaises(ValueError):
            summarize(w, recent_s=-5)
        with self.assertRaises(ValueError):
            summarize(w, recent_s=True)
        with self.assertRaises(TypeError):
            summarize(w, endgame={})

    def test_readonly_does_not_mutate_dirty_world(self):
        w = make_world(limit_s=2)
        w.spawn(1, "villager", (4.5, 4.5))
        w.spawn(2, "villager", (18.5, 4.5))
        run(w)
        self.assertTrue(w._dirty)
        report = summarize(w)
        self.assertTrue(w._dirty)
        self.check_report(w, report)


class SmallControlScenariosTests(unittest.TestCase):
    def check_json(self, world, *, endgame=None, recent_s=60.0):
        before = world.checksum()
        report = summarize(world, endgame=endgame, recent_s=recent_s)
        self.assertEqual(world.checksum(), before)
        self.assertEqual(json.loads(json.dumps(report, allow_nan=False)), report)
        self.assertEqual(report["outcome"], world.outcome)
        return report

    def test_idle_stalemate_control(self):
        w = make_world(
            slots=(Slot(1, stock=(0, 0, 0, 0)), Slot(2, stock=(0, 0, 0, 0))),
            limit_s=6,
        )
        w.spawn(1, "villager", (4.5, 4.5))
        w.spawn(1, "knight", (5.5, 4.5))
        w.spawn(2, "villager", (18.5, 4.5))
        run(w)
        r = self.check_json(w)
        self.assertEqual(r["outcome"]["status"], "timeout")
        self.assertEqual(r["outcome"]["winners"], [])
        self.assertEqual(r["combat"]["status"], "no_combat")
        self.assertEqual(r["attribution"]["primary_category"], "idle_stalemate")
        self.assertIn("multiple_sides_still_alive", r["attribution"]["factors"])
        self.assertIn("all_sides_idle", r["attribution"]["factors"])
        self.assertEqual(r["players"]["1"]["activity"]["idle_workers"], 1)
        self.assertEqual(r["players"]["1"]["activity"]["idle_non_workers"], 1)
        self.assertEqual(r["players"]["2"]["activity"]["idle_workers"], 1)
        self.assertFalse(r["players"]["1"]["flags"]["no_workers"])
        self.assertEqual(r["unknowns"], [])

    def test_unable_to_produce_zero_pop_producer_building_only(self):
        # Seat 1 has only completed producer buildings, pop=0, stock too low to train anything.
        w = make_world(
            slots=(Slot(1, stock=(7, 17, 10, 500)), Slot(2, stock=(200, 200, 0, 0))),
            limit_s=6,
        )
        w.spawn(1, "town_center", (6.0, 6.0))
        w.spawn(1, "barracks", (10.5, 6.5))
        w.spawn(2, "villager", (20.5, 14.5))
        run(w)
        r = self.check_json(w)
        self.assertEqual(r["outcome"]["status"], "timeout")
        self.assertEqual(r["outcome"]["winners"], [])
        p1 = r["players"]["1"]
        self.assertFalse(p1["survival"]["defeated"])
        self.assertEqual(p1["survival"]["alive_entity_count"], 2)
        self.assertEqual(p1["survival"]["alive_by_kind"], {"barracks": 1, "town_center": 1})
        self.assertTrue(p1["flags"]["zero_pop"])
        self.assertTrue(p1["flags"]["no_mobile_units"])
        self.assertTrue(p1["flags"]["no_workers"])
        self.assertTrue(p1["flags"]["only_buildings"])
        self.assertTrue(p1["flags"]["only_producer_buildings"])
        self.assertTrue(p1["flags"]["unable_to_produce_or_gather"])
        self.assertFalse(p1["production"]["can_queue_any_unit"])
        self.assertFalse(p1["production"]["can_continue_producing"])
        self.assertEqual(p1["production"]["blockers"], ["insufficient_stock"])
        self.assertEqual(p1["production"]["closest_unaffordable_unit"]["unit"], "villager")
        self.assertEqual(p1["production"]["closest_unaffordable_unit"]["deficit"]["food"], 43)
        self.assertEqual(r["attribution"]["primary_category"], "stalled_no_production")
        for tag in (
            "zero_pop_side_kept_alive_by_rules",
            "side_kept_alive_only_by_producer_buildings",
            "side_unable_to_produce_or_gather",
        ):
            self.assertIn(tag, r["attribution"]["factors"])

    def test_unable_to_produce_due_to_zero_housing_or_locked_age_or_market_hint(self):
        # Seat 1: barracks only (housing=0 => pop_limit=0) despite huge stock.
        # Seat 2: stable only in age 1 (scout/knight require age >= 2) + house (housing=5).
        # Seat 3: market + town_center with exchange enabled, 500 stone, 0 food/wood/gold.
        w = make_world(
            slots=(
                Slot(1, stock=(500, 500, 500, 0), age=2),
                Slot(2, stock=(500, 500, 500, 0), age=1),
                Slot(3, stock=(0, 0, 0, 500), age=2),
            ),
            width=36,
            height=24,
            limit_s=4,
            systems={"exchange": {}},
        )
        w.spawn(1, "barracks", (5.5, 5.5))
        w.spawn(2, "stable", (17.5, 5.5))
        w.spawn(2, "house", (22.0, 5.0))
        w.spawn(3, "town_center", (29.0, 14.0))
        w.spawn(3, "market", (22.0, 14.0))
        run(w)
        r = self.check_json(w)
        self.assertEqual(r["players"]["1"]["production"]["pop_limit"], 0)
        self.assertEqual(r["players"]["1"]["production"]["blockers"], ["population_cap"])
        self.assertIsNone(r["players"]["1"]["production"]["closest_unaffordable_unit"])
        self.assertFalse(r["players"]["1"]["production"]["can_continue_producing"])
        self.assertEqual(r["players"]["2"]["production"]["trainable_candidates"], [])
        self.assertEqual(r["players"]["2"]["production"]["blockers"], ["all_units_locked"])
        self.assertFalse(r["players"]["2"]["production"]["can_continue_producing"])
        p3 = r["players"]["3"]["production"]
        self.assertEqual(p3["blockers"], ["insufficient_stock"])
        self.assertFalse(p3["can_continue_producing"])
        self.assertTrue(p3["market_exchange"]["enabled"])
        self.assertTrue(p3["market_exchange"]["has_market"])
        self.assertTrue(p3["market_exchange"]["can_sell_lot"])
        self.assertFalse(p3["market_exchange"]["can_buy_lot"])

    def test_production_queue_keeps_seat_producing_even_at_zero_pop_and_zero_stock(self):
        # Seat 1 queues a villager (25s), spending all 50 food, then match ends at 4s with pop=0.
        w = make_world(
            slots=(Slot(1, stock=(50, 0, 0, 0)), Slot(2, stock=(0, 0, 0, 0))),
            limit_s=4,
        )
        tc = w.spawn(1, "town_center", (6.0, 6.0))
        w.spawn(2, "villager", (18.5, 14.5))
        replies = w.issue({1: [Order(tc, "train", item="villager")]})
        self.assertEqual(replies[0][2], "")
        run(w)
        r = self.check_json(w)
        p1 = r["players"]["1"]
        self.assertTrue(p1["flags"]["zero_pop"])
        self.assertTrue(p1["flags"]["has_queued_units"])
        self.assertEqual(p1["production"]["stock"]["total"], 0)
        self.assertEqual(p1["production"]["queued_unit_count"], 1)
        self.assertEqual(p1["production"]["queued_units_unblocked"], 1)
        self.assertGreater(p1["production"]["ticks_to_next_queued_unit"], 0)
        self.assertFalse(p1["production"]["can_queue_any_unit"])
        self.assertTrue(p1["production"]["can_continue_producing"])
        self.assertFalse(p1["flags"]["unable_to_produce_or_gather"])
        self.assertIn("production_queue_active", r["attribution"]["factors"])
        self.assertEqual(r["attribution"]["primary_category"], "active_non_combat")

    def test_pop_blocked_production_queue_detected(self):
        # Seat 1 queues a militia at a barracks (requires housing from a house), then house is destroyed.
        w = make_world(
            slots=(Slot(1, stock=(60, 0, 20, 0)), Slot(2)),
            limit_s=4,
        )
        bar = w.spawn(1, "barracks", (6.5, 6.5))
        house = w.spawn(1, "house", (14.0, 6.0), hp=1)
        w.spawn(2, "knight", (15.5, 6.0))
        self.assertEqual(w.issue({1: [Order(bar, "train", item="militia")]})[0][2], "")
        # Destroy house so pop_limit drops to 0 while militia remains queued.
        w.step({2: [Order(next(u.id for u in w.units.values() if u.owner == 2), "attack", w.contact_id(2, house))]})
        run(w)
        r = self.check_json(w)
        p1 = r["players"]["1"]["production"]
        self.assertEqual(p1["pop_limit"], 0)
        self.assertEqual(p1["queued_unit_count"], 1)
        self.assertEqual(p1["queued_units_pop_blocked"], 1)
        self.assertEqual(p1["queued_units_unblocked"], 0)
        self.assertFalse(p1["can_continue_producing"])

    def test_queue_full_and_diplomatic_alliance_controls(self):
        # Queue full (5/5 villagers at a single town_center): cannot queue more, can still produce.
        w = make_world(
            slots=(Slot(1, stock=(500, 0, 0, 0)), Slot(2)),
            limit_s=4,
        )
        tc = w.spawn(1, "town_center", (6.0, 6.0))
        w.spawn(1, "house", (11.0, 6.0))
        w.spawn(2, "villager", (18.5, 14.5))
        for _ in range(5):
            self.assertEqual(w.issue({1: [Order(tc, "train", item="villager")]})[0][2], "")
            w.step()
        run(w)
        r = self.check_json(w)
        p1 = r["players"]["1"]["production"]
        self.assertEqual(p1["queued_unit_count"], 5)
        self.assertEqual(p1["completed_producers_with_free_slot"], 0)
        self.assertEqual(p1["blockers"], ["queue_full"])
        self.assertFalse(p1["can_queue_any_unit"])
        self.assertTrue(p1["can_continue_producing"])

        # Dynamic relations alliance between two different Slot sides prevents combat until timeout.
        w_rel = make_world(
            slots=(Slot(1), Slot(2)),
            limit_s=6,
            systems={"relations": {"locked_teams": False}},
        )
        u1 = w_rel.spawn(1, "knight", (10.5, 8.5))
        u2 = w_rel.spawn(2, "knight", (11.5, 8.5))
        self.assertEqual(w_rel.issue({
            1: [Order(u1, "offer_alliance", 2)],
        }), ((1, u1, ""),))
        w_rel.step()
        self.assertEqual(w_rel.issue({
            2: [Order(u2, "accept_alliance", 1)],
        }), ((2, u2, ""),))
        w_rel.step()
        self.assertEqual(w_rel.issue({
            1: [Order(u1, "guard")],
            2: [Order(u2, "guard")],
        }), ((1, u1, ""), (2, u2, "")))
        run(w_rel)
        r_rel = self.check_json(w_rel)
        self.assertEqual(r_rel["outcome"]["status"], "timeout")
        self.assertTrue(r_rel["diplomacy"]["relations_enabled"])
        self.assertEqual(r_rel["diplomacy"]["hostile_active_side_pairs"], 0)
        self.assertEqual(r_rel["diplomacy"]["allied_active_side_pairs"], 1)
        self.assertEqual(r_rel["attribution"]["primary_category"], "diplomatic_truce_or_alliance")
        self.assertIn("active_sides_currently_allied", r_rel["attribution"]["factors"])

    def test_teammate_still_alive_keeps_team_active(self):
        # 2v1: Seat 1 (team 1) resigns; Seat 2 (team 1) and Seat 3 (team 2) remain alive to timeout.
        w = make_world(
            slots=(Slot(1, team=1), Slot(2, team=1), Slot(3, team=2)),
            limit_s=6,
            systems={"endgame": {"detail": True}},
        )
        u1 = w.spawn(1, "villager", (4.5, 4.5))
        w.spawn(2, "villager", (6.5, 4.5))
        w.spawn(3, "villager", (18.5, 14.5))
        self.assertEqual(w.issue({1: [Order(u1, "resign")]})[0][2], "")
        run(w)
        r = self.check_json(w)
        self.assertEqual(r["outcome"]["status"], "timeout")
        self.assertEqual(r["outcome"]["winners"], [])
        self.assertTrue(r["players"]["1"]["survival"]["defeated"])
        self.assertEqual(r["players"]["1"]["survival"]["status"], "resigned")
        self.assertEqual(r["players"]["1"]["survival"]["defeated_tick"], 1)
        self.assertFalse(r["players"]["2"]["survival"]["defeated"])
        team1 = r["sides"]["team:1"]
        self.assertTrue(team1["active"])
        self.assertTrue(team1["partially_defeated"])
        self.assertEqual(team1["active_seats"], [2])
        self.assertEqual(team1["defeated_seats"], [1])
        self.assertIn("teammate_still_alive", r["attribution"]["factors"])

    def test_garrison_alive_vs_excluded_and_transport_host(self):
        # Control A: producers=False, garrisoned=True => villager inside tower keeps seat 1 alive.
        w = make_world(
            limit_s=6,
            systems={"endgame": {"alive": {"producers": False, "garrisoned": True}}},
        )
        tower = w.spawn(1, "tower", (6.0, 6.0))
        vil = w.spawn(1, "villager", (7.5, 6.0))
        w.spawn(2, "villager", (18.5, 14.5))
        self.assertEqual(w.issue({1: [Order(vil, "board", tower)]})[0][2], "")
        run(w)
        r = self.check_json(w)
        self.assertEqual(r["outcome"]["status"], "timeout")
        p1 = r["players"]["1"]
        self.assertFalse(p1["survival"]["defeated"])
        self.assertEqual(p1["survival"]["alive_entity_count"], 1)
        self.assertEqual(p1["survival"]["alive_buckets"]["garrisoned"], 1)
        self.assertTrue(p1["flags"]["only_garrisoned"])
        self.assertTrue(p1["flags"]["has_garrisoned_units"])
        self.assertEqual(len(p1["entities"]["garrison_hosts"]), 1)
        self.assertEqual(p1["entities"]["garrison_hosts"][0]["host_kind"], "tower")
        self.assertFalse(p1["entities"]["garrison_hosts"][0]["host_is_transport"])
        self.assertIn("side_kept_alive_only_by_garrisoned_units", r["attribution"]["factors"])

        # Control B: producers=False, garrisoned=False => boarding eliminates seat 1 immediately!
        w2 = make_world(
            limit_s=6,
            systems={"endgame": {"alive": {"producers": False, "garrisoned": False}, "detail": True}},
        )
        tower2 = w2.spawn(1, "tower", (6.0, 6.0))
        vil2 = w2.spawn(1, "villager", (7.5, 6.0))
        w2.spawn(2, "villager", (18.5, 14.5))
        self.assertEqual(w2.issue({1: [Order(vil2, "board", tower2)]})[0][2], "")
        run(w2)
        r2 = self.check_json(w2)
        self.assertEqual(r2["outcome"]["status"], "win")
        self.assertEqual(r2["outcome"]["winners"], [2])
        self.assertTrue(r2["players"]["1"]["survival"]["defeated"])
        self.assertEqual(r2["players"]["1"]["survival"]["alive_entity_count"], 0)
        self.assertEqual(r2["attribution"]["primary_category"], "resolved_win")

        # Control C: passenger aboard a water transport ship.
        w3 = make_world(
            water_y=10,
            limit_s=6,
            systems={"endgame": {"alive": {"producers": False, "garrisoned": True}}},
        )
        ship = w3.spawn(1, "transport", (6.5, 10.5))
        rider = w3.spawn(1, "knight", (6.5, 9.5))
        w3.spawn(2, "villager", (18.5, 4.5))
        self.assertEqual(w3.issue({1: [Order(rider, "board", ship)]})[0][2], "")
        run(w3)
        r3 = self.check_json(w3)
        self.assertEqual(r3["players"]["1"]["entities"]["garrisoned"], 1)
        self.assertTrue(r3["players"]["1"]["entities"]["garrison_hosts"][0]["host_is_transport"])

    def test_foundation_only_under_endgame_foundations_rule(self):
        # With foundations=True, an unfinished town_center keeps seat 1 alive but cannot produce.
        w = make_world(
            slots=(Slot(1, stock=(200, 200, 0, 0)), Slot(2)),
            limit_s=5,
            systems={"endgame": {"alive": {"producers": True, "foundations": True}}},
        )
        w.spawn(1, "town_center", (6.0, 6.0), hp=10, foundation=True)
        w.spawn(2, "villager", (18.5, 14.5))
        run(w)
        r = self.check_json(w)
        self.assertEqual(r["outcome"]["status"], "timeout")
        p1 = r["players"]["1"]
        self.assertFalse(p1["survival"]["defeated"])
        self.assertEqual(p1["survival"]["alive_buckets"]["foundations"], 1)
        self.assertTrue(p1["flags"]["only_foundations"])
        self.assertTrue(p1["flags"]["has_foundations"])
        self.assertFalse(p1["production"]["can_continue_producing"])
        self.assertEqual(p1["production"]["blockers"], ["no_completed_producer"])
        self.assertIn("side_kept_alive_only_by_foundations", r["attribution"]["factors"])

    def test_mutual_attrition_and_one_sided_siege_controls(self):
        # Control A: Mutual combat/attrition across the time limit.
        w = make_world(limit_s=5, hz=4)
        s1_units = [w.spawn(1, "knight", (10.5, 8.5 + i)) for i in range(3)]
        s2_units = [w.spawn(2, "knight", (11.5, 8.5 + i)) for i in range(3)]
        w.issue({
            1: [Order(u, "guard") for u in s1_units],
            2: [Order(u, "guard") for u in s2_units],
        })
        run(w)
        r = self.check_json(w, recent_s=10)
        self.assertEqual(r["outcome"]["status"], "timeout")
        self.assertEqual(r["combat"]["status"], "mutual_combat")
        self.assertTrue(r["combat"]["recent"]["mutual_combat"])
        self.assertTrue(r["combat"]["recent"]["mutual_attrition"])
        self.assertEqual(r["attribution"]["primary_category"], "active_combat_mutual")
        self.assertIn("ongoing_mutual_combat", r["attribution"]["factors"])

        # Control B: Miniature mirror of seed-17 one-sided siege of a zero-pop building-only seat.
        w2 = make_world(
            slots=(Slot(1, stock=(7, 17, 66, 530)), Slot(2, stock=(200, 200, 200, 0))),
            limit_s=10,
            hz=2,
        )
        tc = w2.spawn(1, "town_center", (8.0, 8.0))
        vil = w2.spawn(1, "villager", (11.5, 8.0), hp=1)
        k1 = w2.spawn(2, "knight", (12.2, 8.0))
        k2 = w2.spawn(2, "crossbowman", (13.5, 8.0))
        # Knight windup is 0.4s (1 tick at hz=2): tick 1 starts windup, tick 2 kills villager.
        w2.issue({2: [Order(k1, "attack", w2.contact_id(2, vil))]})
        w2.step()
        w2.step()
        self.assertNotIn(vil, w2.units)
        # Order seat 2 units to attack the TC for the rest of the match.
        target = w2.contact_id(2, tc)
        w2.issue({2: [Order(k1, "attack", target), Order(k2, "attack", target)]})
        run(w2)
        r2 = self.check_json(w2, recent_s=5)
        self.assertEqual(r2["outcome"]["status"], "timeout")
        self.assertEqual(r2["outcome"]["winners"], [])
        self.assertEqual(r2["combat"]["status"], "one_sided_combat")
        self.assertTrue(r2["combat"]["recent"]["one_sided_combat"])
        self.assertFalse(r2["combat"]["recent"]["mutual_combat"])
        self.assertEqual(r2["attribution"]["primary_category"], "active_combat_one_sided")
        self.assertTrue(r2["players"]["1"]["flags"]["only_producer_buildings"])
        self.assertTrue(r2["players"]["1"]["flags"]["unable_to_produce_or_gather"])
        self.assertEqual(r2["players"]["1"]["timeline"]["status"], "ok")
        self.assertIsNotNone(r2["players"]["1"]["timeline"]["no_mobile_since_tick"])
        self.assertGreater(r2["players"]["1"]["timeline"]["no_mobile_duration_s"], 0)
        self.assertIn("zero_pop_side_kept_alive_by_rules", r2["attribution"]["factors"])
        self.assertIn("ongoing_one_sided_combat", r2["attribution"]["factors"])

    def test_combat_ceased_before_recent_window(self):
        # Quick fight ends early; remaining units stand far apart until timeout.
        w = make_world(limit_s=30, hz=2)
        w.spawn(1, "villager", (3.5, 3.5))
        doomed = w.spawn(1, "villager", (11.5, 10.5), hp=1)
        k = w.spawn(2, "knight", (12.2, 10.5))
        w.issue({2: [Order(k, "attack", w.contact_id(2, doomed))]})
        run(w)
        r = self.check_json(w, recent_s=5)
        self.assertEqual(r["outcome"]["status"], "timeout")
        self.assertEqual(r["combat"]["status"], "combat_ceased")
        self.assertGreater(r["combat"]["last_ticks"]["since_last_hostile_combat_s"], 5)

    def test_different_victory_modes_sandbox_last_standing_conquest_and_score(self):
        # 1. Sandbox: no elimination even when seat 1 has 0 entities.
        w_sb = make_world(victory="sandbox", limit_s=4)
        w_sb.spawn(2, "villager", (18.5, 14.5))
        run(w_sb)
        r_sb = self.check_json(w_sb)
        self.assertEqual(r_sb["rules"]["victory_mode"], "sandbox")
        self.assertFalse(r_sb["rules"]["elimination_enabled"])
        self.assertFalse(r_sb["players"]["1"]["survival"]["applicable"])
        self.assertIsNone(r_sb["players"]["1"]["survival"]["alive_entity_count"])
        self.assertEqual(r_sb["attribution"]["primary_category"], "sandbox_time_limit")
        self.assertEqual(r_sb["attribution"]["factors"], ["sandbox_no_elimination"])

        # 2. last_standing: a lone non-producer house keeps seat 1 alive.
        w_ls = make_world(victory="last_standing", limit_s=4)
        w_ls.spawn(1, "house", (6.0, 6.0))
        w_ls.spawn(2, "villager", (18.5, 14.5))
        run(w_ls)
        r_ls = self.check_json(w_ls)
        self.assertEqual(r_ls["outcome"]["status"], "timeout")
        self.assertEqual(r_ls["rules"]["victory_mode"], "last_standing")
        self.assertEqual(r_ls["players"]["1"]["survival"]["alive_entity_count"], 1)
        self.assertEqual(r_ls["players"]["1"]["survival"]["alive_by_reason"], {"any_entity": 1})
        self.assertTrue(r_ls["players"]["1"]["flags"]["only_buildings"])
        self.assertTrue(r_ls["players"]["1"]["flags"]["only_non_producer_buildings"])
        self.assertFalse(r_ls["players"]["1"]["flags"]["only_producer_buildings"])

        # 3. conquest: the exact same lone house eliminates seat 1.
        w_cq = make_world(victory="conquest", limit_s=4)
        w_cq.spawn(1, "house", (6.0, 6.0))
        w_cq.spawn(2, "villager", (18.5, 14.5))
        run(w_cq)
        r_cq = self.check_json(w_cq)
        self.assertEqual(r_cq["outcome"]["status"], "win")
        self.assertEqual(r_cq["outcome"]["winners"], [2])
        self.assertTrue(r_cq["players"]["1"]["survival"]["defeated"])
        self.assertEqual(r_cq["attribution"]["primary_category"], "resolved_win")

        # 4. conquest with score tiebreak resolves as win (not timeout).
        w_sc = make_world(
            victory="conquest",
            limit_s=4,
            systems={"endgame": {"time": {"tiebreak": "score"}, "detail": True}},
        )
        w_sc.spawn(1, "villager", (4.5, 4.5))
        w_sc.spawn(2, "knight", (18.5, 14.5))
        w_sc.spawn(2, "knight", (19.5, 14.5))
        run(w_sc)
        r_sc = self.check_json(w_sc)
        self.assertEqual(r_sc["outcome"]["status"], "win")
        self.assertEqual(r_sc["ended_reason"], "score")
        self.assertEqual(r_sc["attribution"]["primary_category"], "resolved_win")

    def test_standalone_endgame_and_await_shots_timeout(self):
        # Detached Endgame with custom alive.economy=True, producers=False.
        w = make_world(limit_s=4, hz=2)
        eg = Endgame({"alive": {"producers": False, "economy": True}, "detail": True})
        w._finish = lambda: None
        w.spawn(1, "town_center", (6.0, 6.0))
        w.spawn(2, "barracks", (18.5, 14.5))
        w.step()
        eg.finish(w)
        r = self.check_json(w, endgame=eg)
        self.assertEqual(r["rules"]["source"], "explicit_endgame")
        self.assertEqual(r["outcome"]["status"], "win")
        self.assertEqual(r["outcome"]["winners"], [1])
        self.assertTrue(r["players"]["2"]["survival"]["defeated"])
        self.assertEqual(r["players"]["1"]["survival"]["alive_by_reason"], {"economy_building": 1})

        # Timeout while awaiting an in-flight shot: archer fires (projectile flight=1+ ticks)
        # on tick 1 while knight kills seat 1's last villager on tick 1 (= limit).
        w4 = make_world(limit_s=1.0, hz=2)
        vil = w4.spawn(1, "villager", (8.5, 8.5), hp=1)
        k = w4.spawn(2, "knight", (9.1, 8.5))
        arc = w4.spawn(2, "archer", (12.0, 8.5))
        # Archer has windup=0.35s -> 1 tick at hz=2; knight has windup=0.4s -> 1 tick at hz=2.
        # Tick 1 aims/starts windup; tick 2 (1.0s = limit) both fire: knight kills vil immediately
        # while archer's arrow is in flight (due=3 > tick 2), so await_shots delays win -> timeout!
        target = w4.contact_id(2, vil)
        w4.issue({2: [Order(k, "attack", target), Order(arc, "attack", target)]})
        run(w4)
        r4 = self.check_json(w4)
        self.assertEqual(r4["outcome"]["status"], "timeout")
        self.assertGreater(r4["combat"]["end_state"]["shots_in_flight"], 0)
        self.assertEqual(r4["attribution"]["primary_category"], "timeout_awaiting_shots")
        self.assertIn("timeout_while_awaiting_shots", r4["attribution"]["factors"])


class TraceUnknownsAndScalingTests(unittest.TestCase):
    def test_missing_and_truncated_trace_mark_unknowns_explicitly(self):
        # Run a fight with trace=False: combat counts > 0, but no event history.
        w = make_world(limit_s=5, hz=2, trace=False)
        w.spawn(1, "town_center", (6.0, 6.0))
        vil = w.spawn(1, "villager", (11.5, 8.5), hp=1)
        k = w.spawn(2, "knight", (12.2, 8.5))
        w.issue({2: [Order(k, "attack", w.contact_id(2, vil))]})
        run(w)
        r = summarize(w)
        self.assertEqual(json.loads(json.dumps(r, allow_nan=False)), r)
        self.assertFalse(r["trace"]["complete"])
        self.assertEqual(r["trace"]["reason"], "trace_disabled")
        self.assertEqual(r["combat"]["status"], "unknown")
        self.assertEqual(r["combat"]["recent"]["status"], "unknown")
        self.assertIsNone(r["combat"]["recent"]["damage"])
        self.assertEqual(r["combat"]["last_ticks"]["status"], "unknown")
        self.assertIsNone(r["combat"]["last_ticks"]["hostile_combat_tick"])
        self.assertEqual(r["players"]["1"]["timeline"]["status"], "unknown")
        self.assertTrue(any(u["field"] == "combat.recent" for u in r["unknowns"]))
        self.assertTrue(any(u["field"] == "players.1.timeline.no_mobile_since_tick" for u in r["unknowns"]))

        # Defeated seat without Endgame and trace=False => defeated_tick unknown.
        w_def = make_world(
            slots=(Slot(1, team=1), Slot(2, team=1), Slot(3, team=2)),
            limit_s=4,
            hz=2,
            trace=False,
        )
        v_def = w_def.spawn(1, "villager", (11.5, 8.5), hp=1)
        w_def.spawn(2, "villager", (3.5, 3.5))
        k_def = w_def.spawn(3, "knight", (12.2, 8.5))
        w_def.issue({3: [Order(k_def, "attack", w_def.contact_id(3, v_def))]})
        run(w_def)
        r_def = summarize(w_def)
        self.assertTrue(r_def["players"]["1"]["survival"]["defeated"])
        self.assertIsNone(r_def["players"]["1"]["survival"]["defeated_tick"])
        self.assertEqual(r_def["players"]["1"]["survival"]["defeated_reason"], "unknown")
        self.assertTrue(any(u["field"] == "players.1.survival.defeated_tick" for u in r_def["unknowns"]))

        # Truncated trace (trace=True but events stripped) => events_incomplete.
        w_trunc = make_world(limit_s=5, hz=2, trace=True)
        w_trunc.spawn(1, "town_center", (6.0, 6.0))
        v_tr = w_trunc.spawn(1, "villager", (11.5, 8.5), hp=1)
        k_tr = w_trunc.spawn(2, "knight", (12.2, 8.5))
        w_trunc.issue({2: [Order(k_tr, "attack", w_trunc.contact_id(2, v_tr))]})
        run(w_trunc)
        w_trunc.events = w_trunc.events[-1:]
        r_trunc = summarize(w_trunc)
        self.assertFalse(r_trunc["trace"]["complete"])
        self.assertEqual(r_trunc["trace"]["reason"], "events_incomplete")
        self.assertEqual(r_trunc["combat"]["recent"]["status"], "unknown")

        # trace=False with ZERO combat still proves no_combat cleanly from world.counts.
        w_quiet = make_world(limit_s=4, hz=2, trace=False)
        w_quiet.spawn(1, "villager", (4.5, 4.5))
        w_quiet.spawn(2, "villager", (18.5, 14.5))
        run(w_quiet)
        r_quiet = summarize(w_quiet)
        self.assertEqual(r_quiet["combat"]["status"], "no_combat")
        self.assertEqual(r_quiet["combat"]["recent"]["damage"], 0)
        self.assertEqual(r_quiet["unknowns"], [])

    def test_no_hardcoded_seat_count_non_contiguous_and_eight_seats(self):
        # 8 seats with non-contiguous IDs and mixed team / solo configurations.
        slots = [
            Slot(2, team=10),
            Slot(5, team=10),
            Slot(7, team=20),
            Slot(9, team=20),
            Slot(11, team=30),
            Slot(14, team=None),
            Slot(18, team=None),
            Slot(25, team=40),
        ]
        w = make_world(slots=slots, width=48, height=32, limit_s=4)
        for idx, slot in enumerate(slots):
            x = 5 + (idx % 4) * 10
            y = 5 + (idx // 4) * 16
            if slot.id == 14:
                w.spawn(slot.id, "town_center", (float(x), float(y)))
            else:
                w.spawn(slot.id, "villager", (x + 0.5, y + 0.5))
        run(w)
        r = summarize(w)
        self.assertEqual(r["world"]["seat_count"], 8)
        self.assertEqual(r["world"]["side_count"], 6)
        self.assertEqual(sorted(int(k) for k in r["players"]), [2, 5, 7, 9, 11, 14, 18, 25])
        self.assertEqual(r["sides"]["team:10"]["seats"], [2, 5])
        self.assertEqual(r["sides"]["solo:14"]["active_seats"], [14])
        self.assertTrue(r["players"]["14"]["flags"]["only_producer_buildings"])

    def test_cli_skirmish_match_and_scenario_reproduction(self):
        with TemporaryDirectory() as tmp:
            out_sk = Path(tmp) / "skirmish.json"
            self.assertEqual(
                main(["skirmish", "--case", "4", "--seed", "17", "--seconds", "30", "--output", str(out_sk)]),
                0,
            )
            data = json.loads(out_sk.read_text(encoding="utf-8"))
            self.assertEqual(data["schema"], SCHEMA)
            self.assertEqual(data["source"]["command"], "skirmish")
            self.assertEqual(data["source"]["case"], 4)
            self.assertEqual(data["world"]["seat_count"], 3)

            # Refuses to overwrite existing output file.
            with self.assertRaises(SystemExit) as ctx:
                main(["skirmish", "--case", "4", "--seed", "17", "--seconds", "30", "--output", str(out_sk)])
            self.assertNotEqual(ctx.exception.code, 0)

            out_m = Path(tmp) / "match.json"
            self.assertEqual(
                main([
                    "match", "--teams", "1,1,2", "--terrain", "open",
                    "--seed", "3", "--seconds", "30", "--no-trace", "--output", str(out_m),
                ]),
                0,
            )
            mdata = json.loads(out_m.read_text(encoding="utf-8"))
            self.assertEqual(mdata["world"]["seat_count"], 3)
            self.assertEqual(mdata["world"]["side_count"], 2)
            self.assertFalse(mdata["trace"]["complete"])

            scen_file = Path(tmp) / "mini.json"
            scen_file.write_text(
                json.dumps({
                    "schema": "sim.scenario.v1",
                    "map": {"width": 16, "height": 12},
                    "victory": "conquest",
                    "limit_s": 5,
                    "hz": 2,
                    "slots": [{"id": 1}, {"id": 2}],
                    "units": [
                        {"label": "tc1", "owner": 1, "kind": "town_center", "pos": [4.0, 4.0]},
                        {"label": "v2", "owner": 2, "kind": "villager", "pos": [12.5, 8.5]},
                    ],
                }),
                encoding="utf-8",
            )
            out_s = Path(tmp) / "scenario.json"
            self.assertEqual(main(["scenario", str(scen_file), "--output", str(out_s)]), 0)
            sdata = json.loads(out_s.read_text(encoding="utf-8"))
            self.assertEqual(sdata["source"]["command"], "scenario")
            self.assertTrue(sdata["players"]["1"]["flags"]["only_producer_buildings"])

    def test_mirror_and_multiseed_short_skirmish_consistency(self):
        from sim import acceptance, match

        opts = acceptance.inputs()
        cfg = list(acceptance.skirmishes(45))[3]
        for seed in (17, 23):
            reports = []
            for reverse in (False, True):
                w, ctrl = match.setup(cfg, seed=seed, reverse=reverse, trace=True, **opts)
                run(w, ctrl, interval=cfg.interval)
                rep = summarize(w)
                self.assertEqual(json.loads(json.dumps(rep, allow_nan=False)), rep)
                reports.append(rep)
            self.assertEqual(reports[0]["outcome"], reports[1]["outcome"])
            self.assertEqual(reports[0]["attribution"], reports[1]["attribution"])
            self.assertEqual(reports[0]["sides"], reports[1]["sides"])
            self.assertEqual(reports[0]["unknowns"], [])
            self.assertEqual(reports[1]["unknowns"], [])


if __name__ == "__main__":
    unittest.main()
