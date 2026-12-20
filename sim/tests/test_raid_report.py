"""Tests and self-designed micro-scenarios for sim/raid_report.py."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import unittest

from sim import Order, Slot, World
from sim.accounting import summarize as accounting_summarize
from sim.map import Grid
from sim.match import Match, setup as match_setup
from sim.raid_report import RaidSampler, SAMPLE_SCHEMA, SCHEMA, summarize
from sim.rules import Rules
from sim.run import run


def _std_rules() -> Rules:
    return Rules.load(Path(__file__).resolve().parents[1] / "standard.json")


def _step_with_sampler(
    world: World,
    ticks: int,
    intents_by_tick: dict[int, dict] | None = None,
    sampler: RaidSampler | None = None,
) -> None:
    intents_by_tick = intents_by_tick or {}
    if sampler is not None and not sampler.samples:
        sampler(world)
    for _ in range(ticks):
        if world.outcome is not None:
            break
        world.step(intents_by_tick.get(world.tick))
        if sampler is not None:
            sampler(world)


class TestMicroScenariosWithControls(unittest.TestCase):
    """Real-run micro-scenarios with inverse controls for the 3 core raid failure modes."""

    def test_micro_chase_villager_into_tc_vs_disengage_and_reordered_control(self):
        """Scenario 1: chasing a villager into TC fire vs disengaging vs superseded order."""
        base = World(Grid.plain(36, 20), [Slot(5, team=1), Slot(12, team=2)], seed=101, limit_s=90, trace=True)
        tc = base.spawn(12, "town_center", (24, 10), garrison=8)
        vill = base.spawn(12, "villager", (17.5, 10.0))
        # Scouts start outside TC reach (6 + 2 + 0.36 = 8.36) but within sight of villager.
        s1 = base.spawn(5, "scout", (13.0, 9.5))
        s2 = base.spawn(5, "scout", (13.0, 10.5))
        base._refresh()
        v_handle = base.contact_id(5, vill)
        self.assertIsNotNone(v_handle)

        # Arm A (chase): both scouts pursue the villager as it retreats to board the TC.
        chase_world = base.fork()
        chase_sampler = RaidSampler()
        _step_with_sampler(
            chase_world,
            ticks=80,
            intents_by_tick={
                0: {
                    5: [Order(s1, "attack", v_handle), Order(s2, "attack", v_handle)],
                    12: [Order(vill, "board", tc)],
                }
            },
            sampler=chase_sampler,
        )

        # Arm B (inverse control): scouts withdraw away from TC instead of chasing.
        ctrl_world = base.fork()
        ctrl_sampler = RaidSampler()
        _step_with_sampler(
            ctrl_world,
            ticks=80,
            intents_by_tick={
                0: {
                    5: [Order(s1, "move", point=(4.0, 9.5)), Order(s2, "move", point=(4.0, 10.5))],
                    12: [Order(vill, "board", tc)],
                }
            },
            sampler=ctrl_sampler,
        )

        # Arm C (reordered control): s1 initially attacks villager, then gets re-ordered to move
        # toward TC (no longer attacking worker) before dying to TC fire -> active_attack_worker is 0.
        reord_world = base.fork()
        _step_with_sampler(
            reord_world,
            ticks=80,
            intents_by_tick={
                0: {5: [Order(s1, "attack", v_handle)], 12: [Order(vill, "board", tc)]},
                1: {5: [Order(s1, "move", point=(21.0, 10.0))]},
            },
        )

        # Without external sampling: exposure/pursuit must stay explicitly unknown.
        chase_no_sample = summarize(chase_world)
        json.dumps(chase_no_sample, allow_nan=False)
        self.assertEqual(chase_no_sample["schema"], SCHEMA)
        self.assertEqual(chase_no_sample["players"]["5"]["exposure_and_pursuit"]["status"], "unknown")
        self.assertTrue(chase_no_sample["players"]["5"]["exposure_and_pursuit"]["requires_external_sampling"])

        # With explicit every-tick sampling: both building fire kills and sampled exposure confirm the trap.
        chase_rep = summarize(chase_world, samples=chase_sampler)
        ctrl_rep = summarize(ctrl_world, samples=ctrl_sampler)
        reord_rep = summarize(reord_world)
        json.dumps(chase_rep, allow_nan=False)
        json.dumps(ctrl_rep, allow_nan=False)

        p12_bf = chase_rep["players"]["12"]["building_fire_dealt"]
        p5_bf = chase_rep["players"]["5"]["building_fire_taken"]
        self.assertGreater(p12_bf["damage"]["enemy"]["actual"], 0)
        self.assertEqual(p12_bf["damage"]["enemy"]["actual"], p5_bf["damage"]["from_enemy"]["actual"])
        self.assertGreater(p12_bf["damage"]["enemy_by_building_kind"]["town_center"]["actual"], 0)
        self.assertEqual(p12_bf["kills"]["direct_enemy"], 2)
        self.assertEqual(p12_bf["kills"]["direct_sole_building"], 2)
        self.assertEqual(p12_bf["kills"]["direct_by_building_kind"]["town_center"], 2)
        self.assertEqual(p5_bf["deaths"]["direct_by_enemy_building"], 2)
        self.assertEqual(p5_bf["deaths"]["direct_enemy_with_active_attack_worker_order"], 2)
        self.assertEqual(p5_bf["deaths"]["direct_enemy_with_active_attack_worker_order_by_victim_kind"]["scout"], 2)

        # External sampler confirms exposure under TC fire while pursuing worker (even after boarding TC).
        exp5 = chase_rep["players"]["5"]["exposure_and_pursuit"]
        self.assertEqual(exp5["status"], "sampled_every_tick")
        self.assertEqual(exp5["distinct_units_in_enemy_building_range"], 2)
        self.assertGreater(exp5["unit_samples_in_enemy_building_range"], 0)
        self.assertGreater(exp5["unit_samples_pursuing_worker_in_enemy_building_range"], 0)
        self.assertEqual(exp5["by_threatening_building_kind"]["town_center"]["distinct_units"], 2)

        # Inverse control: zero TC fire damage, zero direct kills, zero sampled exposure.
        self.assertEqual(ctrl_rep["players"]["12"]["building_fire_dealt"]["damage"]["enemy"]["actual"], 0)
        self.assertEqual(ctrl_rep["players"]["12"]["building_fire_dealt"]["kills"]["direct_enemy"], 0)
        self.assertEqual(ctrl_rep["players"]["5"]["building_fire_taken"]["deaths"]["direct_by_enemy_building"], 0)
        self.assertEqual(ctrl_rep["players"]["5"]["exposure_and_pursuit"]["unit_samples_in_enemy_building_range"], 0)

        # Reordered control: died to TC fire, but latest accepted order was move (not attack worker).
        self.assertEqual(reord_rep["players"]["5"]["building_fire_taken"]["deaths"]["direct_by_enemy_building"], 1)
        self.assertEqual(
            reord_rep["players"]["5"]["building_fire_taken"]["deaths"]["direct_enemy_with_active_attack_worker_order"],
            0,
        )

    def test_micro_army_hits_market_only_vs_villagers_and_military_production(self):
        """Scenario 2: superior force hitting only Market vs inverse control hitting villagers & barracks."""
        for label, rules in (("reference", Rules.load()), ("standard", _std_rules())):
            with self.subTest(rules=label):
                base = World(
                    Grid.plain(36, 24),
                    [Slot(3, team=1, age=3), Slot(9, team=2, age=3)],
                    seed=202,
                    rules=rules,
                    limit_s=90,
                    trace=True,
                )
                knights = [base.spawn(3, "knight", (10.0, 10.0 + i * 0.9)) for i in range(4)]
                mkt = base.spawn(9, "market", (15, 14))
                bks = base.spawn(9, "barracks", (15.5, 7.5))
                v1 = base.spawn(9, "villager", (13.0, 10.0))
                v2 = base.spawn(9, "villager", (13.0, 11.2))
                base._refresh()
                mkt_h = base.contact_id(3, mkt)
                bks_h = base.contact_id(3, bks)
                v1_h = base.contact_id(3, v1)
                v2_h = base.contact_id(3, v2)
                self.assertTrue(all(h is not None for h in (mkt_h, bks_h, v1_h, v2_h)))

                # Arm A: all 4 knights hit the market only.
                w_mkt = base.fork()
                w_mkt.advance({3: [Order(k, "attack", mkt_h) for k in knights]}, until=15)
                rep_mkt = summarize(w_mkt)
                json.dumps(rep_mkt, allow_nan=False)

                dealt_a = rep_mkt["players"]["3"]["raid_damage_dealt"]
                self.assertGreater(dealt_a["enemy"]["total"]["actual"], 0)
                self.assertEqual(dealt_a["enemy"]["by_category"]["villager"]["actual"], 0)
                self.assertEqual(dealt_a["enemy"]["by_category"]["military_production_building"]["actual"], 0)
                self.assertGreater(dealt_a["enemy"]["non_military_buildings"]["actual"], 0)
                self.assertEqual(dealt_a["enemy"]["by_kind"]["market"]["actual"], dealt_a["enemy"]["total"]["actual"])
                self.assertEqual(dealt_a["shares"]["non_military_buildings"], 1)
                self.assertEqual(dealt_a["shares"]["villager"], 0)
                self.assertEqual(dealt_a["shares"]["military_production_building"], 0)
                if label == "reference":
                    self.assertEqual(rep_mkt["classification"]["by_kind"]["market"], "non_production_building")
                    self.assertEqual(dealt_a["shares"]["non_production_building"], 1)
                else:
                    self.assertEqual(rep_mkt["classification"]["by_kind"]["market"], "other_production_building")
                    self.assertEqual(rep_mkt["classification"]["by_kind"]["monk"], "other_unit")
                    self.assertEqual(rep_mkt["classification"]["by_kind"]["monastery"], "other_production_building")
                    self.assertEqual(dealt_a["shares"]["other_production_building"], 1)

                # Arm B (inverse control): 2 knights kill villagers, 2 knights hit barracks.
                w_prod = base.fork()
                w_prod.advance(
                    {
                        3: [
                            Order(knights[0], "attack", v1_h),
                            Order(knights[1], "attack", v2_h),
                            Order(knights[2], "attack", bks_h),
                            Order(knights[3], "attack", bks_h),
                        ]
                    },
                    until=15,
                )
                rep_prod = summarize(w_prod)
                dealt_b = rep_prod["players"]["3"]["raid_damage_dealt"]
                self.assertGreater(dealt_b["enemy"]["by_category"]["villager"]["actual"], 0)
                self.assertEqual(dealt_b["enemy"]["kills_by_category"]["villager"], 2)
                self.assertGreater(dealt_b["enemy"]["by_category"]["military_production_building"]["actual"], 0)
                self.assertGreater(dealt_b["enemy"]["by_kind"]["barracks"]["actual"], 0)
                self.assertEqual(dealt_b["enemy"]["non_military_buildings"]["actual"], 0)
                self.assertNotIn("market", dealt_b["enemy"]["by_kind"])
                self.assertEqual(dealt_b["shares"]["non_military_buildings"], 0)
                self.assertGreater(dealt_b["shares"]["villager"], 0)
                self.assertGreater(dealt_b["shares"]["military_production_building"], 0)

    def test_micro_ram_idle_vs_ordered_no_damage_vs_active_siege(self):
        """Scenario 3: separate never-ordered ram, ordered-no-damage ram, and building-damaging ram."""
        w = World(Grid.plain(40, 24), [Slot(4, team=1, age=3), Slot(11, team=2, age=3)], seed=303, limit_s=60, trace=True)
        # Ram 1: parked right next to an enemy house, NEVER ordered (tests no distance-based guessing).
        ram_idle = w.spawn(4, "ram", (12.0, 6.0))
        # Ram 2: ordered to attack a damaged enemy house that a knight destroys before the slow ram arrives.
        ram_ordered_miss = w.spawn(4, "ram", (4.0, 12.0))
        knight = w.spawn(4, "knight", (11.5, 12.0))
        # Ram 3: ordered to attack an enemy barracks and actually deals heavy building damage.
        ram_active = w.spawn(4, "ram", (11.5, 18.0))

        house_near_idle = w.spawn(11, "house", (14, 6))
        house_doomed = w.spawn(11, "house", (14, 12), hp=10)
        barracks = w.spawn(11, "barracks", (15.5, 18.5))
        w.spawn(4, "scout", (9.5, 12.0))
        w._refresh()
        doomed_h = w.contact_id(4, house_doomed)
        bks_h = w.contact_id(4, barracks)
        self.assertIsNotNone(doomed_h)
        self.assertIsNotNone(bks_h)
        self.assertIn(house_near_idle, w.units)

        sampler = RaidSampler()
        _step_with_sampler(
            w,
            ticks=40,
            intents_by_tick={
                0: {
                    4: [
                        Order(knight, "attack", doomed_h),
                        Order(ram_ordered_miss, "attack", doomed_h),
                        Order(ram_active, "attack", bks_h),
                    ]
                }
            },
            sampler=sampler,
        )

        # Without external samples: idle_duration must be unknown even though end_snapshot shows idle rams.
        rep_no_s = summarize(w)
        rams_no_s = rep_no_s["players"]["4"]["rams"]
        self.assertEqual(rams_no_s["idle_duration"]["status"], "unknown")
        self.assertTrue(rams_no_s["idle_duration"]["requires_external_sampling"])

        # With explicit external samples: every-tick idle/active counts verified.
        rep = summarize(w, samples=sampler)
        json.dumps(rep, allow_nan=False)
        rams = rep["players"]["4"]["rams"]
        self.assertEqual(rams["total"], 3)
        self.assertEqual(rams["with_enemy_building_damage"], 1)
        self.assertEqual(rams["without_enemy_building_damage"], 2)
        self.assertEqual(rams["ordered_without_building_damage"], 1)
        self.assertEqual(rams["never_ordered_without_building_damage"], 1)
        self.assertGreater(rams["enemy_building_damage"]["actual"], 0)
        self.assertGreater(rams["by_building_kind"]["barracks"]["actual"], 0)
        self.assertEqual(rams["idle_duration"]["status"], "sampled_every_tick")

        by_id = {u["id"]: u for u in rams["units"]}
        r1 = by_id[ram_idle]
        self.assertFalse(r1["dealt_enemy_building_damage"])
        self.assertFalse(r1["ordered"])
        self.assertEqual(r1["activity_status"], "never_ordered_no_damage")
        self.assertEqual(r1["sampled_activity"]["idle_samples"], w.tick + 1)
        self.assertEqual(r1["sampled_activity"]["active_samples"], 0)

        r2 = by_id[ram_ordered_miss]
        self.assertFalse(r2["dealt_enemy_building_damage"])
        self.assertTrue(r2["ordered"])
        self.assertEqual(r2["attack_enemy_building_orders"], 1)
        self.assertEqual(r2["activity_status"], "ordered_no_damage")
        self.assertGreater(r2["sampled_activity"]["active_samples"], 0)

        r3 = by_id[ram_active]
        self.assertTrue(r3["dealt_enemy_building_damage"])
        self.assertTrue(r3["ordered"])
        self.assertEqual(r3["activity_status"], "damaged_enemy_building")
        self.assertGreater(r3["enemy_building_damage"]["actual"], 0)
        self.assertIsNotNone(r3["first_enemy_building_damage_tick"])

        # Manual ram-only samples (omitting 'siege') must still populate per-ram sampled_activity.
        ram_only_rows = [{"tick": row["tick"], "rams": row["rams"]} for row in sampler.export()["samples"]]
        rep_ram_only = summarize(w, samples=ram_only_rows)
        r1_manual = {u["id"]: u for u in rep_ram_only["players"]["4"]["rams"]["units"]}[ram_idle]
        self.assertEqual(r1_manual["sampled_activity"]["idle_samples"], w.tick + 1)


class TestEdgeCasesAndBoundaries(unittest.TestCase):
    """Verify trace missing, splash, multi-source, vanished targets, allies, teams, immutability."""

    def test_trace_disabled_truncated_and_mismatch(self):
        # 1. trace=False
        w = World(Grid.plain(24, 20), [Slot(2, team=1), Slot(7, team=2)], seed=11, trace=False)
        k = w.spawn(2, "knight", (6.0, 10.0))
        v = w.spawn(7, "villager", (8.0, 10.0))
        w._refresh()
        w.advance({2: [Order(k, "attack", w.contact_id(2, v))]}, until=10)

        with self.assertRaises(ValueError):
            summarize(w)

        part = summarize(w, partial=True)
        json.dumps(part, allow_nan=False)
        self.assertFalse(part["trace"]["complete"])
        self.assertEqual(part["trace"]["status"], "disabled")
        self.assertIsNone(part["players"]["2"]["building_fire_dealt"])
        self.assertIsNone(part["players"]["2"]["raid_damage_dealt"])
        self.assertIsNone(part["players"]["2"]["rams"]["total"])
        self.assertFalse(part["players"]["2"]["rams"]["trace_available"])
        self.assertIsNone(part["players"]["7"]["death_attribution"]["by_attribution"])
        self.assertEqual(part["players"]["7"]["death_attribution"]["total"], 1)
        self.assertTrue(any(u["kind"] == "event_trace" for u in part["unknowns"]))

        # 2. Truncated events
        w2 = World(Grid.plain(24, 20), [Slot(2, team=1), Slot(7, team=2)], seed=12, trace=True)
        k2 = w2.spawn(2, "knight", (6.0, 10.0))
        v2 = w2.spawn(7, "villager", (8.0, 10.0))
        w2._refresh()
        w2.advance({2: [Order(k2, "attack", w2.contact_id(2, v2))]}, until=10)
        w2.events.pop()
        with self.assertRaises(ValueError):
            summarize(w2)
        part2 = summarize(w2, partial=True)
        self.assertEqual(part2["trace"]["status"], "truncated")
        self.assertIsNone(part2["players"]["2"]["raid_damage_dealt"])

        # 3. Mismatched event type with same total length
        w3 = World(Grid.plain(24, 20), [Slot(2, team=1), Slot(7, team=2)], seed=13, trace=True)
        w3.spawn(2, "knight", (6.0, 10.0))
        w3.events[0] = dict(w3.events[0], event="other")
        with self.assertRaises(ValueError):
            summarize(w3)
        part3 = summarize(w3, partial=True)
        self.assertEqual(part3["trace"]["status"], "mismatch")

    def test_splash_friendly_fire_and_on_miss_splash(self):
        """Mangonel splash hits primary, secondary enemy, and secondary ally (friendly fire)."""
        bf_cfg = {
            "weapons": {
                "mangonel": {
                    "radius": 2.0,
                    "inner_radius": 0.5,
                    "falloff": "flat",
                    "scale": 1.0,
                    "friendly_fire": "all",
                    "friendly_scale": 0.5,
                    "on_miss": "splash",
                    "miss_scale": 0.5,
                }
            }
        }
        w = World(
            Grid.plain(32, 20),
            [Slot(2, team=1, age=3), Slot(6, team=1, age=3), Slot(15, team=2, age=3)],
            seed=404,
            rules=_std_rules(),
            systems={"battlefield": bf_cfg},
            trace=True,
        )
        m = w.spawn(2, "mangonel", (8.0, 10.0))
        ally_unit = w.spawn(6, "villager", (13.6, 10.6), hp=10)
        enemy_primary = w.spawn(15, "villager", (14.0, 10.0))
        enemy_second = w.spawn(15, "villager", (14.0, 10.8))
        w._refresh()
        ep_h = w.contact_id(2, enemy_primary)
        self.assertIsNotNone(ep_h)
        w.advance({2: [Order(m, "attack", ep_h)]}, until=5)

        rep = summarize(w)
        json.dumps(rep, allow_nan=False)
        p2_raid = rep["players"]["2"]["raid_damage_dealt"]
        self.assertGreater(p2_raid["enemy"]["direct"]["actual"], 0)
        self.assertGreater(p2_raid["enemy"]["splash"]["actual"], 0)
        self.assertGreater(p2_raid["friendly_fire"]["total"]["actual"], 0)
        self.assertGreater(p2_raid["friendly_fire"]["splash"]["actual"], 0)
        self.assertEqual(p2_raid["friendly_fire"]["kills_by_category"].get("villager"), 1)
        self.assertEqual(p2_raid["enemy"]["kills_by_category"]["villager"], 2)
        self.assertEqual(rep["players"]["6"]["raid_damage_taken"]["from_friendly"]["deaths_by_category"].get("villager"), 1)
        self.assertEqual(rep["players"]["6"]["raid_damage_taken"]["from_enemy"]["total"]["actual"], 0)
        self.assertEqual(rep["players"]["2"]["rams"]["total"], 0)
        self.assertEqual(rep["players"]["2"]["siege"]["total"], 1)
        self.assertEqual(rep["players"]["2"]["siege"]["units"][0]["activity_status"], "damaged_other_only")
        self.assertNotIn(ally_unit, w.units)
        self.assertNotIn(enemy_second, w.units)

    def test_multi_source_building_direct_vs_assisted_and_carrier_lost(self):
        """Distinguish sole building kill, multi-source building kill, building-assisted unit kill, and carrier_lost."""
        # Case A: TC softens knight, pikeman gets final blow -> building_assisted_unit_kill.
        w_assist = World(Grid.plain(28, 20), [Slot(3, team=1, age=3), Slot(10, team=2, age=3)], seed=501, trace=True)
        w_assist.spawn(10, "town_center", (16, 10), garrison=4)
        pike = w_assist.spawn(10, "pikeman", (12.0, 10.0))
        kn = w_assist.spawn(3, "knight", (11.0, 10.0), hp=30)
        w_assist._refresh()
        w_assist.advance({10: [Order(pike, "idle")]}, until=1.5)
        self.assertIn(kn, w_assist.units)
        self.assertLess(w_assist.units[kn].hp, 30)
        w_assist.advance({10: [Order(pike, "attack", w_assist.contact_id(10, kn))]}, until=4.0)
        self.assertNotIn(kn, w_assist.units)

        rep_a = summarize(w_assist)
        death_ev = next(e for e in w_assist.events if e["event"] == "death" and e["actor"] == kn)
        self.assertEqual(death_ev["source"], pike)
        self.assertEqual(rep_a["players"]["3"]["building_fire_taken"]["deaths"]["direct_by_enemy_building"], 0)
        self.assertEqual(rep_a["players"]["3"]["building_fire_taken"]["deaths"]["assisted_by_enemy_building"], 1)
        self.assertEqual(rep_a["players"]["3"]["building_fire_taken"]["deaths"]["with_any_enemy_building_damage"], 1)
        self.assertEqual(rep_a["players"]["10"]["building_fire_dealt"]["kills"]["direct_enemy"], 0)
        self.assertEqual(rep_a["players"]["10"]["building_fire_dealt"]["kills"]["assisted_enemy"], 1)
        self.assertEqual(rep_a["players"]["3"]["death_attribution"]["by_attribution"]["building_assisted_unit_kill"], 1)

        # Case B: Pikeman softens knight first, then TC delivers final lethal blow -> building_direct_multi_source.
        w_ms = World(Grid.plain(28, 20), [Slot(3, team=1, age=3), Slot(10, team=2, age=3)], seed=502, trace=True)
        tc_b = w_ms.spawn(10, "town_center", (16, 10), garrison=0)
        v_crew = w_ms.spawn(10, "villager", (16.0, 12.6))
        pike_b = w_ms.spawn(10, "pikeman", (12.0, 10.0))
        kn_b = w_ms.spawn(3, "knight", (11.2, 10.0), hp=30)
        w_ms._refresh()
        w_ms.advance({10: [Order(pike_b, "attack", w_ms.contact_id(10, kn_b))]}, until=0.75)
        self.assertIn(kn_b, w_ms.units)
        self.assertLess(w_ms.units[kn_b].hp, 30)
        w_ms.advance({10: [Order(pike_b, "move", point=(25.0, 10.0)), Order(v_crew, "board", tc_b)]}, until=12.0)
        self.assertNotIn(kn_b, w_ms.units)
        rep_b = summarize(w_ms)
        self.assertEqual(rep_b["players"]["10"]["building_fire_dealt"]["kills"]["direct_enemy"], 1)
        self.assertEqual(rep_b["players"]["10"]["building_fire_dealt"]["kills"]["direct_multi_source"], 1)
        self.assertEqual(rep_b["players"]["10"]["building_fire_dealt"]["kills"]["direct_sole_building"], 0)
        self.assertEqual(rep_b["players"]["3"]["death_attribution"]["by_attribution"]["building_direct_multi_source"], 1)

        # Case C: Building sinks transport carrying a villager -> carrier_lost separated from direct kills.
        rows = ["." * 20] * 10 + ["~" * 20] * 10
        w_car = World(Grid(rows), [Slot(3, team=1, age=2), Slot(10, team=2, age=2)], seed=503, trace=True)
        tower = w_car.spawn(10, "tower", (10, 8))
        ship = w_car.spawn(3, "transport", (10.5, 10.5), hp=3)
        pass_v = w_car.spawn(3, "villager", (10.5, 9.5))
        w_car._refresh()
        w_car.advance({3: [Order(pass_v, "board", ship)]}, until=10.0)
        self.assertNotIn(ship, w_car.units)
        self.assertNotIn(pass_v, w_car.units)
        rep_c = summarize(w_car)
        k10 = rep_c["players"]["10"]["building_fire_dealt"]["kills"]
        self.assertEqual(k10["direct_enemy"], 1)
        self.assertEqual(k10["carrier_lost_enemy"], 1)
        self.assertEqual(k10["direct_by_victim_kind"].get("transport"), 1)
        self.assertNotIn("villager", k10["direct_by_victim_kind"])
        self.assertEqual(rep_c["players"]["10"]["raid_damage_dealt"]["enemy"]["kills_by_category"]["villager"], 0)
        self.assertEqual(rep_c["players"]["10"]["raid_damage_dealt"]["enemy"]["carrier_lost_by_category"].get("villager"), 1)
        self.assertEqual(rep_c["players"]["3"]["building_fire_taken"]["deaths"]["carrier_lost_to_enemy_building"], 1)
        self.assertEqual(rep_c["players"]["3"]["death_attribution"]["by_attribution"]["carrier_lost"], 1)
        self.assertIn(tower, w_car.units)

    def test_vanished_targets_post_mortem_projectile_and_build_cancel(self):
        """Handle target garrisoning/dying in flight, attacker dying in flight, and build_cancelled."""
        w = World(
            Grid.plain(32, 20),
            [Slot(2, team=1, age=3, stock=(0, 300, 0, 0)), Slot(9, team=2, age=3, stock=(0, 300, 0, 0))],
            seed=601,
            systems={"construction": {}},
            trace=True,
        )
        arch = w.spawn(2, "archer", (8.0, 6.0))
        vill = w.spawn(9, "villager", (11.5, 6.0))
        tc = w.spawn(9, "town_center", (14, 6), garrison=0)
        ram = w.spawn(2, "ram", (6.0, 14.0))
        builder = w.spawn(9, "villager", (13.2, 14.0))
        w.spawn(2, "scout", (10.0, 14.0))
        w._refresh()
        w.step({9: [Order(builder, "build", point=(15, 14), item="house")]})
        found_id = next(u.id for u in w.units.values() if u.owner == 9 and u.kind == "house")
        w._refresh()
        vh = w.contact_id(2, vill)
        fh = w.contact_id(2, found_id)
        self.assertIsNotNone(vh)
        self.assertIsNotNone(fh)

        w.advance({2: [Order(arch, "attack", vh), Order(ram, "attack", fh)]}, until=0.75)
        w.step({9: [Order(vill, "board", tc), Order(found_id, "cancel_build")]})
        w.advance({}, until=5.0)
        rep = summarize(w)
        json.dumps(rep, allow_nan=False)
        self.assertGreaterEqual(rep["players"]["2"]["vanished_target_misses"]["miss_on_vanished_target"], 1)
        r_unit = rep["players"]["2"]["rams"]["units"][0]
        self.assertEqual(r_unit["activity_status"], "ordered_no_damage")
        self.assertEqual(r_unit["attack_enemy_building_orders"], 1)
        self.assertFalse(r_unit["dealt_enemy_building_damage"])

        # Post-mortem projectile: archer fires, dies immediately, arrow lands after death.
        w_pm = World(Grid.plain(24, 16), [Slot(2, team=1, age=2), Slot(9, team=2, age=2)], seed=602, trace=True)
        a_pm = w_pm.spawn(2, "archer", (8.0, 8.0), hp=1)
        v_pm = w_pm.spawn(9, "villager", (11.5, 8.0), hp=3)
        k_pm = w_pm.spawn(9, "knight", (8.5, 8.0))
        w_pm._refresh()
        w_pm.advance(
            {
                2: [Order(a_pm, "attack", w_pm.contact_id(2, v_pm))],
                9: [Order(k_pm, "attack", w_pm.contact_id(9, a_pm))],
            },
            until=3.0,
        )
        rep_pm = summarize(w_pm)
        self.assertEqual(rep_pm["unknown_source_damage"]["hits"], 0)
        self.assertEqual(rep_pm["unknown_target_damage"]["hits"], 0)

    def test_dynamic_diplomacy_and_non_contiguous_2v1_and_ffa(self):
        """Test 2v1 team deduplication of multi-ally building assists, FFA solo sides, and dynamic alliance."""
        # 1. 2v1 with non-contiguous seats [3, 8] (team 1) vs [14] (team 2).
        w2v1 = World(
            Grid.plain(32, 20),
            [Slot(3, team=1, age=3), Slot(8, team=1, age=3), Slot(14, team=2, age=3)],
            seed=701,
            trace=True,
        )
        t3 = w2v1.spawn(3, "tower", (18, 8))
        t8 = w2v1.spawn(8, "tower", (18, 12))
        pike3 = w2v1.spawn(3, "pikeman", (12.4, 10.0))
        kn14 = w2v1.spawn(14, "knight", (13.0, 10.0), hp=28)
        w2v1._refresh()
        w2v1.advance({3: [Order(pike3, "idle")]}, until=1.25)
        self.assertIn(kn14, w2v1.units)
        self.assertLess(w2v1.units[kn14].hp, 28)
        w2v1.advance({3: [Order(pike3, "attack", w2v1.contact_id(3, kn14))]}, until=2.25)
        self.assertNotIn(kn14, w2v1.units)

        rep_2v1 = summarize(w2v1)
        json.dumps(rep_2v1, allow_nan=False)
        self.assertEqual(sorted(rep_2v1["players"]), ["14", "3", "8"])
        self.assertEqual(sorted(rep_2v1["teams"]), ["team:1", "team:2"])
        death_ev = next(e for e in w2v1.events if e["event"] == "death" and e["actor"] == kn14)
        self.assertEqual(death_ev["source"], pike3)
        self.assertEqual(rep_2v1["players"]["3"]["building_fire_dealt"]["kills"]["assisted_enemy"], 1)
        self.assertEqual(rep_2v1["players"]["8"]["building_fire_dealt"]["kills"]["assisted_enemy"], 1)
        self.assertEqual(rep_2v1["teams"]["team:1"]["building_fire_dealt"]["kills"]["assisted_enemy"], 1)
        self.assertEqual(rep_2v1["players"]["14"]["building_fire_taken"]["deaths"]["assisted_by_enemy_building"], 1)
        self.assertIn(t3, w2v1.units)
        self.assertIn(t8, w2v1.units)

        # 2. FFA with non-contiguous solo seats [4, 11, 19] + dynamic diplomacy pact.
        bf_cfg = {
            "weapons": {
                "mangonel": {
                    "radius": 2.0,
                    "falloff": "flat",
                    "scale": 1.0,
                    "friendly_fire": "all",
                    "friendly_scale": 0.5,
                }
            }
        }
        w_ffa = World(
            Grid.plain(32, 20),
            [Slot(4, age=3), Slot(11, age=3), Slot(19, age=3)],
            seed=702,
            rules=_std_rules(),
            systems={"relations": {"locked_teams": False}, "battlefield": bf_cfg},
            trace=True,
        )
        m4 = w_ffa.spawn(4, "mangonel", (8.0, 10.0))
        v11 = w_ffa.spawn(11, "villager", (13.6, 10.6))
        v19 = w_ffa.spawn(19, "villager", (14.0, 10.0))
        w_ffa._refresh()
        w_ffa.step({4: [Order(m4, "offer_alliance", 11)]})
        w_ffa.step({11: [Order(v11, "accept_alliance", 4)]})
        w_ffa._refresh()
        w_ffa.advance({4: [Order(m4, "attack", w_ffa.contact_id(4, v19))]}, until=5.0)
        rep_ffa = summarize(w_ffa)
        self.assertEqual(sorted(rep_ffa["teams"]), ["solo:11", "solo:19", "solo:4"])
        self.assertGreater(rep_ffa["players"]["4"]["raid_damage_dealt"]["enemy"]["total"]["actual"], 0)
        self.assertGreater(rep_ffa["players"]["4"]["raid_damage_dealt"]["friendly_fire"]["total"]["actual"], 0)
        self.assertGreater(rep_ffa["players"]["11"]["raid_damage_taken"]["from_friendly"]["total"]["actual"], 0)

    def test_immutability_and_zero_information_leak(self):
        """Calling summarize() and RaidSampler() must never mutate World or change observations."""
        w = World(Grid.plain(30, 20), [Slot(2, team=1), Slot(5, team=2)], seed=801, trace=True)
        k = w.spawn(2, "knight", (8.0, 10.0))
        v = w.spawn(5, "villager", (12.0, 10.0))
        tc = w.spawn(5, "town_center", (16, 10), garrison=4)
        w._refresh()
        w.step({2: [Order(k, "attack", w.contact_id(2, v))]})
        self.assertTrue(w._dirty)
        before_visible = {pid: set(p.visible) for pid, p in w.players.items()}
        before_memory = {pid: dict(p.memory) for pid, p in w.players.items()}
        before_events = deepcopy(w.events)
        before_counts = dict(w.counts)
        before_streams = {name: rng.getstate() for name, rng in w.streams.items()}

        fork_untouched = w.fork()
        sampler = RaidSampler()
        sampler(w)
        rep = summarize(w, samples=sampler)
        json.dumps(rep, allow_nan=False)

        self.assertTrue(w._dirty)
        self.assertEqual({pid: set(p.visible) for pid, p in w.players.items()}, before_visible)
        self.assertEqual({pid: dict(p.memory) for pid, p in w.players.items()}, before_memory)
        self.assertEqual(w.events, before_events)
        self.assertEqual(dict(w.counts), before_counts)
        self.assertEqual({name: rng.getstate() for name, rng in w.streams.items()}, before_streams)
        self.assertEqual(w.checksum(), fork_untouched.checksum())
        self.assertIn(tc, w.units)

        # Full run with RaidSampler attached vs without RaidSampler must produce identical state & views.
        cfg = Match(teams=(1, 2), strategies=("rush", "balanced"), limit_s=45, hz=2, interval=2.0)
        w1, bots1 = match_setup(cfg, seed=802, trace=True)
        w2, bots2 = match_setup(cfg, seed=802, trace=True)
        run(w1, bots1, interval=cfg.interval)
        s2 = RaidSampler()
        run(w2, bots2, interval=cfg.interval, sample=s2)
        rep2 = summarize(w2, samples=s2)
        rep2_export = summarize(w2, samples=s2.export())
        self.assertEqual(rep2, rep2_export)
        self.assertEqual(w1.checksum(), w2.checksum())
        self.assertEqual(w1.events, w2.events)
        for pid in sorted(w1.players):
            self.assertEqual(w1.observe(pid), w2.observe(pid))

    def test_cross_check_with_accounting_on_real_match(self):
        """Cross-check raid_report damage totals against accounting.summarize on real 2v1 match."""
        cfg = Match(teams=(1, 1, 2), strategies=("rush", "balanced", "rush"), limit_s=90, hz=2, interval=2.0)
        w, bots = match_setup(cfg, seed=901, trace=True)
        sampler = RaidSampler()
        run(w, bots, interval=cfg.interval, sample=sampler)

        acc = accounting_summarize(w)
        raid = summarize(w, samples=sampler)
        json.dumps(raid, allow_nan=False)
        self.assertTrue(acc["reconciliation"]["ok"])
        self.assertEqual(raid["errors"], [])

        for pid in sorted(w.players):
            key = str(pid)
            a_dealt = acc["players"][key]["combat"]["damage_dealt"]
            r_dealt = raid["players"][key]["raid_damage_dealt"]
            r_bf = raid["players"][key]["building_fire_dealt"]["damage"]
            self.assertAlmostEqual(
                r_dealt["enemy"]["total"]["actual"] + r_dealt["friendly_fire"]["total"]["actual"],
                a_dealt["total"]["actual"],
                places=5,
            )
            self.assertAlmostEqual(
                r_bf["total"]["actual"],
                a_dealt["by_category"]["buildings"]["actual"],
                places=5,
            )
            cat_sum = sum(v["actual"] for v in r_dealt["enemy"]["by_category"].values())
            self.assertAlmostEqual(cat_sum, r_dealt["enemy"]["total"]["actual"], places=5)

    def test_validation_and_unknown_source_handling(self):
        """Validate argument checks, empty sampler handling, and unknown actor=0 events."""
        with self.assertRaises(TypeError):
            summarize("not-a-world")  # type: ignore[arg-type]

        w = World(Grid.plain(20, 20), [Slot(2, team=1), Slot(5, team=2)], seed=999, trace=True)
        v = w.spawn(5, "villager", (10.0, 10.0))
        w.step()
        empty_sampler = RaidSampler()
        rep_empty = summarize(w, samples=empty_sampler)
        self.assertFalse(rep_empty["sampling"]["provided"])
        self.assertEqual(rep_empty["players"]["2"]["exposure_and_pursuit"]["status"], "unknown")

        s = RaidSampler()
        s(w)
        with self.assertRaises(ValueError):
            s(w)

        other = World(Grid.plain(20, 20), [Slot(2, team=1), Slot(5, team=2)], seed=1000, trace=True)
        other.step()
        with self.assertRaises(ValueError):
            summarize(other, samples=s)
        self.assertEqual(s.export()["schema"], SAMPLE_SCHEMA)

        # Synthetic unknown-source damage & death event stays unknown without crashing.
        w.event("damage", 0, target=v, damage=25, weapon="town_center", overkill=0, hp=0)
        w.kill(w.units[v], 0, reason="combat")
        rep_unk = summarize(w)
        self.assertEqual(rep_unk["unknown_source_damage"]["actual"], 25)
        self.assertEqual(rep_unk["players"]["5"]["building_fire_taken"]["damage"]["from_unknown"]["actual"], 25)
        self.assertEqual(rep_unk["players"]["5"]["death_attribution"]["by_attribution"]["unknown_source"], 1)
        self.assertTrue(any(u["kind"] == "damage_source" for u in rep_unk["unknowns"]))
        self.assertTrue(any(u["kind"] == "death_source" for u in rep_unk["unknowns"]))

    def test_mirror_symmetry_and_no_end_distance_extrapolation(self):
        """Left-right mirrored TC trap yields identical metrics; final distances never leak into metrics."""
        def _run_side(*, mirror: bool):
            width = 36
            slots = [
                Slot(5, team=1, facing=-1 if mirror else 1),
                Slot(12, team=2, facing=1 if mirror else -1),
            ]
            w = World(Grid.plain(width, 20), slots, seed=1101, limit_s=90, trace=True)
            mx = (lambda x: width - x) if mirror else (lambda x: x)
            tc = w.spawn(12, "town_center", (mx(24), 10), garrison=8)
            vill = w.spawn(12, "villager", (mx(17.5), 10.0))
            s1 = w.spawn(5, "scout", (mx(13.0), 9.5))
            s2 = w.spawn(5, "scout", (mx(13.0), 10.5))
            w._refresh()
            vh = w.contact_id(5, vill)
            sampler = RaidSampler()
            _step_with_sampler(
                w,
                ticks=80,
                intents_by_tick={
                    0: {
                        5: [Order(s1, "attack", vh), Order(s2, "attack", vh)],
                        12: [Order(vill, "board", tc)],
                    }
                },
                sampler=sampler,
            )
            return summarize(w, samples=sampler)

        left_rep = _run_side(mirror=False)
        right_rep = _run_side(mirror=True)
        self.assertEqual(left_rep["players"]["12"]["building_fire_dealt"], right_rep["players"]["12"]["building_fire_dealt"])
        self.assertEqual(left_rep["players"]["5"]["building_fire_taken"], right_rep["players"]["5"]["building_fire_taken"])
        self.assertEqual(left_rep["players"]["5"]["exposure_and_pursuit"], right_rep["players"]["5"]["exposure_and_pursuit"])

        # Negative control against end-state distance extrapolation:
        w_neg = World(Grid.plain(36, 20), [Slot(2, team=1, age=3), Slot(9, team=2, age=3)], seed=1102, trace=True)
        w_neg.spawn(9, "town_center", (20, 6), garrison=0)
        w_neg.spawn(2, "knight", (17.2, 6.0))
        mkt = w_neg.spawn(9, "market", (20, 14))
        ram_near_idle = w_neg.spawn(2, "ram", (17.2, 14.0))
        ram_hit_then_far = w_neg.spawn(2, "ram", (17.2, 15.0))
        w_neg._refresh()
        mkt_h = w_neg.contact_id(2, mkt)
        sampler_neg = RaidSampler()
        _step_with_sampler(
            w_neg,
            ticks=40,
            intents_by_tick={
                0: {2: [Order(ram_hit_then_far, "attack", mkt_h)]},
                8: {2: [Order(ram_hit_then_far, "move", point=(2.0, 15.0))]},
            },
            sampler=sampler_neg,
        )
        rep_neg_plain = summarize(w_neg)
        self.assertEqual(rep_neg_plain["players"]["2"]["exposure_and_pursuit"]["status"], "unknown")
        self.assertEqual(rep_neg_plain["players"]["2"]["rams"]["idle_duration"]["status"], "unknown")

        rep_neg = summarize(w_neg, samples=sampler_neg)
        self.assertEqual(rep_neg["players"]["9"]["building_fire_dealt"]["damage"]["total"]["actual"], 0)
        self.assertEqual(rep_neg["players"]["2"]["exposure_and_pursuit"]["unit_samples_in_enemy_building_range"], 0)
        by_id = {u["id"]: u for u in rep_neg["players"]["2"]["rams"]["units"]}
        self.assertEqual(by_id[ram_near_idle]["activity_status"], "never_ordered_no_damage")
        self.assertFalse(by_id[ram_near_idle]["dealt_enemy_building_damage"])
        self.assertEqual(by_id[ram_hit_then_far]["activity_status"], "damaged_enemy_building")
        self.assertTrue(by_id[ram_hit_then_far]["dealt_enemy_building_damage"])

    def test_periodic_sampling_multi_building_kill_rejected_ram_resign_and_on_miss_splash(self):
        """Cover periodic sampling honesty, multi-building kill, rejected-only ram, resign removal, and on_miss splash."""
        w = World(Grid.plain(32, 20), [Slot(3, team=1, age=3), Slot(10, team=2, age=3)], seed=1201, trace=True)
        w.spawn(10, "town_center", (18, 8), garrison=4)
        w.spawn(10, "tower", (18, 13))
        kn = w.spawn(3, "knight", (13.0, 10.5), hp=25)
        ram_rej = w.spawn(3, "ram", (4.0, 10.5))
        w._refresh()
        w.issue({3: [Order(ram_rej, "attack", 999)]})
        periodic_sampler = RaidSampler()
        periodic_sampler(w)
        for step_idx in range(1, 21):
            w.step()
            if step_idx % 4 == 0:
                periodic_sampler(w)
        self.assertNotIn(kn, w.units)
        rep = summarize(w, samples=periodic_sampler)
        json.dumps(rep, allow_nan=False)
        self.assertEqual(rep["sampling"]["coverage"], "periodic")
        self.assertFalse(rep["sampling"]["complete_tick_coverage"])
        self.assertEqual(rep["players"]["3"]["exposure_and_pursuit"]["status"], "sampled_periodic")
        self.assertIsNone(rep["players"]["3"]["exposure_and_pursuit"]["unit_seconds_in_enemy_building_range"])
        self.assertEqual(rep["players"]["3"]["rams"]["idle_duration"]["status"], "sampled_periodic")
        self.assertIsNone(rep["players"]["3"]["rams"]["idle_duration"]["idle_unit_seconds"])
        self.assertEqual(rep["players"]["3"]["rams"]["rejected_only_without_building_damage"], 1)
        self.assertEqual(rep["players"]["3"]["rams"]["units"][0]["activity_status"], "rejected_only_no_damage")
        self.assertEqual(rep["players"]["10"]["building_fire_dealt"]["kills"]["direct_multi_building"], 1)
        self.assertEqual(rep["players"]["10"]["building_fire_dealt"]["kills"]["direct_sole_building"], 0)
        self.assertEqual(rep["players"]["3"]["death_attribution"]["by_attribution"]["building_direct_multi_building"], 1)

        # on_miss="splash": primary target dodges out of shot.radius yet gets splashed -> classified as splash.
        bf_cfg = {
            "weapons": {
                "mangonel": {
                    "radius": 2.5,
                    "falloff": "flat",
                    "scale": 1.0,
                    "on_miss": "splash",
                    "miss_scale": 0.5,
                }
            }
        }
        w_om = World(
            Grid.plain(32, 20),
            [Slot(2, team=1, age=3), Slot(9, team=2, age=3)],
            seed=1202,
            rules=_std_rules(),
            systems={"battlefield": bf_cfg},
            trace=True,
        )
        m = w_om.spawn(2, "mangonel", (8.0, 10.0))
        sc = w_om.spawn(9, "scout", (14.5, 10.0))
        w_om._refresh()
        w_om.advance({2: [Order(m, "attack", w_om.contact_id(2, sc))]}, until=1.0)
        w_om.advance({9: [Order(sc, "move", point=(16.2, 10.0))]}, until=4.0)
        self.assertTrue(any(e["event"] == "miss" and e["actor"] == m for e in w_om.events))
        rep_om = summarize(w_om)
        p2_en = rep_om["players"]["2"]["raid_damage_dealt"]["enemy"]
        self.assertEqual(p2_en["direct"]["actual"], 0)
        self.assertGreater(p2_en["splash"]["actual"], 0)

        # Endgame resign with mode="remove" cleanly records ram removal without errors.
        w_res = World(
            Grid.plain(24, 20),
            [Slot(2, team=1, age=3), Slot(9, team=2, age=3)],
            seed=1203,
            victory="conquest",
            systems={"endgame": {"resign": {"allowed": True, "mode": "remove"}}},
            trace=True,
        )
        r_res = w_res.spawn(2, "ram", (6.0, 10.0))
        w_res.spawn(9, "town_center", (16, 10))
        w_res.step({2: [Order(r_res, "resign")]})
        rep_res = summarize(w_res)
        self.assertEqual(rep_res["errors"], [])
        self.assertFalse(rep_res["players"]["2"]["rams"]["units"][0]["alive_at_end"])
        self.assertIsNotNone(rep_res["players"]["2"]["rams"]["units"][0]["removed_tick"])

    def test_upgraded_ram_alias_tracking(self):
        """Ram line upgraded via tech aliases is tracked consistently across trace, sampler, and end_snapshot."""
        raw = json.loads((Path(__file__).resolve().parents[1] / "reference.json").read_text(encoding="utf8"))
        capped = deepcopy(raw["types"]["ram"])
        capped["hp"] = 200
        raw["types"]["capped_ram"] = capped
        raw["techs"]["capped_ram_line"] = {
            "cost": [0, 0, 0, 0],
            "seconds": 1,
            "age": 3,
            "producer": "workshop",
            "convert": ["ram", "capped_ram"],
        }
        rules = Rules.from_dict(raw)
        w = World(
            Grid.plain(28, 20),
            [Slot(2, team=1, age=3, techs=("capped_ram_line",)), Slot(9, team=2, age=3)],
            seed=1250,
            rules=rules,
            trace=True,
        )
        r_up = w.spawn(2, "ram", (10.0, 10.0))
        mkt = w.spawn(9, "market", (14, 10))
        w._refresh()
        sampler = RaidSampler()
        _step_with_sampler(
            w,
            ticks=20,
            intents_by_tick={0: {2: [Order(r_up, "attack", w.contact_id(2, mkt))]}},
            sampler=sampler,
        )
        rep = summarize(w, samples=sampler)
        rams = rep["players"]["2"]["rams"]
        self.assertEqual(rams["total"], 1)
        self.assertEqual(rams["with_enemy_building_damage"], 1)
        self.assertEqual(rams["end_snapshot"]["alive"], 1)
        self.assertEqual(rams["end_snapshot"]["units"][0]["kind"], "capped_ram")
        self.assertEqual(rams["units"][0]["spawn_kind"], "capped_ram")
        self.assertGreater(rams["units"][0]["sampled_activity"]["active_samples"], 0)

    def test_multi_seed_and_eight_player_stress_cross_check(self):
        """Multi-seed 1v1 and 8-player 4v4 runs cross-checked against accounting.summarize."""
        for seed in (17, 29, 43):
            with self.subTest(mode="1v1", seed=seed):
                cfg = Match(teams=(1, 2), strategies=("rush", "balanced"), limit_s=60, hz=2, interval=2.0)
                w, bots = match_setup(cfg, seed=seed, trace=True)
                run(w, bots, interval=cfg.interval)
                acc = accounting_summarize(w)
                raid = summarize(w)
                self.assertTrue(acc["reconciliation"]["ok"])
                self.assertEqual(raid["errors"], [])
                for pid in sorted(w.players):
                    k = str(pid)
                    self.assertAlmostEqual(
                        raid["players"][k]["raid_damage_dealt"]["enemy"]["total"]["actual"]
                        + raid["players"][k]["raid_damage_dealt"]["friendly_fire"]["total"]["actual"],
                        acc["players"][k]["combat"]["damage_dealt"]["total"]["actual"],
                        places=5,
                    )

        # 8-player 4v4 pressure check
        cfg8 = Match(
            teams=(1, 1, 1, 1, 2, 2, 2, 2),
            strategies=("rush", "balanced", "boom", "rush", "balanced", "boom", "rush", "balanced"),
            limit_s=24,
            hz=2,
            interval=4.0,
        )
        w8, bots8 = match_setup(cfg8, seed=71, trace=True)
        s8 = RaidSampler()
        run(w8, bots8, interval=cfg8.interval, sample=s8)
        acc8 = accounting_summarize(w8)
        raid8 = summarize(w8, samples=s8)
        json.dumps(raid8, allow_nan=False)
        self.assertTrue(acc8["reconciliation"]["ok"])
        self.assertEqual(raid8["errors"], [])
        self.assertEqual(len(raid8["players"]), 8)
        self.assertEqual(sorted(raid8["teams"]), ["team:1", "team:2"])
        for pid in sorted(w8.players):
            k = str(pid)
            self.assertAlmostEqual(
                raid8["players"][k]["building_fire_dealt"]["damage"]["total"]["actual"],
                acc8["players"][k]["combat"]["damage_dealt"]["by_category"]["buildings"]["actual"],
                places=5,
            )


if __name__ == "__main__":
    unittest.main()
