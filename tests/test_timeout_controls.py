"""Regression controls for production blocking, multi-party combat edges,
last_standing survival vs capacity, trace unknowns, and recent-window boundaries.
"""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import unittest

from sim import Order, Rules, Slot, World
from sim.dropoff import adjacent_berths
from sim.map import Grid
from sim.run import run
from sim.timeout_report import SCHEMA, summarize

BASE_RULES_DATA = json.loads(
    (Path(__file__).resolve().parent.parent / "reference.json").read_text(encoding="utf-8")
)
RULES = Rules.from_dict(BASE_RULES_DATA)


def make_rules(*, extra_types=None, type_overrides=None) -> Rules:
    data = deepcopy(BASE_RULES_DATA)
    for name, spec in (extra_types or {}).items():
        data["types"][name] = spec
    for name, patch in (type_overrides or {}).items():
        data["types"][name].update(patch)
    return Rules.from_dict(data)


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


class _ControlBase(unittest.TestCase):
    def audit(self, world: World, *, endgame=None, recent_s: float = 60.0) -> dict:
        before_dirty = world._dirty
        before_checksum = world.checksum()
        world._dirty = before_dirty
        report = summarize(world, endgame=endgame, recent_s=recent_s)
        self.assertEqual(world._dirty, before_dirty)
        self.assertEqual(world.checksum(), before_checksum)
        self.assertEqual(report["schema"], SCHEMA)
        self.assertEqual(json.loads(json.dumps(report, allow_nan=False)), report)
        self.assertEqual(report["outcome"], world.outcome)
        if world.outcome["status"] == "timeout":
            self.assertEqual(report["outcome"]["winners"], [])
        return report


class ProductionHeadBlockingAndDeliveryTests(_ControlBase):
    def test_spawn_blocked_head_propagates_to_second_queued_villager(self):
        # Exact empirical reproduction: seat 1 has 100 food, limit_s=30, TC at (6,6),
        # two normal train villager orders (50 food each -> 0 food left), and opponent
        # villagers occupying every cell of grid.around((6.,6.), 4.5, "land", set(), 1).
        w = make_world(
            slots=(Slot(1, stock=(100, 0, 0, 0)), Slot(2)),
            limit_s=30,
            hz=2,
        )
        tc = w.spawn(1, "town_center", (6.0, 6.0))
        w.spawn(2, "villager", (20.5, 16.5))
        self.assertEqual(w.issue({1: [Order(tc, "train", item="villager")]})[0][2], "")
        self.assertEqual(w.issue({1: [Order(tc, "train", item="villager")]})[0][2], "")
        for pt in w.grid.around((6.0, 6.0), 4.5, "land", set(), 1):
            w.spawn(2, "villager", pt)
        run(w)

        queue = w.units[tc].queue
        self.assertEqual(len(queue), 2)
        self.assertEqual(queue[0].ticks, 0)
        self.assertGreater(queue[1].ticks, 0)

        r = self.audit(w)
        p1 = r["players"]["1"]
        prod = p1["production"]
        self.assertEqual(prod["stock"]["total"], 0)
        self.assertEqual(prod["queued_unit_count"], 2)
        self.assertEqual(prod["queued_units_unblocked"], 0)
        self.assertEqual(prod["queued_units_spawn_blocked"], 2)
        self.assertEqual(prod["queued_units_head_blocked"], 1)
        self.assertIsNone(prod["ticks_to_next_queued_unit"])
        self.assertFalse(prod["can_queue_any_unit"])
        self.assertFalse(prod["can_deliver_queued_unit"])
        self.assertFalse(prod["can_deliver_new_unit"])
        self.assertFalse(prod["can_deliver_any_unit"])
        self.assertFalse(prod["can_continue_producing"])
        self.assertEqual(prod["blockers"], ["insufficient_stock"])
        self.assertEqual(prod["delivery_blockers"], ["spawn_blocked", "queue_head_blocked"])
        self.assertFalse(prod["queued_units"][0]["blocked_by_head"])
        self.assertTrue(prod["queued_units"][0]["spawn_blocked"])
        self.assertFalse(prod["queued_units"][0]["deliverable"])
        self.assertIsNone(prod["queued_units"][0]["eta_ticks"])
        self.assertTrue(prod["queued_units"][1]["blocked_by_head"])
        self.assertTrue(prod["queued_units"][1]["spawn_blocked"])
        self.assertFalse(prod["queued_units"][1]["deliverable"])
        self.assertIsNone(prod["queued_units"][1]["eta_ticks"])
        self.assertTrue(p1["flags"]["unable_to_produce_or_gather"])
        self.assertEqual(r["attribution"]["primary_category"], "stalled_no_production")
        self.assertIn("production_queue_blocked", r["attribution"]["factors"])
        self.assertNotIn("production_queue_active", r["attribution"]["factors"])

    def test_blocked_head_blocks_following_tech_and_second_tc_provides_valid_eta(self):
        # Control A: spawn-blocked villager at head also blocks a queued tech behind it.
        w = make_world(
            slots=(Slot(1, stock=(550, 0, 0, 0)), Slot(2)),
            limit_s=30,
            hz=2,
        )
        tc = w.spawn(1, "town_center", (6.0, 6.0))
        w.spawn(1, "mill", (15.0, 4.0))
        w.spawn(1, "lumber_camp", (15.0, 8.0))
        w.spawn(2, "villager", (20.5, 16.5))
        self.assertEqual(w.issue({1: [Order(tc, "train", item="villager")]})[0][2], "")
        self.assertEqual(w.issue({1: [Order(tc, "research", item="feudal")]})[0][2], "")
        for pt in w.grid.around((6.0, 6.0), 4.5, "land", set(), 1):
            w.spawn(2, "villager", pt)
        run(w)
        r = self.audit(w)
        prod = r["players"]["1"]["production"]
        self.assertEqual(prod["queued_tech_count"], 1)
        self.assertEqual(prod["queued_techs_unblocked"], 0)
        self.assertTrue(prod["queued_techs"][0]["blocked_by_head"])
        self.assertIsNone(prod["ticks_to_next_queued_unit"])
        self.assertEqual(r["attribution"]["primary_category"], "stalled_no_production")

        # Control B: TC1 blocked at ticks=0, TC2 has an unblocked villager with ticks>0 =>
        # ETA comes from TC2 (not 0 from blocked TC1).
        w2 = make_world(
            slots=(Slot(1, stock=(100, 0, 0, 0)), Slot(2)),
            width=32,
            height=20,
            limit_s=26,
            hz=2,
        )
        tc1 = w2.spawn(1, "town_center", (6.0, 6.0))
        tc2 = w2.spawn(1, "town_center", (24.0, 6.0))
        w2.spawn(2, "villager", (28.5, 16.5))
        self.assertEqual(w2.issue({1: [Order(tc1, "train", item="villager")]})[0][2], "")
        for pt in w2.grid.around((6.0, 6.0), 4.5, "land", set(), 1):
            w2.spawn(2, "villager", pt)
        for _ in range(10):
            w2.step()
        self.assertEqual(w2.issue({1: [Order(tc2, "train", item="villager")]})[0][2], "")
        run(w2)
        self.assertEqual(w2.units[tc1].queue[0].ticks, 0)
        expected_eta = w2.units[tc2].queue[0].ticks
        self.assertGreater(expected_eta, 0)
        r2 = self.audit(w2)
        prod2 = r2["players"]["1"]["production"]
        self.assertEqual(prod2["queued_unit_count"], 2)
        self.assertEqual(prod2["queued_units_unblocked"], 1)
        self.assertEqual(prod2["ticks_to_next_queued_unit"], expected_eta)
        self.assertTrue(prod2["can_deliver_queued_unit"])
        self.assertTrue(prod2["can_continue_producing"])

    def test_distinguishes_queueable_vs_deliverable_for_land_tc_and_water_dock(self):
        # 1. Land TC surrounded with spare food: queueable=True, deliverable=False!
        w_land = make_world(
            slots=(Slot(1, stock=(100, 0, 0, 0)), Slot(2)),
            limit_s=4,
            hz=2,
        )
        tc = w_land.spawn(1, "town_center", (6.0, 6.0))
        w_land.spawn(2, "villager", (20.5, 16.5))
        for pt in w_land.grid.around((6.0, 6.0), 4.5, "land", set(), 1):
            w_land.spawn(2, "villager", pt)
        # Prove economy._queue accepts training while economy.produce cannot deliver it.
        fork = w_land.fork()
        fork.limit = fork.ticks(30)
        self.assertEqual(fork.issue({1: [Order(tc, "train", item="villager")]})[0][2], "")
        run(fork)
        self.assertEqual(fork.produced[1, "villager"], 0)
        self.assertEqual(fork.units[tc].queue[0].ticks, 0)

        run(w_land)
        r_land = self.audit(w_land)
        prod = r_land["players"]["1"]["production"]
        self.assertEqual(prod["queueable_units_now"], ["villager"])
        self.assertTrue(prod["can_queue_any_unit"])
        self.assertEqual(prod["deliverable_units_now"], [])
        self.assertFalse(prod["can_deliver_new_unit"])
        self.assertFalse(prod["can_deliver_any_unit"])
        self.assertFalse(prod["can_continue_producing"])
        self.assertEqual(prod["blockers"], [])
        self.assertEqual(prod["delivery_blockers"], ["spawn_blocked"])

        # 2. Water dock: only cardinal adjacent_berths can receive water spawns (even when
        # diagonal water cells inside radius 4.0 remain open).
        w_dock = make_world(
            slots=(Slot(1, stock=(0, 300, 100, 0), age=2), Slot(2)),
            width=24,
            height=20,
            water_y=10,
            limit_s=45,
            hz=2,
        )
        dock = w_dock.spawn(1, "dock", (6.5, 11.5))
        w_dock.spawn(1, "house", (6.0, 4.0))
        w_dock.spawn(2, "villager", (20.5, 4.5))
        dock_unit = w_dock.units[dock]
        berths = sorted(adjacent_berths(w_dock.grid, dock_unit, w_dock.spec(dock_unit), "water"))
        self.assertTrue(berths)
        # Queue two fishing ships (cost 75 wood each -> 150 wood left, free slots left).
        self.assertEqual(w_dock.issue({1: [Order(dock, "train", item="fishing_ship")]})[0][2], "")
        self.assertEqual(w_dock.issue({1: [Order(dock, "train", item="fishing_ship")]})[0][2], "")

        # Positive control before blocking all berths: leave 1 berth open -> deliverable!
        w_open = w_dock.fork()
        for bx, by in berths[:-1]:
            w_open.spawn(2, "galley", (bx + 0.5, by + 0.5))
        w_open.limit = w_open.ticks(4)
        run(w_open)
        r_open = self.audit(w_open)
        p_open = r_open["players"]["1"]["production"]
        self.assertEqual(p_open["queued_units_unblocked"], 2)
        self.assertIn("fishing_ship", p_open["deliverable_units_now"])
        self.assertTrue(p_open["can_deliver_any_unit"])
        self.assertTrue(p_open["can_continue_producing"])

        # Block every adjacent berth with enemy galleys (diagonal open water stays empty!).
        for bx, by in berths:
            w_dock.spawn(2, "galley", (bx + 0.5, by + 0.5))
        run(w_dock)
        self.assertEqual(w_dock.produced[1, "fishing_ship"], 0)
        self.assertEqual(w_dock.units[dock].queue[0].ticks, 0)
        r_dock = self.audit(w_dock)
        p_dock = r_dock["players"]["1"]["production"]
        self.assertIn("fishing_ship", p_dock["queueable_units_now"])
        self.assertTrue(p_dock["can_queue_any_unit"])
        self.assertEqual(p_dock["deliverable_units_now"], [])
        self.assertFalse(p_dock["can_deliver_new_unit"])
        self.assertFalse(p_dock["can_deliver_queued_unit"])
        self.assertFalse(p_dock["can_deliver_any_unit"])
        self.assertFalse(p_dock["can_continue_producing"])
        self.assertEqual(p_dock["queued_units_unblocked"], 0)
        self.assertEqual(p_dock["queued_units_spawn_blocked"], 2)
        self.assertEqual(p_dock["queued_units_head_blocked"], 1)
        self.assertIsNone(p_dock["ticks_to_next_queued_unit"])
        self.assertEqual(p_dock["delivery_blockers"], ["spawn_blocked", "queue_head_blocked"])

    def test_over_pop_limit_aligns_with_economy_for_zero_pop_units_and_queue(self):
        courier_spec = deepcopy(BASE_RULES_DATA["types"]["villager"])
        courier_spec.update({
            "pop": 0,
            "cost": [10, 0, 0, 0],
            "seconds": 2,
            "gathers": [],
        })
        custom_rules = make_rules(extra_types={"courier": courier_spec})

        # Case A: existing pop (6) > pop_limit (5) after house is destroyed.
        # economy._queue accepts 0-pop courier, but economy.produce blocks delivery (6 + 0 > 5)!
        w = make_world(
            slots=(Slot(1, stock=(100, 0, 0, 0)), Slot(2)),
            limit_s=6,
            hz=2,
            rules=custom_rules,
        )
        tc = w.spawn(1, "town_center", (6.0, 6.0))
        house = w.spawn(1, "house", (14.0, 6.0), hp=1)
        for i in range(6):
            w.spawn(1, "villager", (3.5 + i * 0.6, 12.5))
        k = w.spawn(2, "knight", (15.5, 6.0))
        w.step({2: [Order(k, "attack", w.contact_id(2, house))]})
        w.step()
        self.assertNotIn(house, w.units)
        self.assertEqual(w.players[1].pop, 6)
        self.assertEqual(w.players[1].limit, 5)

        # Fork A1: do not queue courier -> queueable=True, deliverable=False!
        w_noq = w.fork()
        run(w_noq)
        r_noq = self.audit(w_noq)
        prod_noq = r_noq["players"]["1"]["production"]
        self.assertEqual(prod_noq["queueable_units_now"], ["courier"])
        self.assertTrue(prod_noq["can_queue_any_unit"])
        self.assertEqual(prod_noq["deliverable_units_now"], [])
        self.assertFalse(prod_noq["can_deliver_new_unit"])
        self.assertFalse(prod_noq["can_deliver_any_unit"])
        self.assertFalse(prod_noq["can_continue_producing"])
        self.assertEqual(prod_noq["delivery_blockers"], ["population_cap"])

        # Fork A2: actually queue courier -> economy._queue succeeds, economy.produce stalls at ticks=0!
        self.assertEqual(w.issue({1: [Order(tc, "train", item="courier")]})[0][2], "")
        run(w)
        self.assertEqual(w.produced[1, "courier"], 0)
        self.assertEqual(w.units[tc].queue[0].ticks, 0)
        r_q = self.audit(w)
        prod_q = r_q["players"]["1"]["production"]
        self.assertEqual(prod_q["queued_unit_count"], 1)
        self.assertEqual(prod_q["queued_units_pop_blocked"], 1)
        self.assertEqual(prod_q["queued_units_unblocked"], 0)
        self.assertTrue(prod_q["queued_units"][0]["pop_blocked"])
        self.assertFalse(prod_q["queued_units"][0]["deliverable"])
        self.assertIsNone(prod_q["ticks_to_next_queued_unit"])
        self.assertFalse(prod_q["can_continue_producing"])

        # Case B: pop (5) == pop_limit (5) -> 0-pop courier IS both queueable and deliverable!
        w_eq = make_world(
            slots=(Slot(1, stock=(100, 0, 0, 0)), Slot(2)),
            limit_s=4,
            hz=2,
            rules=custom_rules,
        )
        tc_eq = w_eq.spawn(1, "town_center", (6.0, 6.0))
        for i in range(5):
            w_eq.spawn(1, "villager", (3.5 + i * 0.6, 12.5))
        w_eq.spawn(2, "villager", (20.5, 16.5))
        w_eq_spawn = w_eq.fork()
        self.assertEqual(w_eq_spawn.issue({1: [Order(tc_eq, "train", item="courier")]})[0][2], "")
        run(w_eq_spawn)
        self.assertEqual(w_eq_spawn.produced[1, "courier"], 1)

        run(w_eq)
        r_eq = self.audit(w_eq)
        prod_eq = r_eq["players"]["1"]["production"]
        self.assertEqual(prod_eq["queueable_units_now"], ["courier"])
        self.assertEqual(prod_eq["deliverable_units_now"], ["courier"])
        self.assertTrue(prod_eq["can_deliver_new_unit"])
        self.assertTrue(prod_eq["can_continue_producing"])

        # Case C: cumulative pop in same building queue (pop=4, limit=5, 2 villagers queued).
        w_cum = make_world(
            slots=(Slot(1, stock=(100, 0, 0, 0)), Slot(2)),
            limit_s=4,
            hz=2,
        )
        tc_c = w_cum.spawn(1, "town_center", (6.0, 6.0))
        house_c = w_cum.spawn(1, "house", (14.0, 6.0), hp=1)
        for i in range(4):
            w_cum.spawn(1, "villager", (3.5 + i * 0.6, 12.5))
        k_c = w_cum.spawn(2, "knight", (15.5, 6.0))
        self.assertEqual(w_cum.issue({1: [Order(tc_c, "train", item="villager")]})[0][2], "")
        self.assertEqual(w_cum.issue({1: [Order(tc_c, "train", item="villager")]})[0][2], "")
        w_cum.step({2: [Order(k_c, "attack", w_cum.contact_id(2, house_c))]})
        run(w_cum)
        r_cum = self.audit(w_cum)
        prod_cum = r_cum["players"]["1"]["production"]
        self.assertEqual(prod_cum["pop"], 4)
        self.assertEqual(prod_cum["pop_limit"], 5)
        self.assertEqual(prod_cum["queued_unit_count"], 2)
        self.assertEqual(prod_cum["queued_units_unblocked"], 1)
        self.assertEqual(prod_cum["queued_units_pop_blocked"], 1)
        self.assertTrue(prod_cum["queued_units"][0]["deliverable"])
        self.assertFalse(prod_cum["queued_units"][1]["deliverable"])
        self.assertTrue(prod_cum["queued_units"][1]["pop_blocked"])
        self.assertEqual(prod_cum["ticks_to_next_queued_unit"], prod_cum["queued_units"][0]["ticks_remaining"])
        self.assertTrue(prod_cum["can_continue_producing"])


class MultiPartyCombatEdgesAndEvidenceTests(_ControlBase):
    def test_two_attackers_on_one_passive_target_is_one_sided_not_mutual(self):
        # Exact empirical reproduction: 3 solos, limit_s=2, knights at (8.5,8.5) and (10.5,8.5)
        # both attacking seat 3's TC at (10.,11.). Only 1->3 and 2->3 occur.
        for ids in ((1, 2, 3), (3, 7, 11)):
            s1, s2, s3 = ids
            w = make_world(
                slots=(Slot(s1), Slot(s2), Slot(s3)),
                limit_s=2,
                hz=2,
            )
            k1 = w.spawn(s1, "knight", (8.5, 8.5))
            k2 = w.spawn(s2, "knight", (10.5, 8.5))
            tc3 = w.spawn(s3, "town_center", (10.0, 11.0))
            replies = w.issue({
                s1: [Order(k1, "attack", w.contact_id(s1, tc3))],
                s2: [Order(k2, "attack", w.contact_id(s2, tc3))],
            })
            self.assertEqual([r[2] for r in replies], ["", ""])
            run(w)

            r = self.audit(w)
            rec = r["combat"]["recent"]
            expected_edges = sorted([[f"solo:{s1}", f"solo:{s3}"], [f"solo:{s2}", f"solo:{s3}"]])
            self.assertEqual(r["combat"]["status"], "one_sided_combat")
            self.assertEqual(r["attribution"]["primary_category"], "active_combat_one_sided")
            self.assertEqual(rec["active_damage_edges"], expected_edges)
            self.assertEqual(rec["active_fire_edges"], expected_edges)
            self.assertEqual(rec["reciprocal_damage_pairs"], [])
            self.assertFalse(rec["has_damage_cycle"])
            self.assertFalse(rec["mutual_combat"])
            self.assertFalse(rec["mutual_attrition"])
            self.assertTrue(rec["one_sided_combat"])
            self.assertIn("ongoing_one_sided_combat", r["attribution"]["factors"])
            self.assertNotIn("ongoing_mutual_combat", r["attribution"]["factors"])

    def test_mutual_duel_cyclic_three_way_melee_and_acyclic_chain(self):
        # 1. Mutual ranged duel (1 <-> 2)
        w_duel = make_world(limit_s=4, hz=2)
        a1 = w_duel.spawn(1, "crossbowman", (8.5, 8.5))
        a2 = w_duel.spawn(2, "crossbowman", (12.5, 8.5))
        w_duel.issue({
            1: [Order(a1, "attack", w_duel.contact_id(1, a2))],
            2: [Order(a2, "attack", w_duel.contact_id(2, a1))],
        })
        run(w_duel)
        r_duel = self.audit(w_duel)
        self.assertEqual(r_duel["combat"]["status"], "mutual_combat")
        self.assertEqual(r_duel["attribution"]["primary_category"], "active_combat_mutual")
        self.assertEqual(r_duel["combat"]["recent"]["reciprocal_damage_pairs"], [["solo:1", "solo:2"]])
        self.assertTrue(r_duel["combat"]["recent"]["has_damage_cycle"])
        self.assertTrue(r_duel["combat"]["recent"]["mutual_combat"])
        self.assertTrue(r_duel["combat"]["recent"]["mutual_attrition"])

        # 2. Cyclic 3-way melee (1 -> 2, 2 -> 3, 3 -> 1): no 2-cycle, but directed 3-cycle!
        w_cyc = make_world(slots=(Slot(1), Slot(2), Slot(3)), width=32, height=28, limit_s=2, hz=2)
        tc1 = w_cyc.spawn(1, "town_center", (6.0, 6.0))
        tc2 = w_cyc.spawn(2, "town_center", (22.0, 6.0))
        tc3 = w_cyc.spawn(3, "town_center", (14.0, 20.0))
        k1 = w_cyc.spawn(1, "knight", (19.5, 6.0))
        k2 = w_cyc.spawn(2, "knight", (14.0, 17.5))
        k3 = w_cyc.spawn(3, "knight", (8.5, 6.0))
        w_cyc.issue({
            1: [Order(k1, "attack", w_cyc.contact_id(1, tc2))],
            2: [Order(k2, "attack", w_cyc.contact_id(2, tc3))],
            3: [Order(k3, "attack", w_cyc.contact_id(3, tc1))],
        })
        run(w_cyc)
        r_cyc = self.audit(w_cyc)
        self.assertEqual(
            r_cyc["combat"]["recent"]["active_damage_edges"],
            [["solo:1", "solo:2"], ["solo:2", "solo:3"], ["solo:3", "solo:1"]],
        )
        self.assertEqual(r_cyc["combat"]["recent"]["reciprocal_damage_pairs"], [])
        self.assertTrue(r_cyc["combat"]["recent"]["has_damage_cycle"])
        self.assertTrue(r_cyc["combat"]["recent"]["mutual_combat"])
        self.assertTrue(r_cyc["combat"]["recent"]["mutual_attrition"])
        self.assertEqual(r_cyc["combat"]["status"], "mutual_combat")
        self.assertEqual(r_cyc["attribution"]["primary_category"], "active_combat_mutual")

        # 3. Acyclic chain (1 -> 2, 2 -> 3; seat 3 never attacks): no cycle -> one_sided_combat.
        w_chain = make_world(slots=(Slot(1), Slot(2), Slot(3)), width=32, height=28, limit_s=2, hz=2)
        tc2_c = w_chain.spawn(2, "town_center", (10.0, 8.0))
        tc3_c = w_chain.spawn(3, "town_center", (22.0, 18.0))
        k1_c = w_chain.spawn(1, "knight", (7.5, 8.0))
        k2_c = w_chain.spawn(2, "knight", (19.5, 18.0))
        w_chain.issue({
            1: [Order(k1_c, "attack", w_chain.contact_id(1, tc2_c))],
            2: [Order(k2_c, "attack", w_chain.contact_id(2, tc3_c))],
        })
        run(w_chain)
        r_chain = self.audit(w_chain)
        self.assertEqual(
            r_chain["combat"]["recent"]["active_damage_edges"],
            [["solo:1", "solo:2"], ["solo:2", "solo:3"]],
        )
        self.assertFalse(r_chain["combat"]["recent"]["has_damage_cycle"])
        self.assertFalse(r_chain["combat"]["recent"]["mutual_combat"])
        self.assertTrue(r_chain["combat"]["recent"]["one_sided_combat"])
        self.assertEqual(r_chain["combat"]["status"], "one_sided_combat")

    def test_attack_intent_and_in_range_guard_never_counted_as_fired(self):
        # 1. Mutual attack orders across the map, never within firing range (trace=True and False).
        for trace in (True, False):
            w = make_world(limit_s=1.0, hz=2, trace=trace)
            k1 = w.spawn(1, "knight", (6.5, 8.5))
            k2 = w.spawn(2, "knight", (12.5, 8.5))
            self.assertEqual(
                [r[2] for r in w.issue({
                    1: [Order(k1, "attack", w.contact_id(1, k2))],
                    2: [Order(k2, "attack", w.contact_id(2, k1))],
                })],
                ["", ""],
            )
            run(w)
            self.assertEqual(w.counts["fire"], 0)
            r = self.audit(w)
            self.assertEqual(r["combat"]["status"], "no_combat")
            self.assertFalse(r["combat"]["recent"]["mutual_combat"])
            self.assertFalse(r["combat"]["recent"]["one_sided_combat"])
            self.assertEqual(r["combat"]["recent"]["active_fire_edges"], [])
            self.assertEqual(r["combat"]["recent"]["active_damage_edges"], [])
            self.assertEqual(r["combat"]["end_state"]["attack_orders_live_enemy"], 2)
            self.assertEqual(
                r["combat"]["end_state"]["attack_intent_edges"],
                [["solo:1", "solo:2"], ["solo:2", "solo:1"]],
            )
            self.assertEqual(r["attribution"]["primary_category"], "active_non_combat")

        # 2. Adjacent knights on guard for 1 tick (windup starts, 0 fires) -> no_combat, not mutual!
        w_guard = make_world(limit_s=0.5, hz=2)
        g1 = w_guard.spawn(1, "knight", (10.0, 10.0))
        g2 = w_guard.spawn(2, "knight", (10.7, 10.0))
        w_guard.spawn(1, "villager", (3.5, 3.5))
        w_guard.spawn(2, "villager", (20.5, 16.5))
        w_guard.issue({1: [Order(g1, "guard")], 2: [Order(g2, "guard")]})
        run(w_guard)
        self.assertEqual(w_guard.counts["fire"], 0)
        r_g = self.audit(w_guard)
        self.assertEqual(r_g["combat"]["status"], "no_combat")
        self.assertEqual(r_g["combat"]["end_state"]["armed_units_in_firing_range"], 2)
        self.assertEqual(r_g["attribution"]["primary_category"], "idle_stalemate")

    def test_no_effective_damage_misses_and_zero_damage_overkill_controls(self):
        # 1. All shots miss (accuracy=0.0): fire > 0, miss > 0, damage == 0, shots_in_flight == 0.
        miss_rules = make_rules(type_overrides={"archer": {"accuracy": 0.0}})
        w_miss = make_world(limit_s=5, hz=2, rules=miss_rules)
        a1 = w_miss.spawn(1, "archer", (8.5, 8.5))
        tc2 = w_miss.spawn(2, "town_center", (12.0, 8.0))
        w_miss.issue({1: [Order(a1, "attack", w_miss.contact_id(1, tc2))]})
        w_miss.step()
        w_miss.step()
        w_miss.issue({1: [Order(a1, "idle")]})
        run(w_miss)
        self.assertGreater(w_miss.counts["fire"], 0)
        self.assertGreater(w_miss.counts["miss"], 0)
        self.assertEqual(w_miss.counts["damage"], 0)
        self.assertEqual(len(w_miss.shots), 0)
        r_miss = self.audit(w_miss)
        self.assertEqual(r_miss["combat"]["status"], "no_effective_damage")
        self.assertEqual(r_miss["combat"]["recent"]["active_fire_edges"], [["solo:1", "solo:2"]])
        self.assertEqual(r_miss["combat"]["recent"]["active_damage_edges"], [])
        self.assertFalse(r_miss["combat"]["recent"]["mutual_combat"])
        self.assertFalse(r_miss["combat"]["recent"]["one_sided_combat"])
        self.assertEqual(r_miss["attribution"]["primary_category"], "combat_no_effective_damage")
        self.assertIn("fire_without_effective_damage", r_miss["attribution"]["factors"])

        # 2. Asymmetric: seat 1 crossbowman deals real damage to seat 2; seat 2 zero-accuracy
        # archer fires back and misses every shot -> one_sided_combat (not mutual!).
        w_asym = make_world(limit_s=5, hz=2, rules=miss_rules)
        c1 = w_asym.spawn(1, "crossbowman", (8.5, 8.5))
        a2 = w_asym.spawn(2, "archer", (12.0, 8.5))
        w_asym.spawn(2, "town_center", (18.0, 14.0))
        w_asym.issue({
            1: [Order(c1, "attack", w_asym.contact_id(1, a2))],
            2: [Order(a2, "attack", w_asym.contact_id(2, c1))],
        })
        w_asym.step()
        w_asym.step()
        w_asym.issue({1: [Order(c1, "idle")], 2: [Order(a2, "idle")]})
        run(w_asym)
        r_asym = self.audit(w_asym)
        self.assertEqual(
            r_asym["combat"]["recent"]["active_fire_edges"],
            [["solo:1", "solo:2"], ["solo:2", "solo:1"]],
        )
        self.assertEqual(r_asym["combat"]["recent"]["active_damage_edges"], [["solo:1", "solo:2"]])
        self.assertEqual(r_asym["combat"]["status"], "one_sided_combat")
        self.assertFalse(r_asym["combat"]["recent"]["mutual_combat"])
        self.assertTrue(r_asym["combat"]["recent"]["one_sided_combat"])

        # 3. Same-tick overkill (actual == 0 on second simultaneous hit): only the effective hit
        # creates a damage edge; the zero-damage hit increments hostile_zero_damage only.
        w_ov = make_world(slots=(Slot(1), Slot(2), Slot(3)), limit_s=2, hz=2)
        k1 = w_ov.spawn(1, "knight", (8.8, 8.5))
        k2 = w_ov.spawn(2, "knight", (10.2, 8.5))
        v3 = w_ov.spawn(3, "villager", (9.5, 8.5), hp=1)
        w_ov.spawn(3, "town_center", (18.0, 14.0))
        w_ov.issue({
            1: [Order(k1, "attack", w_ov.contact_id(1, v3))],
            2: [Order(k2, "attack", w_ov.contact_id(2, v3))],
        })
        run(w_ov)
        dmg_events = [e for e in w_ov.events if e["event"] == "damage"]
        self.assertEqual(len(dmg_events), 2)
        self.assertEqual(sorted(e["damage"] for e in dmg_events), [0, 1])
        r_ov = self.audit(w_ov)
        rec_ov = r_ov["combat"]["recent"]
        self.assertEqual(rec_ov["hostile_effective_damage"], 1)
        self.assertEqual(rec_ov["hostile_zero_damage"], 1)
        self.assertEqual(rec_ov["active_damage_edges"], [["solo:1", "solo:3"]])
        self.assertEqual(rec_ov["active_fire_edges"], [["solo:1", "solo:3"], ["solo:2", "solo:3"]])

    def test_end_state_diplomacy_never_retroactively_rewrites_past_combat(self):
        # 1. Fight first (ticks 1..3), THEN sign alliance (ticks 4..5), peaceful until timeout.
        w = make_world(
            slots=(Slot(1), Slot(2)),
            limit_s=6,
            hz=2,
            systems={"relations": {"locked_teams": False}},
        )
        k1 = w.spawn(1, "knight", (10.0, 10.0))
        k2 = w.spawn(2, "knight", (10.7, 10.0))
        w.issue({1: [Order(k1, "guard")], 2: [Order(k2, "guard")]})
        for _ in range(3):
            w.step()
        self.assertGreater(w.counts["damage"], 0)
        self.assertEqual(w.issue({1: [Order(k1, "offer_alliance", 2)]})[0][2], "")
        w.step()
        self.assertEqual(w.issue({2: [Order(k2, "accept_alliance", 1)]})[0][2], "")
        run(w)

        r_wide = self.audit(w, recent_s=60.0)
        self.assertEqual(r_wide["diplomacy"]["allied_active_side_pairs"], 1)
        self.assertEqual(r_wide["diplomacy"]["hostile_active_side_pairs"], 0)
        self.assertEqual(r_wide["attribution"]["primary_category"], "diplomatic_truce_or_alliance")
        self.assertIn("active_sides_currently_allied", r_wide["attribution"]["factors"])
        self.assertNotIn("ongoing_mutual_combat", r_wide["attribution"]["factors"])
        # Historical pre-alliance combat must NOT be erased by end-state alliance!
        self.assertGreater(r_wide["combat"]["recent"]["hostile_fire"], 0)
        self.assertGreater(r_wide["combat"]["recent"]["hostile_effective_damage"], 0)
        self.assertEqual(
            r_wide["combat"]["recent"]["active_damage_edges"],
            [["solo:1", "solo:2"], ["solo:2", "solo:1"]],
        )
        self.assertIsNotNone(r_wide["combat"]["last_ticks"]["hostile_combat_tick"])

        # Narrow recent window strictly after alliance began -> combat_ceased, tick preserved.
        r_narrow = self.audit(w, recent_s=2.0)
        self.assertEqual(r_narrow["combat"]["status"], "combat_ceased")
        self.assertEqual(r_narrow["combat"]["recent"]["hostile_damage"], 0)
        self.assertEqual(
            r_narrow["combat"]["last_ticks"]["hostile_combat_tick"],
            r_wide["combat"]["last_ticks"]["hostile_combat_tick"],
        )

        # 2. Reverse direction: allied first -> friendly splash on ally while allied -> break
        # alliance later -> peaceful timeout. Friendly splash while allied must NOT become hostile!
        w_rev = make_world(
            slots=(Slot(1), Slot(2), Slot(3)),
            limit_s=6,
            hz=2,
            systems={
                "relations": {"locked_teams": False},
                "battlefield": {"weapons": {"archer": {"radius": 2.0, "friendly_fire": "all"}}},
            },
        )
        a1 = w_rev.spawn(1, "archer", (8.5, 10.0))
        v2 = w_rev.spawn(2, "knight", (11.5, 10.5))
        tc3 = w_rev.spawn(3, "knight", (12.2, 10.0))
        w_rev.spawn(3, "town_center", (18.0, 14.0))
        # Establish alliance between seat 1 and seat 2 first.
        self.assertEqual(w_rev.issue({1: [Order(a1, "offer_alliance", 2)]})[0][2], "")
        w_rev.step()
        self.assertEqual(w_rev.issue({2: [Order(v2, "accept_alliance", 1)]})[0][2], "")
        w_rev.step()
        self.assertTrue(w_rev.allied(1, 2))
        # Seat 1 archer fires at hostile seat 3 TC, splashing allied seat 2 knight.
        self.assertEqual(w_rev.issue({1: [Order(a1, "attack", w_rev.contact_id(1, tc3))]})[0][2], "")
        for _ in range(3):
            w_rev.step()
        self.assertLess(w_rev.units[v2].hp, w_rev.spec(w_rev.units[v2]).hp)
        # Halt firing and break alliance so at end-state world.allied(1, 2) is False!
        self.assertEqual(w_rev.issue({1: [Order(a1, "break_alliance", 2)]})[0][2], "")
        w_rev.step()
        self.assertEqual(w_rev.issue({1: [Order(a1, "idle")]})[0][2], "")
        run(w_rev)
        self.assertFalse(w_rev.allied(1, 2))

        r_rev = self.audit(w_rev, recent_s=60.0)
        self.assertNotIn(["solo:1", "solo:2"], r_rev["combat"]["recent"]["damage_edges"])
        self.assertIn(["solo:1", "solo:3"], r_rev["combat"]["recent"]["active_damage_edges"])
        self.assertEqual(r_rev["combat"]["status"], "one_sided_combat")


class LastStandingWindowAndTraceAuditTests(_ControlBase):
    def test_last_standing_barracks_only_separates_physical_capacity_from_survival_rule(self):
        # 1. last_standing with only a barracks: physically a producer building (NOT non-producer!),
        # survival reason is any_entity (NOT producer_building rule), physical capacity blocked by pop_limit=0.
        w_ls = make_world(
            slots=(Slot(1, stock=(500, 500, 500, 0)), Slot(2)),
            victory="last_standing",
            limit_s=4,
            hz=2,
        )
        w_ls.spawn(1, "barracks", (6.5, 6.5))
        w_ls.spawn(2, "villager", (18.5, 14.5))
        run(w_ls)
        r_ls = self.audit(w_ls)
        p1_ls = r_ls["players"]["1"]
        self.assertEqual(p1_ls["survival"]["alive_entity_count"], 1)
        self.assertEqual(p1_ls["survival"]["alive_by_kind"], {"barracks": 1})
        self.assertEqual(p1_ls["survival"]["alive_by_reason"], {"any_entity": 1})
        self.assertEqual(p1_ls["entities"]["producer_buildings_completed"], 1)
        self.assertTrue(p1_ls["flags"]["only_buildings"])
        self.assertTrue(p1_ls["flags"]["only_producer_buildings"])
        self.assertFalse(p1_ls["flags"]["only_non_producer_buildings"])
        self.assertFalse(p1_ls["flags"]["kept_alive_by_producer_rule"])
        self.assertFalse(p1_ls["production"]["can_queue_any_unit"])
        self.assertFalse(p1_ls["production"]["can_deliver_any_unit"])
        self.assertFalse(p1_ls["production"]["can_continue_producing"])
        self.assertEqual(p1_ls["production"]["blockers"], ["population_cap"])
        self.assertTrue(p1_ls["flags"]["unable_to_produce_or_gather"])
        self.assertIn("side_kept_alive_only_by_buildings", r_ls["attribution"]["factors"])
        self.assertNotIn("side_kept_alive_only_by_producer_buildings", r_ls["attribution"]["factors"])

        # 2. Same barracks in conquest: kept alive specifically by producer_building rule!
        w_cq = make_world(
            slots=(Slot(1, stock=(500, 500, 500, 0)), Slot(2)),
            victory="conquest",
            limit_s=4,
            hz=2,
        )
        w_cq.spawn(1, "barracks", (6.5, 6.5))
        w_cq.spawn(2, "villager", (18.5, 14.5))
        run(w_cq)
        r_cq = self.audit(w_cq)
        p1_cq = r_cq["players"]["1"]
        self.assertEqual(p1_cq["survival"]["alive_by_reason"], {"producer_building": 1})
        self.assertTrue(p1_cq["flags"]["only_producer_buildings"])
        self.assertFalse(p1_cq["flags"]["only_non_producer_buildings"])
        self.assertTrue(p1_cq["flags"]["kept_alive_by_producer_rule"])
        self.assertFalse(p1_cq["production"]["can_continue_producing"])
        self.assertIn("side_kept_alive_only_by_producer_buildings", r_cq["attribution"]["factors"])

        # 3. last_standing with barracks + house: physically can produce militia!
        w_mix = make_world(
            slots=(Slot(1, stock=(500, 500, 500, 0)), Slot(2)),
            victory="last_standing",
            limit_s=4,
            hz=2,
        )
        w_mix.spawn(1, "barracks", (6.5, 6.5))
        w_mix.spawn(1, "house", (11.0, 6.0))
        w_mix.spawn(2, "villager", (18.5, 14.5))
        run(w_mix)
        r_mix = self.audit(w_mix)
        p1_mix = r_mix["players"]["1"]
        self.assertEqual(p1_mix["survival"]["alive_by_reason"], {"any_entity": 2})
        self.assertTrue(p1_mix["flags"]["only_buildings"])
        self.assertFalse(p1_mix["flags"]["only_producer_buildings"])
        self.assertFalse(p1_mix["flags"]["only_non_producer_buildings"])
        self.assertTrue(p1_mix["production"]["can_queue_any_unit"])
        self.assertTrue(p1_mix["production"]["can_deliver_any_unit"])
        self.assertTrue(p1_mix["production"]["can_continue_producing"])

    def test_same_tick_and_exact_recent_window_boundaries(self):
        # Single hit occurs at tick=2, then idle until tick=10 (limit_s=5, hz=2).
        w = make_world(limit_s=5, hz=2)
        tc1 = w.spawn(1, "town_center", (6.0, 6.0))
        doomed = w.spawn(1, "villager", (11.5, 8.5), hp=1)
        k2 = w.spawn(2, "knight", (12.2, 8.5))
        w.issue({2: [Order(k2, "attack", w.contact_id(2, doomed))]})
        run(w)
        self.assertEqual(w.tick, 10)
        self.assertIn(tc1, w.units)
        self.assertNotIn(doomed, w.units)
        hit_tick = max(e["tick"] for e in w.events if e["event"] == "damage")
        self.assertEqual(hit_tick, 2)

        # Window of exact 8 ticks = 4.0s => ticks [3, 10]; tick 2 is OUTSIDE -> combat_ceased.
        r_out = self.audit(w, recent_s=4.0)
        self.assertEqual(r_out["combat"]["recent"]["window_start_tick"], 3)
        self.assertEqual(r_out["combat"]["recent"]["window_end_tick"], 10)
        self.assertEqual(r_out["combat"]["recent"]["hostile_damage"], 0)
        self.assertEqual(r_out["combat"]["status"], "combat_ceased")

        # Window of exact 9 ticks = 4.5s => ticks [2, 10]; tick 2 is INSIDE -> one_sided_combat.
        r_in = self.audit(w, recent_s=4.5)
        self.assertEqual(r_in["combat"]["recent"]["window_start_tick"], 2)
        self.assertEqual(r_in["combat"]["recent"]["window_end_tick"], 10)
        self.assertGreater(r_in["combat"]["recent"]["hostile_damage"], 0)
        self.assertEqual(r_in["combat"]["status"], "one_sided_combat")

        # Same-tick 1-tick window (recent_s = 0.5 at hz=2 => window [tick, tick]).
        w_same = make_world(limit_s=1.0, hz=2)
        v1 = w_same.spawn(1, "villager", (11.5, 8.5), hp=1)
        w_same.spawn(1, "town_center", (6.0, 6.0))
        k_s = w_same.spawn(2, "knight", (12.2, 8.5))
        w_same.issue({2: [Order(k_s, "attack", w_same.contact_id(2, v1))]})
        run(w_same)
        self.assertEqual(w_same.tick, 2)
        # Hit happens on tick 2 == world.tick -> included in 1-tick window [2, 2].
        r_same = self.audit(w_same, recent_s=0.5)
        self.assertEqual(r_same["combat"]["recent"]["window_start_tick"], 2)
        self.assertEqual(r_same["combat"]["recent"]["window_end_tick"], 2)
        self.assertEqual(r_same["combat"]["status"], "one_sided_combat")

        # Extend by 1 tick (limit_s=1.5 => tick 3): hit at tick 2 is OUTSIDE 1-tick window [3, 3]!
        w_prev = make_world(limit_s=1.5, hz=2)
        v1_p = w_prev.spawn(1, "villager", (11.5, 8.5), hp=1)
        w_prev.spawn(1, "town_center", (6.0, 6.0))
        k_p = w_prev.spawn(2, "knight", (12.2, 8.5))
        w_prev.issue({2: [Order(k_p, "attack", w_prev.contact_id(2, v1_p))]})
        run(w_prev)
        self.assertEqual(w_prev.tick, 3)
        r_prev = self.audit(w_prev, recent_s=0.5)
        self.assertEqual(r_prev["combat"]["recent"]["window_start_tick"], 3)
        self.assertEqual(r_prev["combat"]["recent"]["window_end_tick"], 3)
        self.assertEqual(r_prev["combat"]["status"], "combat_ceased")

    def test_missing_trace_unknowns_never_fabricate_combat_or_hide_mobile_loss_time(self):
        # 1. trace=False with combat AND mutual attack orders at end-state -> combat.status MUST
        # remain "unknown" (never fabricated as mutual_combat from orders!).
        w = make_world(limit_s=4, hz=2, trace=False)
        k1 = w.spawn(1, "knight", (10.0, 10.0))
        v1_dead = w.spawn(1, "villager", (11.2, 10.0), hp=1)
        k2 = w.spawn(2, "knight", (11.8, 10.0))
        w.issue({
            1: [Order(k1, "attack", w.contact_id(1, k2))],
            2: [Order(k2, "attack", w.contact_id(2, v1_dead))],
        })
        w.step()
        w.step()
        self.assertNotIn(v1_dead, w.units)
        w.issue({2: [Order(k2, "attack", w.contact_id(2, k1))]})
        run(w)
        r = self.audit(w)
        self.assertEqual(r["combat"]["status"], "unknown")
        self.assertIsNone(r["combat"]["recent"]["mutual_combat"])
        self.assertIsNone(r["combat"]["recent"]["active_damage_edges"])
        self.assertEqual(r["attribution"]["primary_category"], "activity_unknown")
        # Seat 1 still has k1 (mobile_total=1) AND lost v1_dead -> last_mobile_lost_tick is unknown!
        self.assertEqual(r["players"]["1"]["timeline"]["status"], "partial")
        self.assertIsNone(r["players"]["1"]["timeline"]["last_mobile_lost_tick"])
        # Seat 2 lost 0 units -> recent_deaths is provably 0 and timeline is ok.
        self.assertEqual(r["players"]["2"]["activity"]["recent_deaths"], 0)
        self.assertEqual(r["players"]["2"]["timeline"]["status"], "ok")
        unknown_fields = {u["field"] for u in r["unknowns"]}
        self.assertIn("combat.recent", unknown_fields)
        self.assertIn("combat.last_ticks", unknown_fields)
        self.assertIn("players.1.timeline.last_mobile_lost_tick", unknown_fields)

        # 2. trace=False with zero combat but a trained unit -> economy activity marked unknown.
        w_tr = make_world(slots=(Slot(1, stock=(50, 0, 0, 0)), Slot(2)), limit_s=30, hz=2, trace=False)
        tc = w_tr.spawn(1, "town_center", (6.0, 6.0))
        w_tr.spawn(2, "villager", (20.5, 16.5))
        self.assertEqual(w_tr.issue({1: [Order(tc, "train", item="villager")]})[0][2], "")
        run(w_tr)
        r_tr = self.audit(w_tr)
        self.assertEqual(r_tr["combat"]["status"], "no_combat")
        self.assertEqual(r_tr["combat"]["recent"]["status"], "partial")
        self.assertIsNone(r_tr["combat"]["recent"]["trained"])
        self.assertTrue(any(u["field"] == "combat.recent.economy_activity" for u in r_tr["unknowns"]))

        # 3. trace=False with zero combat and defeat without Endgame -> defeated_tick unknown.
        w_el = make_world(limit_s=4, hz=2, trace=False)
        w_el.spawn(1, "house", (6.0, 6.0))
        w_el.spawn(2, "villager", (18.5, 14.5))
        run(w_el)
        r_el = self.audit(w_el)
        self.assertEqual(r_el["combat"]["status"], "no_combat")
        self.assertEqual(r_el["combat"]["last_ticks"]["status"], "partial")
        el_fields = {u["field"] for u in r_el["unknowns"]}
        self.assertIn("players.1.survival.defeated_tick", el_fields)
        self.assertIn("combat.last_ticks.defeated_tick", el_fields)

    def test_multiseed_and_mirror_consistency_for_edges_and_delivery(self):
        # Verify deterministic invariance across seeds and mirrored layouts for 3-solo 1->3, 2->3
        # and for short skirmishes with reverse=False/True.
        for seed in (1, 7, 19):
            w_fwd = make_world(slots=(Slot(1), Slot(2), Slot(3)), limit_s=2, hz=2, seed=seed)
            k1 = w_fwd.spawn(1, "knight", (8.5, 8.5))
            k2 = w_fwd.spawn(2, "knight", (10.5, 8.5))
            tc3 = w_fwd.spawn(3, "town_center", (10.0, 11.0))
            w_fwd.issue({
                1: [Order(k1, "attack", w_fwd.contact_id(1, tc3))],
                2: [Order(k2, "attack", w_fwd.contact_id(2, tc3))],
            })
            run(w_fwd)

            w_mir = make_world(slots=(Slot(1), Slot(2), Slot(3)), limit_s=2, hz=2, seed=seed)
            k1_m = w_mir.spawn(1, "knight", (24.0 - 8.5, 8.5))
            k2_m = w_mir.spawn(2, "knight", (24.0 - 10.5, 8.5))
            tc3_m = w_mir.spawn(3, "town_center", (24.0 - 10.0, 11.0))
            w_mir.issue({
                1: [Order(k1_m, "attack", w_mir.contact_id(1, tc3_m))],
                2: [Order(k2_m, "attack", w_mir.contact_id(2, tc3_m))],
            })
            run(w_mir)

            r_fwd = self.audit(w_fwd)
            r_mir = self.audit(w_mir)
            self.assertEqual(r_fwd["attribution"], r_mir["attribution"])
            self.assertEqual(r_fwd["combat"]["status"], "one_sided_combat")
            self.assertEqual(r_fwd["combat"]["recent"], r_mir["combat"]["recent"])

        from sim import acceptance, match

        opts = acceptance.inputs()
        cfg = list(acceptance.skirmishes(45))[3]
        for seed in (17, 29):
            reps = []
            for reverse in (False, True):
                w_sk, ctrl = match.setup(cfg, seed=seed, reverse=reverse, trace=True, **opts)
                run(w_sk, ctrl, interval=cfg.interval)
                reps.append(self.audit(w_sk))
            self.assertEqual(reps[0]["attribution"], reps[1]["attribution"])
            self.assertEqual(reps[0]["combat"]["recent"], reps[1]["combat"]["recent"])
            self.assertEqual(reps[0]["sides"], reps[1]["sides"])
            for k in reps[0]["players"]:
                self.assertEqual(
                    reps[0]["players"][k]["production"]["deliverable_units_now"],
                    reps[1]["players"][k]["production"]["deliverable_units_now"],
                )


if __name__ == "__main__":
    unittest.main()
