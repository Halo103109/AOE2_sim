"""Tick-by-tick boundary tests for construction, repair, cancellation, and transport loss under fire."""
from __future__ import annotations

from collections import Counter
from fractions import Fraction
import json
from math import ceil
from pathlib import Path
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.accounting import SCHEMA, summarize
from sim.economy import audit

STANDARD_RULES = Rules.load(Path(__file__).resolve().parents[1] / "standard.json")


def _assert_tick_invariants(tc: unittest.TestCase, world: World) -> dict:
    """Verify HP caps, non-negative stocks, single removal, audit(), and read-only summarize()."""
    for unit in world.units.values():
        spec = world.spec(unit)
        tc.assertGreater(unit.hp, 0.0, f"tick {world.tick}: non-positive HP on {unit.id}")
        tc.assertLessEqual(
            unit.hp,
            spec.hp + 1e-9,
            f"tick {world.tick}: HP {unit.hp} exceeded max {spec.hp} on {unit.id} ({unit.kind})",
        )

    for pid, player in world.players.items():
        tc.assertTrue(
            all(v >= 0 for v in player.stock),
            f"tick {world.tick}: negative stock for player {pid}: {player.stock}",
        )

    # Every entity may be permanently removed (death, removed, or non-renewing build_cancelled) at most once.
    death_counts = Counter(
        ev["actor"] for ev in world.events if ev.get("event") == "death"
    )
    permanent_removals = Counter(
        ev["actor"]
        for ev in world.events
        if ev.get("event") in ("death", "removed")
        or (ev.get("event") == "build_cancelled" and not ev.get("renewing"))
    )
    for uid, count in death_counts.items():
        tc.assertEqual(count, 1, f"tick {world.tick}: unit {uid} died {count} times")
    for uid, count in permanent_removals.items():
        tc.assertEqual(count, 1, f"tick {world.tick}: unit {uid} removed {count} times")

    audit(world)

    dirty_before = world._dirty
    events_before = len(world.events)
    counts_before = dict(world.counts)
    rep = summarize(world)
    tc.assertEqual(world._dirty, dirty_before)
    tc.assertEqual(len(world.events), events_before)
    tc.assertEqual(dict(world.counts), counts_before)
    tc.assertEqual(rep["schema"], SCHEMA)
    tc.assertTrue(rep["reconciliation"]["ok"], rep["reconciliation"]["errors"])
    return rep


def _summarize_roundtrip(tc: unittest.TestCase, world: World) -> dict:
    checksum_before = world.checksum()
    rep = _assert_tick_invariants(tc, world)
    tc.assertEqual(rep, summarize(world))
    tc.assertEqual(world.checksum(), checksum_before)
    return json.loads(json.dumps(rep, allow_nan=False))


def _issue_ok(tc: unittest.TestCase, world: World, intents: dict[int, list[Order]]) -> None:
    receipts = world.issue(intents)
    tc.assertFalse(any(reason for _, _, reason in receipts), receipts)


class RepairUnderFireTest(unittest.TestCase):
    def test_multi_worker_dual_resource_repair_under_fire_with_scarce_wood_and_stone(self):
        # Tower: 850 HP, cost (0, 50, 0, 125).
        # Full repair = 25 wood, 62.5 stone -> 1 wood covers 34 HP, 1 stone covers 13.6 HP.
        # 1. Three villagers repair under active knight + crossbowman fire with only (0, 1, 0, 2).
        w = World(
            Grid.plain(28, 16),
            [
                Slot(1, team=1, age=3, stock=(0, 1, 0, 2)),
                Slot(2, team=1, age=3, stock=(0, 50, 0, 50)),
                Slot(3, age=3, stock=(0, 0, 0, 0)),
            ],
            seed=7,
            rules=STANDARD_RULES,
            systems={"construction": {}},
            trace=True,
        )
        tower = w.spawn(1, "tower", (12, 8), hp=700)
        v1 = w.spawn(1, "villager", (10.5, 8.0))
        v2 = w.spawn(1, "villager", (10.5, 7.5))
        v3 = w.spawn(1, "villager", (10.5, 8.5))
        friendly_knight = w.spawn(1, "knight", (9.0, 8.0), hp=60)
        ally_vil = w.spawn(2, "villager", (12.0, 6.5))
        enemy_knight = w.spawn(3, "knight", (13.5, 8.0))
        enemy_xbow = w.spawn(3, "crossbowman", (16.5, 8.0))

        # Unsupported guard rails in current semantics: allied repair and organic unit repair.
        rc_unsupported = w.issue({
            1: [Order(v1, "repair", friendly_knight)],
            2: [Order(ally_vil, "repair", tower)],
        })
        self.assertEqual(rc_unsupported[0][2], "not_repairable")
        self.assertEqual(rc_unsupported[1][2], "unavailable")

        _issue_ok(self, w, {
            1: [Order(v1, "repair", tower), Order(v2, "repair", tower), Order(v3, "repair", tower)],
            3: [
                Order(enemy_knight, "attack", w.contact_id(3, tower)),
                Order(enemy_xbow, "attack", w.contact_id(3, tower)),
            ],
        })

        total_repaired_hp = 0.0
        for _ in range(16):
            hp_before = w.units[tower].hp
            dmg_before = sum(
                e["damage"] for e in w.events if e["event"] == "damage" and e["target"] == tower
            )
            w.step()
            _assert_tick_invariants(self, w)
            dmg_after = sum(
                e["damage"] for e in w.events if e["event"] == "damage" and e["target"] == tower
            )
            tick_dmg = dmg_after - dmg_before
            tick_healed = (w.units[tower].hp - hp_before) + tick_dmg
            self.assertGreaterEqual(tick_healed, -1e-6)
            if tick_healed > 1e-6:
                total_repaired_hp += tick_healed

        # All 3 workers must have halted once the 2-stone budget (<= 27.2 HP) was exhausted.
        for vid in (v1, v2, v3):
            self.assertEqual(w.units[vid].order.verb, "idle")
        self.assertEqual(w.players[1].stock, [0, 0, 0, 0])
        self.assertGreater(total_repaired_hp, 0.0)
        self.assertLessEqual(total_repaired_hp, 850.0 / 31.25 + 1e-5)  # 2 stone * 13.6 HP/stone = 27.2 HP
        self.assertEqual(
            ceil(Fraction(25) * Fraction(total_repaired_hp).limit_denominator(1000) / Fraction(850)),
            1,
        )
        self.assertEqual(
            ceil(Fraction(125, 2) * Fraction(total_repaired_hp).limit_denominator(1000) / Fraction(850)),
            2,
        )
        self.assertGreater(w.counts["repair_halted"], 0)

        rep = _summarize_roundtrip(self, w)
        p1_econ = rep["players"]["1"]["economy"]
        self.assertEqual(p1_econ["spent_by_category"]["repair"]["wood"], 1)
        self.assertEqual(p1_econ["spent_by_category"]["repair"]["stone"], 2)
        self.assertEqual(p1_econ["spent_by_category"]["repair"]["total"], 3)
        self.assertGreater(rep["players"]["1"]["combat"]["damage_taken"]["total"]["actual"], 0)
        self.assertEqual(
            round(700.0 + total_repaired_hp - rep["players"]["1"]["combat"]["damage_taken"]["total"]["actual"], 4),
            round(w.units[tower].hp, 4),
        )

        # 2. Atomic wood-vs-stone halt under fire: stock (0, 2, 0, 1) has spare wood left when
        # the 2nd stone is demanded; wood must stay at 1 (never partially debited).
        w2 = World(
            Grid.plain(24, 16),
            [Slot(1, age=3, stock=(0, 2, 0, 1)), Slot(2, age=3)],
            seed=11,
            rules=STANDARD_RULES,
            systems={"construction": {}},
            trace=True,
        )
        t2 = w2.spawn(1, "tower", (12, 8), hp=700)
        va = w2.spawn(1, "villager", (10.5, 8.0))
        vb = w2.spawn(1, "villager", (10.5, 7.5))
        k2 = w2.spawn(2, "knight", (13.5, 8.0))
        _issue_ok(self, w2, {
            1: [Order(va, "repair", t2), Order(vb, "repair", t2)],
            2: [Order(k2, "attack", w2.contact_id(2, t2))],
        })
        for _ in range(10):
            w2.step()
            _assert_tick_invariants(self, w2)
        self.assertEqual(w2.players[1].stock, [0, 1, 0, 0])
        self.assertEqual(w2.units[va].order.verb, "idle")
        self.assertEqual(w2.units[vb].order.verb, "idle")
        self.assertEqual(w2.counts["repair_paid"], 1)
        self.assertEqual(w2.counts["repair_halted"], 2)
        rep2 = _summarize_roundtrip(self, w2)
        self.assertEqual(rep2["players"]["1"]["economy"]["spent_by_category"]["repair"]["wood"], 1)
        self.assertEqual(rep2["players"]["1"]["economy"]["spent_by_category"]["repair"]["stone"], 1)

    def test_incomplete_foundation_under_fire_completes_damaged_then_repairs_and_same_tick_kill(self):
        # Part A: 3 villagers build a house foundation under militia fire.
        # `repair` on unfinished foundation is rejected ("unfinished"); `finish` advances construction
        # so the house completes damaged below max HP, then transitions to paid `repair` up to exact cap.
        w = World(
            Grid.plain(24, 16),
            [Slot(1, age=3, stock=(0, 100, 0, 0)), Slot(2, age=3)],
            seed=13,
            rules=STANDARD_RULES,
            systems={"construction": {}},
            trace=True,
        )
        v1 = w.spawn(1, "villager", (9.5, 8.0))
        v2 = w.spawn(1, "villager", (9.5, 8.5))
        v3 = w.spawn(1, "villager", (9.5, 7.5))
        militia = w.spawn(2, "militia", (12.5, 8.0))
        _issue_ok(self, w, {1: [Order(v1, "build", point=(11, 8), item="house")]})
        house = next(u.id for u in w.units.values() if u.kind == "house")

        # Explicitly verify repairing an incomplete foundation is rejected.
        self.assertEqual(w.issue({1: [Order(v2, "repair", house)]})[0][2], "unfinished")

        _issue_ok(self, w, {
            1: [Order(v2, "finish", house), Order(v3, "finish", house)],
            2: [Order(militia, "attack", w.contact_id(2, house))],
        })

        while w.units[house].builders_needed > 0:
            w.step()
            _assert_tick_invariants(self, w)
            if w.units[house].builders_needed > 0:
                self.assertEqual(w.players[1].housing, 0)
                self.assertEqual(w.constructed[1, "house"], 0)

        # Completed with housing added once, but damaged below max HP (550).
        self.assertEqual(w.players[1].housing, 5)
        self.assertEqual(w.constructed[1, "house"], 1)
        build_dmg = sum(
            e["damage"] for e in w.events if e["event"] == "damage" and e["target"] == house
        )
        self.assertGreater(build_dmg, 0)
        hp_at_completion = w.units[house].hp
        self.assertLess(hp_at_completion, 550.0)
        self.assertAlmostEqual(hp_at_completion, 550.0 - build_dmg, places=5)

        # Transition to repair while militia is still attacking for 12 ticks, then remove attacker
        # and repair cleanly to exact 550.0 HP cap.
        _issue_ok(self, w, {1: [Order(v1, "repair", house)]})
        for _ in range(12):
            w.step()
            _assert_tick_invariants(self, w)
        w.kill(w.units[militia], 0)
        while w.units[v1].order.verb == "repair":
            w.step()
            _assert_tick_invariants(self, w)

        self.assertEqual(w.units[house].hp, 550.0)
        self.assertEqual(w.counts["repaired"], 1)
        total_dmg = sum(
            e["damage"] for e in w.events if e["event"] == "damage" and e["target"] == house
        )
        expected_repair_wood = ceil(
            Fraction(25) * Fraction(1, 2) * Fraction(total_dmg).limit_denominator(1000) / Fraction(550)
        )
        rep = _summarize_roundtrip(self, w)
        p1_econ = rep["players"]["1"]["economy"]
        self.assertEqual(p1_econ["spent_by_category"]["build"]["wood"], 25)
        self.assertEqual(p1_econ["spent_by_category"]["repair"]["wood"], expected_repair_wood)
        self.assertEqual(p1_econ["stock"]["wood"], 100 - 25 - expected_repair_wood)

        # Part B: Foundation completes (`builders_needed: 1 -> 0`) and is destroyed by 2 rams
        # on the EXACT same tick (tested for both housing-granting house and harvest-tracked farm).
        for kind, build_ticks, need_mill in (("house", 100, False), ("farm", 60, True)):
            with self.subTest(same_tick_complete_and_kill=kind):
                systems = {"construction": {}}
                if kind == "farm":
                    systems["harvest"] = {"farm_sources": {"farm": "farm"}}
                wk = World(
                    Grid.plain(24, 16),
                    [Slot(1, age=3, stock=(0, 200, 0, 0)), Slot(2, age=3)],
                    seed=17,
                    rules=STANDARD_RULES,
                    systems=systems,
                    trace=True,
                )
                if need_mill:
                    wk.spawn(1, "mill", (5, 8))
                vb = wk.spawn(1, "villager", (9.5, 7.5))
                r1 = wk.spawn(2, "ram", (11.5, 6.0))
                r2 = wk.spawn(2, "ram", (11.5, 7.0))
                _issue_ok(self, wk, {1: [Order(vb, "build", point=(10, 6), item=kind)]})
                site = next(u.id for u in wk.units.values() if u.kind == kind)

                # Ram reload = 20 ticks, windup = 0, damage = 127 each (254/volley).
                # Attack at tick (build_ticks - 20) so volleys land at (build_ticks - 20) and exact build_ticks.
                # For house (550 HP), start attacking 2 volleys earlier (tick 60, 80, 100 -> 3*254=762 > 550,
                # while after tick 80 hp = 1 + 80*5.49 - 508 = -67 -> use 1 ram + 2nd ram at tick 80).
                if kind == "farm":
                    for _ in range(build_ticks - 21):
                        wk.step()
                    _issue_ok(self, wk, {
                        2: [Order(r1, "attack", wk.contact_id(2, site)), Order(r2, "attack", wk.contact_id(2, site))]
                    })
                    for _ in range(20):
                        wk.step()
                        _assert_tick_invariants(self, wk)
                else:
                    # Tick 60: r1 hits once (-127 -> hp=203.4). Tick 80: r1 & r2 hit (-254 -> hp=59.2).
                    # Tick 100: builders_needed 1->0 (hp=169.0, constructed, housing +5) AND r1 & r2 hit (-254 -> dies!).
                    for _ in range(59):
                        wk.step()
                    _issue_ok(self, wk, {2: [Order(r1, "attack", wk.contact_id(2, site))]})
                    for _ in range(20):
                        wk.step()
                        _assert_tick_invariants(self, wk)
                    _issue_ok(self, wk, {2: [Order(r2, "attack", wk.contact_id(2, site))]})
                    for _ in range(20):
                        wk.step()
                        _assert_tick_invariants(self, wk)

                self.assertEqual(wk.units[site].builders_needed, 1)
                wk.step()  # Exact completion + lethal combat tick!
                _assert_tick_invariants(self, wk)

                self.assertNotIn(site, wk.units)
                self.assertEqual(wk.constructed[1, kind], 1)
                self.assertEqual(wk.losses[1, kind], 1)
                self.assertEqual(wk.players[1].housing, 0)
                same_tick_events = [e["event"] for e in wk.events if e["tick"] == wk.tick]
                self.assertIn("constructed", same_tick_events)
                self.assertIn("death", same_tick_events)
                self.assertLess(same_tick_events.index("constructed"), same_tick_events.index("death"))

                # Next tick: surviving builder cleanly returns to idle (including depleted farm gatherer).
                wk.step()
                _assert_tick_invariants(self, wk)
                self.assertEqual(wk.units[vb].order.verb, "idle")
                rep_k = _summarize_roundtrip(self, wk)
                ent = rep_k["players"]["1"]["entities"]["by_kind"][kind]
                self.assertEqual((ent["foundations"], ent["constructed"], ent["deaths"], ent["alive"]), (1, 1, 1, 0))

    def test_same_tick_cancel_and_lethal_combat_across_foundation_renew_and_queue(self):
        # Part A: Incomplete foundation cancelled via `cancel_build` on the exact impact tick
        # of an in-flight lethal crossbowman bolt.
        w_found = World(
            Grid.plain(24, 16),
            [Slot(1, age=3, stock=(0, 100, 0, 0)), Slot(2, age=3)],
            seed=21,
            rules=STANDARD_RULES,
            systems={"construction": {}},
            trace=True,
        )
        v1 = w_found.spawn(1, "villager", (9.5, 7.5))
        v2 = w_found.spawn(1, "villager", (8.0, 7.5))  # walking builder
        xbow = w_found.spawn(2, "crossbowman", (13.5, 6.0))
        _issue_ok(self, w_found, {1: [Order(v1, "build", point=(10, 6), item="house")]})
        house = next(u.id for u in w_found.units.values() if u.kind == "house")
        _issue_ok(self, w_found, {
            1: [Order(v2, "finish", house)],
            2: [Order(xbow, "attack", w_found.contact_id(2, house))],
        })
        while not w_found.shots:
            w_found.step()
            _assert_tick_invariants(self, w_found)
        shot_due = w_found.shots[0].due
        while w_found.tick + 1 < shot_due:
            w_found.step()
            _assert_tick_invariants(self, w_found)
        remaining_before = w_found.units[house].builders_needed
        expected_refund = int(Fraction(25 * remaining_before, 100))

        # Execute cancel_build on the exact impact step: cancel runs before combat.resolve.
        w_found.step({1: [Order(house, "cancel_build")]})
        _assert_tick_invariants(self, w_found)
        self.assertNotIn(house, w_found.units)
        self.assertEqual(w_found.losses[1, "house"], 0)
        self.assertEqual(w_found.counts["death"], 0)
        self.assertEqual(w_found.counts["build_cancelled"], 1)
        self.assertEqual(w_found.counts["miss"], 1)
        self.assertEqual(w_found.players[1].stock[1], 100 - 25 + expected_refund)
        self.assertEqual(w_found.units[v1].order.verb, "idle")
        self.assertEqual(w_found.units[v2].order.verb, "idle")
        # Duplicate cancel after removal is rejected without extra refund.
        self.assertEqual(w_found.issue({1: [Order(house, "cancel_build")]})[0][2], "unavailable")
        rep_f = _summarize_roundtrip(self, w_found)
        hf = rep_f["players"]["1"]["entities"]["by_kind"]["house"]
        self.assertEqual((hf["foundations"], hf["removed"], hf["deaths"], hf["alive"]), (1, 1, 0, 0))

        # Part B: Damaged renewing farm cancelled via `cancel_build` AND killed by combat
        # in the exact same `step()` call (cancel keeps spent farm alive; combat kills it once).
        data = STANDARD_RULES.export()
        data["supplies"]["farm"] = ["food", 2]
        small_farm_rules = Rules.from_dict(data)
        w_ren = World(
            Grid.plain(24, 16),
            [Slot(1, age=3, stock=(100, 300, 0, 0)), Slot(2, age=3)],
            seed=23,
            rules=small_farm_rules,
            systems={"construction": {}, "harvest": {"farm_sources": {"farm": "farm"}}},
            trace=True,
        )
        w_ren.spawn(1, "mill", (6, 6))
        farm = w_ren.spawn(1, "farm", (9, 6), hp=5)
        b1 = w_ren.spawn(1, "villager", (9.5, 7.5))
        b2 = w_ren.spawn(1, "villager", (8.5, 7.5))
        knight = w_ren.spawn(2, "knight", (10.5, 6.0))
        node = w_ren.units[farm].resource_id
        _issue_ok(self, w_ren, {1: [Order(b1, "gather", w_ren.resource_handle(1, node))]})
        while w_ren.nodes[node].amount or w_ren.units[b1].cargo:
            w_ren.step()
            _assert_tick_invariants(self, w_ren)

        _issue_ok(self, w_ren, {
            1: [Order(b1, "renew", farm)],
            2: [Order(knight, "attack", w_ren.contact_id(2, farm))],
        })
        _issue_ok(self, w_ren, {1: [Order(b2, "finish", farm)]})
        while w_ren.units[knight].windup == 0 or w_ren.tick + 1 < w_ren.units[knight].windup:
            w_ren.step()
            _assert_tick_invariants(self, w_ren)
        rem_ren = w_ren.units[farm].builders_needed
        exp_ren_refund = int(Fraction(60 * rem_ren, 60))

        w_ren.step({1: [Order(farm, "cancel_build")]})
        _assert_tick_invariants(self, w_ren)
        self.assertNotIn(farm, w_ren.units)
        self.assertEqual(w_ren.counts["build_cancelled"], 1)
        self.assertEqual(w_ren.losses[1, "farm"], 1)
        self.assertEqual(w_ren.players[1].stock[1], 300 - 60 + exp_ren_refund)
        self.assertEqual(w_ren.units[b1].order.verb, "idle")
        self.assertEqual(w_ren.units[b2].order.verb, "idle")
        rep_r = _summarize_roundtrip(self, w_ren)
        rf = rep_r["players"]["1"]["entities"]["by_kind"]["farm"]
        self.assertEqual((rf["initial"], rf["removed"], rf["deaths"], rf["alive"]), (1, 0, 1, 0))
        self.assertEqual(rep_r["players"]["1"]["economy"]["refund"]["wood"], exp_ren_refund)

        # Part C: Producer `cancel_job(target=1)` (non-zero index) + lethal ram destruction in same step().
        w_q = World(
            Grid.plain(24, 16),
            [Slot(1, age=3, stock=(500, 500, 500, 0)), Slot(2, age=3)],
            seed=29,
            rules=STANDARD_RULES,
            systems={"construction": {}},
            trace=True,
        )
        w_q.spawn(1, "house", (4, 4))
        bar = w_q.spawn(1, "barracks", (10.5, 8.5), hp=50)
        ram = w_q.spawn(2, "ram", (12.5, 8.5))
        _issue_ok(self, w_q, {1: [Order(bar, "train", item="militia")]})       # (60, 0, 20, 0), pop=1
        _issue_ok(self, w_q, {1: [Order(bar, "train", item="spearman")]})      # (35, 25, 0, 0), pop=1
        _issue_ok(self, w_q, {1: [Order(bar, "research", item="pikes")]})      # (160, 0, 90, 0), pop=0
        _issue_ok(self, w_q, {2: [Order(ram, "attack", w_q.contact_id(2, bar))]})
        self.assertEqual(w_q.players[1].reserved, 2)

        w_q.step({1: [Order(bar, "cancel_job", target=1)]})
        _assert_tick_invariants(self, w_q)
        self.assertNotIn(bar, w_q.units)
        self.assertEqual(w_q.players[1].reserved, 0)
        self.assertEqual(w_q.losses[1, "barracks"], 1)
        # Only spearman (35f, 25w) refunded; militia (60f, 20g) and pikes (160f, 90g) interrupted without refund.
        self.assertEqual(w_q.players[1].stock, [500 - 220, 500, 500 - 110, 0])
        rep_q = _summarize_roundtrip(self, w_q)
        q_econ = rep_q["players"]["1"]["economy"]
        self.assertEqual(q_econ["refund"]["food"], 35)
        self.assertEqual(q_econ["refund"]["wood"], 25)
        self.assertEqual(q_econ["interrupted"]["food"], 220)
        self.assertEqual(q_econ["interrupted"]["gold"], 110)

    def test_damaged_transport_repaired_under_fire_with_scarce_wood_same_tick_board_and_sink(self):
        # Damaged transport (100 max HP, cost 125 wood) carries 1 knight + 1 cargo-holding villager,
        # repaired on shore by 2 villagers with only 2 wood while 2 enemy war_galleys fire volleys.
        # On the exact sinking tick, a 3rd passenger boards and both galleys' lethal bolts land.
        w = World(
            Grid.plain(24, 16, water_y=10),
            [Slot(1, age=3, stock=(0, 2, 0, 0)), Slot(2, age=3)],
            seed=31,
            rules=STANDARD_RULES,
            systems={"construction": {}},
            trace=True,
        )
        ship = w.spawn(1, "transport", (12.5, 10.5), hp=25)
        v_cargo = w.spawn(1, "villager", (12.5, 9.5))
        berry = w.resource("food", (12.5, 8.5), 20)
        k1 = w.spawn(1, "knight", (13.5, 9.5))
        k_late = w.spawn(1, "knight", (12.5, 9.5))
        vr1 = w.spawn(1, "villager", (11.5, 9.5))
        vr2 = w.spawn(1, "villager", (13.5, 9.5))
        g1 = w.spawn(2, "war_galley", (12.5, 14.5))
        g2 = w.spawn(2, "war_galley", (13.5, 14.5))

        # Let v_cargo collect food cargo while k1 boards the transport, then board v_cargo.
        _issue_ok(self, w, {
            1: [Order(v_cargo, "gather", w.resource_handle(1, berry)), Order(k1, "board", ship)]
        })
        while w.units[v_cargo].cargo == 0:
            w.step()
            _assert_tick_invariants(self, w)
        held_food = w.units[v_cargo].cargo
        self.assertGreater(held_food, 0)
        _issue_ok(self, w, {1: [Order(v_cargo, "board", ship)]})
        while w.units[v_cargo].inside != ship:
            w.step()
            _assert_tick_invariants(self, w)
        self.assertEqual(w.units[ship].capacity_used, 2)

        # Start multi-worker shore repair under two-galley fire until ship is one volley from sinking.
        _issue_ok(self, w, {
            1: [Order(vr1, "repair", ship), Order(vr2, "repair", ship)],
            2: [Order(g1, "attack", w.contact_id(2, ship)), Order(g2, "attack", w.contact_id(2, ship))],
        })
        # Step until two non-zero-damage shots are due on the same tick and lethal against remaining HP.
        # War galley deals (7 + 9 - 4) = 12 per hit against transport (shield 4) -> 2 hits = 24 damage.
        while True:
            hitting = [s for s in w.shots if s.target == ship and s.damage > 0]
            due_groups = Counter(s.due for s in hitting)
            lethal_due = next(
                (
                    due
                    for due, cnt in due_groups.items()
                    if cnt >= 2
                    and sum(s.damage for s in hitting if s.due == due) > w.units[ship].hp + 1.0
                ),
                None,
            )
            if lethal_due is not None and w.tick + 1 == lethal_due:
                break
            w.step()
            _assert_tick_invariants(self, w)
            self.assertIn(ship, w.units)

        pop_before = w.players[1].pop
        # On the exact sinking tick, k_late boards the transport in plan() right before both bolts land!
        w.step({1: [Order(k_late, "board", ship)]})
        _assert_tick_invariants(self, w)

        # Ship + all 3 passengers (including v_cargo and same-tick boarder k_late) removed once each.
        for uid in (ship, k1, v_cargo, k_late):
            self.assertNotIn(uid, w.units)
        self.assertEqual(w.players[1].pop, pop_before - 4)
        self.assertEqual(w.losses[1, "transport"], 1)
        self.assertEqual(w.losses[1, "knight"], 2)
        self.assertEqual(w.losses[1, "villager"], 1)
        self.assertEqual(w.construction.state()["repair"], {})
        self.assertEqual(w.units[vr1].order.verb, "idle")
        self.assertEqual(w.units[vr2].order.verb, "idle")
        self.assertEqual(w.counts["repair_paid"], 2)
        self.assertEqual(w.counts["repair_halted"], 2)
        self.assertEqual(w.players[1].totals["spent"][1], 2)
        self.assertEqual(w.players[1].stock, [0, 0, 0, 0])

        # Verify simultaneous multi-shot overkill on the sinking tick without double death.
        sink_dmg = [e for e in w.events if e["tick"] == w.tick and e["event"] == "damage" and e["target"] == ship]
        self.assertEqual(len(sink_dmg), 2)
        self.assertGreater(sink_dmg[0]["damage"], 0.0)
        self.assertEqual(sink_dmg[1]["damage"], 0.0)
        self.assertGreater(sink_dmg[1]["overkill"], 0.0)

        rep = _summarize_roundtrip(self, w)
        p1 = rep["players"]["1"]
        self.assertEqual(p1["economy"]["cargo_lost"]["food"], held_food)
        self.assertEqual(p1["economy"]["spent_by_category"]["repair"]["wood"], w.players[1].totals["spent"][1])
        self.assertEqual(p1["carriers"]["boarded"], 3)
        self.assertEqual(p1["carriers"]["carrier_lost_deaths"], 3)
        self.assertEqual(p1["carriers"]["carrier_lost_by_kind"], {"knight": 2, "villager": 1})
        self.assertEqual(len(p1["carriers"]["destroyed_carriers"]), 1)
        self.assertEqual(p1["carriers"]["destroyed_carriers"][0]["passengers_lost"], 3)
        self.assertEqual(p1["combat"]["deaths"]["by_reason"], {"carrier_lost": 3, "combat": 1})

    def test_transport_partial_unload_on_sink_tick_and_splash_kills_repair_target_and_worker(self):
        # Part A: Damaged transport carrying 3 knights sits at a shoreline walled off except for 1 tile.
        # Issuing `unload` on the exact sinking tick lands 1 survivor and loses the 2 trapped riders.
        w_tr = World(
            Grid.plain(24, 16, water_y=10),
            [Slot(1, age=3, stock=(0, 50, 0, 0)), Slot(2, age=3)],
            seed=37,
            rules=STANDARD_RULES,
            systems={"construction": {}},
            trace=True,
        )
        ship = w_tr.spawn(1, "transport", (12.5, 10.5), hp=12)
        riders = [w_tr.spawn(1, "knight", (12.5, 9.5)) for _ in range(3)]
        _issue_ok(self, w_tr, {1: [Order(r, "board", ship) for r in riders]})
        w_tr.step()
        _assert_tick_invariants(self, w_tr)
        self.assertEqual(w_tr.units[ship].capacity_used, 3)

        # Leave only land cell (12, 9) open along the reachable shore.
        for x in range(10, 16):
            for y in range(7, 10):
                if (x, y) == (12, 9):
                    continue
                w_tr.spawn(1, "wall", (x + 0.5, y + 0.5))

        g1 = w_tr.spawn(2, "war_galley", (12.5, 14.5))
        g2 = w_tr.spawn(2, "war_galley", (13.5, 14.5))
        _issue_ok(self, w_tr, {
            2: [Order(g1, "attack", w_tr.contact_id(2, ship)), Order(g2, "attack", w_tr.contact_id(2, ship))]
        })
        while not any(s.target == ship and s.damage >= w_tr.units[ship].hp for s in w_tr.shots):
            w_tr.step()
            _assert_tick_invariants(self, w_tr)
        due = min(s.due for s in w_tr.shots if s.target == ship and s.damage >= w_tr.units[ship].hp)
        while w_tr.tick + 1 < due:
            w_tr.step()
            _assert_tick_invariants(self, w_tr)

        w_tr.step({1: [Order(ship, "unload")]})
        _assert_tick_invariants(self, w_tr)
        alive_riders = [r for r in riders if r in w_tr.units]
        self.assertNotIn(ship, w_tr.units)
        self.assertEqual(len(alive_riders), 1)
        self.assertEqual(w_tr.units[alive_riders[0]].inside, 0)
        self.assertEqual(w_tr.losses[1, "transport"], 1)
        self.assertEqual(w_tr.losses[1, "knight"], 2)

        rep_tr = _summarize_roundtrip(self, w_tr)
        c1 = rep_tr["players"]["1"]["carriers"]
        self.assertEqual(c1["boarded"], 3)
        self.assertEqual(c1["unloaded"], 1)
        self.assertEqual(c1["currently_inside"], 0)
        self.assertEqual(c1["carrier_lost_deaths"], 2)
        self.assertEqual(c1["destroyed_carriers"][0]["passengers_lost"], 2)

        # Part B: Battlefield mangonel splash kills BOTH a damaged house and a repairing villager
        # on the exact same tick that `repair_paid` is emitted, while a second villager outside
        # splash radius survives and is idled by on_death cleanup.
        w_sp = World(
            Grid.plain(24, 16),
            [Slot(1, age=3, stock=(0, 10, 0, 0)), Slot(2, age=3)],
            seed=41,
            rules=STANDARD_RULES,
            systems={
                "construction": {},
                "battlefield": {"weapons": {"mangonel": {"radius": 1.8, "falloff": "flat"}}},
            },
            trace=True,
        )
        house = w_sp.spawn(1, "house", (12, 8), hp=10)
        v_near = w_sp.spawn(1, "villager", (10.5, 8.0), hp=10)   # distance 1.5 from aim (12,8) -> in splash
        v_far = w_sp.spawn(1, "villager", (10.5, 6.5), hp=25)    # distance ~2.12 from (12,8) -> out of splash, in repair range
        m2 = w_sp.spawn(2, "mangonel", (18.5, 8.0))
        _issue_ok(self, w_sp, {2: [Order(m2, "attack", w_sp.contact_id(2, house))]})
        while not any(s.source == m2 for s in w_sp.shots):
            w_sp.step()
            _assert_tick_invariants(self, w_sp)
        impact_due = next(s.due for s in w_sp.shots if s.source == m2)
        while w_sp.tick + 1 < impact_due:
            w_sp.step()
            _assert_tick_invariants(self, w_sp)

        # Start repair on the exact impact tick so `repair_paid` and splash deaths share the same tick.
        w_sp.step({1: [Order(v_near, "repair", house), Order(v_far, "repair", house)]})
        _assert_tick_invariants(self, w_sp)

        self.assertNotIn(house, w_sp.units)
        self.assertNotIn(v_near, w_sp.units)
        self.assertIn(v_far, w_sp.units)
        self.assertEqual(w_sp.units[v_far].order.verb, "idle")
        self.assertEqual(w_sp.construction.state()["repair"], {})
        self.assertEqual(w_sp.counts["repair_paid"], 1)
        self.assertEqual(w_sp.losses[1, "house"], 1)
        self.assertEqual(w_sp.losses[1, "villager"], 1)

        impact_events = [e["event"] for e in w_sp.events if e["tick"] == impact_due]
        self.assertIn("repair_paid", impact_events)
        self.assertEqual(impact_events.count("death"), 2)
        self.assertLess(impact_events.index("repair_paid"), impact_events.index("death"))

        rep_sp = _summarize_roundtrip(self, w_sp)
        self.assertEqual(rep_sp["players"]["1"]["economy"]["spent_by_category"]["repair"]["wood"], 1)
        self.assertGreater(rep_sp["players"]["2"]["combat"]["damage_dealt"]["splash"]["actual"], 0)


if __name__ == "__main__":
    unittest.main()
