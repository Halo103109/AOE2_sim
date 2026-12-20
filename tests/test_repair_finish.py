"""Tests for order-independent multi-worker repair completion, same-tick hits, and isolation."""
from __future__ import annotations

from fractions import Fraction
from math import ceil
from pathlib import Path
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.accounting import summarize
from sim.economy import audit

STANDARD_RULES = Rules.load(Path(__file__).resolve().parents[1] / "standard.json")


def _issue_ok(tc: unittest.TestCase, world: World, intents: dict[int, list[Order]]) -> None:
    receipts = world.issue(intents)
    tc.assertFalse(any(reason for _, _, reason in receipts), receipts)


def _assert_clean_accounting(tc: unittest.TestCase, world: World) -> dict:
    audit(world)
    rep = summarize(world)
    tc.assertTrue(rep["reconciliation"]["ok"], rep["reconciliation"]["errors"])
    return rep


class RepairFinishConsistencyTest(unittest.TestCase):
    def test_minimal_repro_same_tick_finish_under_fire_is_order_independent(self):
        # House: 550 HP, 25 wood -> full repair = 12.5 wood -> 1 wood covers 44 HP.
        # Single-tick repair rate: worker 0 = 3.125 HP, worker 1 = 1.5625 HP, worker 2 = 1.5625 HP.
        # Militia deals 4 damage in combat.resolve() on the same tick.
        results = {}
        for label, start_hp, swap in (
            ("va_finishes_first", 548.0, False),
            ("va_finishes_first_swapped", 548.0, True),
            ("vb_finishes_second", 546.0, False),
            ("vb_finishes_second_swapped", 546.0, True),
        ):
            with self.subTest(case=label):
                w = World(
                    Grid.plain(24, 16),
                    [Slot(1, age=3, stock=(0, 10, 0, 0)), Slot(2, age=3)],
                    rules=STANDARD_RULES,
                    systems={"construction": {}},
                    trace=True,
                )
                house = w.spawn(1, "house", (12, 8), hp=start_hp)
                if swap:
                    vb = w.spawn(1, "villager", (10.5, 7.5))
                    va = w.spawn(1, "villager", (10.5, 8.0))
                else:
                    va = w.spawn(1, "villager", (10.5, 8.0))
                    vb = w.spawn(1, "villager", (10.5, 7.5))
                militia = w.spawn(2, "militia", (13.5, 8.0))

                orders = [Order(vb, "repair", house), Order(va, "repair", house)] if swap else [
                    Order(va, "repair", house),
                    Order(vb, "repair", house),
                ]
                _issue_ok(self, w, {
                    1: orders,
                    2: [Order(militia, "attack", w.contact_id(2, house))],
                })

                w.step()
                s1 = (
                    w.units[house].hp,
                    w.players[1].stock[1],
                    w.units[va].order.verb,
                    w.units[vb].order.verb,
                    w.counts["repaired"],
                    w.counts["repair_paid"],
                )
                self.assertEqual(s1, (546.0, 9, "idle", "idle", 1, 1))
                self.assertEqual(w.construction.state()["repair"], {})

                # Later ticks must not auto-restart finished repair after same-tick damage.
                w.step()
                w.step()
                s3 = (
                    w.units[house].hp,
                    w.players[1].stock[1],
                    w.units[va].order.verb,
                    w.units[vb].order.verb,
                    w.counts["repaired"],
                    w.counts["repair_paid"],
                )
                self.assertEqual(s3, (546.0, 9, "idle", "idle", 1, 1))
                self.assertEqual(w.construction.state()["repair"], {})
                rep = _assert_clean_accounting(self, w)
                self.assertEqual(rep["players"]["1"]["economy"]["spent_by_category"]["repair"]["wood"], 1)
                results[label] = (s1, s3)

        self.assertEqual(len(set(results.values())), 1)

        # Three workers where middle worker finishes: earlier worker (already healed) and later
        # worker (not yet processed in this tick) both return to idle immediately.
        for order_tag, positions in (
            ("abc", ((10.5, 8.0), (10.5, 7.5), (10.5, 8.5))),
            ("cba", ((10.5, 8.5), (10.5, 7.5), (10.5, 8.0))),
        ):
            with self.subTest(three_workers=order_tag):
                w = World(
                    Grid.plain(24, 16),
                    [Slot(1, age=3, stock=(0, 10, 0, 0)), Slot(2, age=3)],
                    rules=STANDARD_RULES,
                    systems={"construction": {}},
                    trace=True,
                )
                house = w.spawn(1, "house", (12, 8), hp=546.0)  # missing 4.0 -> 2nd worker finishes
                vids = [w.spawn(1, "villager", pos) for pos in positions]
                militia = w.spawn(2, "militia", (13.5, 8.0))
                _issue_ok(self, w, {
                    1: [Order(vid, "repair", house) for vid in vids],
                    2: [Order(militia, "attack", w.contact_id(2, house))],
                })
                w.step()
                for vid in vids:
                    self.assertEqual(w.units[vid].order.verb, "idle")
                self.assertEqual(w.units[house].hp, 546.0)
                self.assertEqual(w.players[1].stock[1], 9)
                self.assertEqual(w.counts["repaired"], 1)
                self.assertEqual(w.counts["repair_paid"], 1)
                w.step()
                self.assertEqual(w.players[1].stock[1], 9)
                self.assertEqual(w.units[house].hp, 546.0)
                _assert_clean_accounting(self, w)

    def test_swapped_walking_and_in_range_workers_finish_under_fire(self):
        # One worker is walking (out of repair_range), one is in range and finishes on tick 1
        # (and again on tick 2 after an earlier walking tick) while militia hits in the same tick.
        for start_hp, finish_ticks in ((548.0, 1), (545.0, 2)):
            snapshots = []
            for walk_first in (True, False):
                with self.subTest(start_hp=start_hp, walk_first=walk_first):
                    w = World(
                        Grid.plain(24, 16),
                        [Slot(1, age=3, stock=(0, 10, 0, 0)), Slot(2, age=3)],
                        rules=STANDARD_RULES,
                        systems={"construction": {}},
                        trace=True,
                    )
                    house = w.spawn(1, "house", (12, 8), hp=start_hp)
                    if walk_first:
                        v_walk = w.spawn(1, "villager", (5.5, 8.0))
                        v_near = w.spawn(1, "villager", (10.5, 8.0))
                    else:
                        v_near = w.spawn(1, "villager", (10.5, 8.0))
                        v_walk = w.spawn(1, "villager", (5.5, 8.0))
                    militia = w.spawn(2, "militia", (13.5, 8.0))

                    _issue_ok(self, w, {1: [Order(v_walk, "repair", house), Order(v_near, "repair", house)]})
                    if finish_ticks == 2:
                        w.step()
                        self.assertEqual(w.units[v_walk].order.verb, "repair")
                        self.assertEqual(w.units[v_near].order.verb, "repair")
                        self.assertGreater(w.units[v_walk].x, 5.5)

                    pos_before_finish = w.units[v_walk].pos
                    _issue_ok(self, w, {2: [Order(militia, "attack", w.contact_id(2, house))]})
                    w.step()

                    # Both orders leave v_walk idle at the exact pre-finish position (no phantom step
                    # and no bogus start event with verb="idle"), and same-tick hit does not restart repair.
                    self.assertEqual(w.units[v_walk].order.verb, "idle")
                    self.assertEqual(w.units[v_near].order.verb, "idle")
                    self.assertEqual(w.units[v_walk].pos, pos_before_finish)
                    self.assertEqual(w.units[v_walk].path, [])
                    self.assertEqual(w.units[v_walk].path_goal, ())
                    self.assertFalse(any(
                        e["event"] == "start" and e["actor"] == v_walk and e["verb"] == "idle"
                        for e in w.events
                    ))
                    self.assertEqual(w.units[house].hp, 546.0)
                    self.assertEqual(w.players[1].stock[1], 9)
                    self.assertEqual(w.counts["repaired"], 1)
                    self.assertEqual(w.counts["repair_paid"], 1)
                    self.assertEqual(w.construction.state()["repair"], {})

                    w.step()
                    self.assertEqual(w.units[house].hp, 546.0)
                    self.assertEqual(w.players[1].stock[1], 9)
                    self.assertEqual(w.units[v_walk].pos, pos_before_finish)
                    _assert_clean_accounting(self, w)
                    snapshots.append((
                        w.units[house].hp,
                        w.units[v_walk].pos,
                        w.players[1].stock[1],
                        w.counts["repaired"],
                        w.counts["repair_paid"],
                    ))
            self.assertEqual(snapshots[0], snapshots[1])

    def test_legal_reissue_after_same_tick_damage_and_mid_repair_damage_unchanged(self):
        # Part A: After finishing and taking same-tick damage, players can legally re-issue repair
        # in a subsequent tick, paying ceiling cost cleanly for the new repair episode.
        w = World(
            Grid.plain(24, 16),
            [Slot(1, age=3, stock=(0, 10, 0, 0)), Slot(2, age=3)],
            rules=STANDARD_RULES,
            systems={"construction": {}},
            trace=True,
        )
        house = w.spawn(1, "house", (12, 8), hp=546.0)
        va = w.spawn(1, "villager", (10.5, 8.0))
        vb = w.spawn(1, "villager", (10.5, 7.5))
        militia = w.spawn(2, "militia", (13.5, 8.0))

        _issue_ok(self, w, {
            1: [Order(va, "repair", house), Order(vb, "repair", house)],
            2: [Order(militia, "attack", w.contact_id(2, house))],
        })
        w.step()
        self.assertEqual(w.units[house].hp, 546.0)
        self.assertEqual(w.players[1].stock[1], 9)
        self.assertEqual(w.units[va].order.verb, "idle")
        self.assertEqual(w.units[vb].order.verb, "idle")

        # Remove attacker and wait a tick: repair stays stopped until explicitly re-issued.
        w.kill(w.units[militia], 0)
        w.step()
        self.assertEqual(w.units[house].hp, 546.0)
        self.assertEqual(w.players[1].stock[1], 9)

        # Legally re-issue repair to both workers on the damaged house.
        _issue_ok(self, w, {1: [Order(va, "repair", house), Order(vb, "repair", house)]})
        w.step()
        self.assertEqual(w.units[house].hp, 550.0)
        self.assertEqual(w.players[1].stock[1], 8)
        self.assertEqual(w.units[va].order.verb, "idle")
        self.assertEqual(w.units[vb].order.verb, "idle")
        self.assertEqual(w.counts["repaired"], 2)
        self.assertEqual(w.counts["repair_paid"], 2)
        # Re-issuing on now-full house is rejected cleanly.
        self.assertEqual(w.issue({1: [Order(va, "repair", house)]})[0][2], "full_hp")
        rep = _assert_clean_accounting(self, w)
        self.assertEqual(rep["players"]["1"]["economy"]["spent_by_category"]["repair"]["wood"], 2)

        # Part B: Mid-repair damage before reaching full HP keeps all workers repairing on a single
        # ledger and preserves exact multi-worker ceiling billing.
        w2 = World(
            Grid.plain(24, 16),
            [Slot(1, age=3, stock=(0, 50, 0, 0)), Slot(2, age=3)],
            rules=STANDARD_RULES,
            systems={"construction": {}},
            trace=True,
        )
        h2 = w2.spawn(1, "house", (12, 8), hp=500.0)  # missing 50 HP
        v1 = w2.spawn(1, "villager", (10.5, 8.0))
        v2 = w2.spawn(1, "villager", (10.5, 7.5))
        m2 = w2.spawn(2, "militia", (13.5, 8.0))
        _issue_ok(self, w2, {
            1: [Order(v1, "repair", h2), Order(v2, "repair", h2)],
            2: [Order(m2, "attack", w2.contact_id(2, h2))],
        })
        w2.step()  # heals 4.6875, takes 4 damage -> 500.6875 (still damaged!)
        self.assertLess(w2.units[h2].hp, 550.0)
        self.assertEqual(w2.units[v1].order.verb, "repair")
        self.assertEqual(w2.units[v2].order.verb, "repair")
        self.assertIn(str(h2), w2.construction.state()["repair"])

        w2.kill(w2.units[m2], 0)
        while w2.units[h2].hp < 550.0:
            w2.step()
        # Both workers are immediately idle on the exact completion tick.
        self.assertEqual(w2.units[h2].hp, 550.0)
        self.assertEqual(w2.units[v1].order.verb, "idle")
        self.assertEqual(w2.units[v2].order.verb, "idle")
        self.assertEqual(w2.counts["repaired"], 1)
        expected_wood = ceil(Fraction(25) * Fraction(1, 2) * Fraction(54, 550))  # 50 + 4 dmg -> 2 wood
        self.assertEqual(50 - w2.players[1].stock[1], expected_wood)
        _assert_clean_accounting(self, w2)

    def test_same_seat_multi_target_other_orders_and_caches_isolated(self):
        w = World(
            Grid.plain(32, 20),
            [
                Slot(1, age=3, stock=(200, 200, 0, 0)),
                Slot(2, age=3, stock=(0, 50, 0, 0)),
                Slot(3, age=3),
            ],
            rules=STANDARD_RULES,
            systems={"construction": {}},
            trace=True,
        )
        # Target A: 3 in-range workers heal 6.25 HP on tick 1 (540 -> 546.25), then remaining 2
        # in-range workers heal 3.75 HP on tick 2 to reach 550.0 under fire.
        house_a = w.spawn(1, "house", (12, 8), hp=540.0)
        va1 = w.spawn(1, "villager", (10.5, 8.0))
        va2 = w.spawn(1, "villager", (10.5, 7.5))
        va_walk = w.spawn(1, "villager", (5.5, 8.0))
        v_reassigned = w.spawn(1, "villager", (10.5, 8.5))

        # Target B on the SAME seat: stays damaged well below max HP.
        house_b = w.spawn(1, "house", (12, 14), hp=400.0)
        vb1 = w.spawn(1, "villager", (10.5, 14.0))
        vb2 = w.spawn(1, "villager", (10.5, 13.5))
        vb_walk = w.spawn(1, "villager", (4.5, 14.0))

        # Other active commands on the SAME seat: move, finish, gather.
        v_move = w.spawn(1, "villager", (2.5, 3.5))
        v_finish = w.spawn(1, "villager", (18.5, 14.0))
        berry = w.resource("food", (22.5, 14.0), 100)
        v_gather = w.spawn(1, "villager", (21.5, 14.0))

        # Another seat repairing its own building.
        house_s2 = w.spawn(2, "house", (26, 8), hp=450.0)
        vs2 = w.spawn(2, "villager", (24.5, 8.0))

        # Enemy militia ready to hit house_a on tick 2.
        militia = w.spawn(3, "militia", (13.5, 8.0))

        _issue_ok(self, w, {
            1: [
                Order(va1, "repair", house_a),
                Order(va2, "repair", house_a),
                Order(va_walk, "repair", house_a),
                Order(v_reassigned, "repair", house_a),
                Order(vb1, "repair", house_b),
                Order(vb2, "repair", house_b),
                Order(vb_walk, "repair", house_b),
                Order(v_move, "move", point=(25.5, 3.5)),
                Order(v_finish, "build", point=(20, 14), item="house"),
                Order(v_gather, "gather", w.resource_handle(1, berry)),
            ],
            2: [Order(vs2, "repair", house_s2)],
        })
        foundation = next(u.id for u in w.units.values() if u.builders_needed > 0)

        # Tick 1: house_a heals partially (540 -> 546.25); tick 2 finishes under fire.
        w.step()
        self.assertLess(w.units[house_a].hp, 550.0)
        self.assertIn(str(house_a), w.construction.state()["repair"])
        self.assertIn(str(house_b), w.construction.state()["repair"])
        self.assertIn(str(house_s2), w.construction.state()["repair"])

        # Capture cached routes and state before tick 2 completion.
        route_rev_before = w.routes[1].revision
        vb_walk_goal_before = w.units[vb_walk].path_goal
        v_move_goal_before = w.units[v_move].path_goal
        v_move_pos_before = w.units[v_move].pos
        vb_walk_pos_before = w.units[vb_walk].pos
        self.assertTrue(vb_walk_goal_before)
        self.assertTrue(v_move_goal_before)

        # Tick 2: reassign v_reassigned away from house_a to move, while house_a finishes under fire!
        _issue_ok(self, w, {
            1: [Order(v_reassigned, "move", point=(10.5, 2.5))],
            3: [Order(militia, "attack", w.contact_id(3, house_a))],
        })
        va_walk_pos_before = w.units[va_walk].pos
        v_reassigned_pos_before = w.units[v_reassigned].pos
        w.step()

        # Target A: finished and damaged on tick 2 -> all remaining target-A repairers idle.
        self.assertEqual(w.units[house_a].hp, 546.0)
        self.assertEqual(w.units[va1].order.verb, "idle")
        self.assertEqual(w.units[va2].order.verb, "idle")
        self.assertEqual(w.units[va_walk].order.verb, "idle")
        self.assertEqual(w.units[va_walk].pos, va_walk_pos_before)
        self.assertNotIn(str(house_a), w.construction.state()["repair"])

        # Reassigned worker's new move order and movement must NOT be cancelled.
        self.assertEqual(w.units[v_reassigned].order.verb, "move")
        self.assertLess(w.units[v_reassigned].y, v_reassigned_pos_before[1])

        # Target B on the same seat: completely unaffected (ledger, workers, walking cache).
        self.assertIn(str(house_b), w.construction.state()["repair"])
        self.assertLess(w.units[house_b].hp, 550.0)
        self.assertEqual(w.units[vb1].order, Order(vb1, "repair", house_b))
        self.assertEqual(w.units[vb2].order, Order(vb2, "repair", house_b))
        self.assertEqual(w.units[vb_walk].order, Order(vb_walk, "repair", house_b))
        self.assertGreater(w.units[vb_walk].x, vb_walk_pos_before[0])
        self.assertEqual(w.units[vb_walk].path_goal, vb_walk_goal_before)

        # Other commands and route cache on the same seat: untouched.
        self.assertEqual(w.units[v_move].order.verb, "move")
        self.assertGreater(w.units[v_move].x, v_move_pos_before[0])
        self.assertEqual(w.units[v_move].path_goal, v_move_goal_before)
        self.assertEqual(w.units[v_finish].order, Order(v_finish, "finish", foundation))
        self.assertEqual(w.units[v_gather].order.verb, "gather")
        self.assertEqual(w.routes[1].revision, route_rev_before)

        # Seat 2 repair: untouched.
        self.assertIn(str(house_s2), w.construction.state()["repair"])
        self.assertEqual(w.units[vs2].order, Order(vs2, "repair", house_s2))

        _assert_clean_accounting(self, w)

    def test_no_per_tick_full_scan_and_already_full_hp_idles_all_workers(self):
        # Verify _finish_repair only executes on the completion event (0 calls on non-finishing
        # ticks and 0 calls after completion).
        w = World(
            Grid.plain(24, 16),
            [Slot(1, age=3, stock=(0, 50, 0, 0)), Slot(2, age=3)],
            rules=STANDARD_RULES,
            systems={"construction": {}},
            trace=True,
        )
        house = w.spawn(1, "house", (12, 8), hp=500.0)  # missing 50 HP -> 11 ticks with 2 workers
        va = w.spawn(1, "villager", (10.5, 8.0))
        vb = w.spawn(1, "villager", (10.5, 7.5))
        _issue_ok(self, w, {1: [Order(va, "repair", house), Order(vb, "repair", house)]})

        finish_calls = 0
        orig_finish = w.construction._finish_repair

        def counted_finish(world, host, moves=None):
            nonlocal finish_calls
            finish_calls += 1
            return orig_finish(world, host, moves)

        w.construction._finish_repair = counted_finish

        for _ in range(10):
            w.step()
            self.assertLess(w.units[house].hp, 550.0)
            self.assertEqual(finish_calls, 0)

        w.step()  # 11th tick reaches 550.0
        self.assertEqual(w.units[house].hp, 550.0)
        self.assertEqual(finish_calls, 1)
        self.assertEqual(w.units[va].order.verb, "idle")
        self.assertEqual(w.units[vb].order.verb, "idle")

        for _ in range(5):
            w.step()
        self.assertEqual(finish_calls, 1)
        _assert_clean_accounting(self, w)

        # Already-full target with multiple repairers (e.g. restored before step) idles all of
        # them cleanly without emitting a spurious `repaired` event, even under same-tick damage.
        w2 = World(
            Grid.plain(24, 16),
            [Slot(1, age=3, stock=(0, 10, 0, 0)), Slot(2, age=3)],
            rules=STANDARD_RULES,
            systems={"construction": {}},
            trace=True,
        )
        h2 = w2.spawn(1, "house", (12, 8), hp=500.0)
        w1 = w2.spawn(1, "villager", (10.5, 8.0))
        w_other = w2.spawn(1, "villager", (5.5, 8.0))
        m2 = w2.spawn(2, "militia", (13.5, 8.0))
        _issue_ok(self, w2, {
            1: [Order(w1, "repair", h2), Order(w_other, "repair", h2)],
            2: [Order(m2, "attack", w2.contact_id(2, h2))],
        })
        w2.units[h2].hp = 550.0
        w2.step()
        self.assertEqual(w2.units[w1].order.verb, "idle")
        self.assertEqual(w2.units[w_other].order.verb, "idle")
        self.assertEqual(w2.units[w_other].pos, (5.5, 8.0))
        self.assertEqual(w2.counts["repaired"], 0)
        self.assertEqual(w2.counts["repair_paid"], 0)
        self.assertEqual(w2.units[h2].hp, 546.0)
        w2.step()
        self.assertEqual(w2.counts["repair_paid"], 0)
        self.assertEqual(w2.players[1].stock[1], 10)
        _assert_clean_accounting(self, w2)


if __name__ == "__main__":
    unittest.main()
