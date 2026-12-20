"""Regression tests for dropoff recovery and zero-footprint (mobile) depot routing.

Covers the two defects recorded in docs/delivery-topology.md: stale blocked state
after an immediate delivery, and zero-footprint depots behind walls or across
diagonal pinches. Reachability is cross-checked against the independent
4-neighbor oracle of ``test_delivery_topology``.
"""
from __future__ import annotations

from math import floor, hypot
import random
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.accounting import summarize
from sim.economy import audit
from sim.rules import Spec
from sim.tests.test_delivery_topology import (
    STD, SYN, _deliveries, _independent_bfs_oracle, _issue_ok, _verify_gather_and_return_against_oracle,
)

FP0 = Rules("dropoff-recovery-fp0", specs=[
    Spec("cart", hp=150, speed=1.0, sight=12.0, medium="land", footprint=0, radius=0.4, pop=0,
         group="worker", accepts=("wood",)),
    Spec("raft", hp=150, sight=12.0, medium="water", footprint=0, radius=0.4, pop=0,
         group="ship", accepts=("food",)),
    Spec("wall", hp=150, sight=2.0, medium="land", footprint=1, pop=0, group="building"),
    Spec("worker", hp=32, speed=2.0, sight=12.0, medium="land", radius=0.25, group="worker",
         gathers=("wood",), capacity=4),
    Spec("boat", hp=40, speed=2.0, sight=12.0, medium="water", radius=0.4, group="ship",
         gathers=("food",), capacity=4),
], rates={"food": 4.0, "wood": 4.0, "gold": 1.0, "stone": 1.0})


def _stuck(w, pid=1):
    return summarize(w)["players"][str(pid)]["idle_and_stuck"]


def _run(w, ticks, until=None):
    for _ in range(ticks):
        w.step()
        audit(w)
        if until is not None and until():
            return True
    return until is None


class DropoffRecoveryTests(unittest.TestCase):
    def _assert_recovered(self, w, uid, kind):
        """After the first delivery: no stale blocked state, and gathering continues."""
        u = w.units[uid]
        self.assertEqual((u.blocked, u.path_goal), (0, ()))
        onsets = w.counts["blocked"]
        self.assertTrue(_run(w, 400, lambda: len(_deliveries(w, uid)) >= 2), "second trip never delivered")
        stuck = _stuck(w)
        self.assertEqual((stuck["end_blocked_units"], stuck["end_stranded_gatherers"]), (0, 0))
        self.assertEqual(w.counts["blocked"], onsets)
        self.assertTrue(summarize(w)["reconciliation"]["ok"])
        self.assertEqual(u.order.verb, "gather")
        self.assertIn(u.cargo_kind, ("", kind))

    def test_land_recovery_by_adjacent_new_depot(self):
        # Defect 1, land, public rules: the depot across the channel is unreachable.
        w = World(Grid(["." * 6 + "~" + "." * 8] * 8), [Slot(1, age=3, stock=(0, 200, 0, 0))],
                  rules=STD, hz=4, limit_s=200, trace=True)
        w.spawn(1, "lumber_camp", (8, 4))
        v = w.spawn(1, "villager", (3.5, 4.5))
        b = w.spawn(1, "villager", (2.5, 2.5))
        tree = w.resource("wood", (3.2, 4.5), 100)
        _issue_ok(self, w, {1: [Order(v, "gather", w.resource_handle(1, tree))]})
        self.assertTrue(_run(w, 200, lambda: w.counts["blocked"]))
        self.assertEqual(w.units[v].path_goal[0], "dropoff_blocked")
        _issue_ok(self, w, {1: [Order(b, "build", point=(5, 5), item="lumber_camp")]})
        self.assertTrue(_run(w, 400, lambda: w.counts["delivery"]))
        self.assertEqual(_stuck(w)["end_blocked_units"], 0)
        self._assert_recovered(w, v, "wood")

    def test_water_recovery_after_wall_removed(self):
        # Defect 1, water: an enemy sea wall seals the strait between boat and dock;
        # once destroyed the boat delivers in place, without any travel() reset.
        w = World(Grid(["~~~.~~~", "~~~~~~~", "~~~.~~~"]), [Slot(1, age=3), Slot(2, age=3)],
                  rules=SYN, hz=4, limit_s=100, trace=True)
        w.spawn(1, "dock1", (2.5, 1.5))
        plug = w.spawn(2, "sea_wall", (3.5, 1.5))
        boat = w.spawn(1, "boat", (4.2, 1.5))
        fish = w.resource("food", (4.6, 1.5), 40, medium="water")
        _issue_ok(self, w, {1: [Order(boat, "gather", w.resource_handle(1, fish))]})
        self.assertTrue(_run(w, 40, lambda: w.counts["blocked"]))
        _run(w, 4)
        self.assertGreater(w.units[boat].blocked, 1)
        w.kill(w.units[plug], 0, "combat")
        self.assertTrue(_run(w, 20, lambda: w.counts["delivery"]))
        self.assertEqual(w.units[boat].pos, (4.2, 1.5))
        self._assert_recovered(w, boat, "food")

    def test_zero_footprint_wall_and_diagonal_pinch(self):
        # Defect 2a: reachable cart behind an enemy wall corner must be delivered to.
        w = World(Grid.plain(8, 8), [Slot(1, age=3), Slot(2, age=3)], rules=FP0, hz=4, limit_s=100, trace=True)
        cart = w.spawn(1, "cart", (4.5, 2.5))
        w.spawn(2, "wall", (4.5, 3.5))
        u = w.spawn(1, "worker", (3.5, 5.5))
        n = w.resource("wood", (3.5, 5.5), 4)
        _issue_ok(self, w, {1: [Order(u, "gather", w.resource_handle(1, n))]})
        _verify_gather_and_return_against_oracle(self, w, u, "wood", expected_reachable=True, label="2a")
        self.assertEqual(_deliveries(w, u)[0]["target"], cart)

        # Defect 2b: a sealed cart reachable only across a diagonal neither wins
        # nor hides a farther reachable cart; alone, it reports blocked once.
        rows = ["........", "........", "....#...", "...#.#..", "....#...", "........", "........", "........"]
        for far in (True, False):
            w = World(Grid(rows), [Slot(1, age=3)], rules=FP0, hz=4, limit_s=100, trace=True)
            sealed = w.spawn(1, "cart", (4.5, 3.5))
            other = w.spawn(1, "cart", (1.5, 6.5)) if far else None
            u = w.spawn(1, "worker", (5.5, 4.5))
            n = w.resource("wood", (5.5, 4.5), 4)
            _issue_ok(self, w, {1: [Order(u, "gather", w.resource_handle(1, n))]})
            _verify_gather_and_return_against_oracle(self, w, u, "wood", expected_reachable=far, label=f"2b far={far}")
            if far:
                self.assertEqual(_deliveries(w, u)[0]["target"], other)
                continue
            # The blocked cache is keyed on the cart's cell: relocate the cart
            # (as a carrier unload would) to an open reachable cell.
            w.units[sealed].x, w.units[sealed].y = 2.5, 5.5
            self.assertTrue(_run(w, 40, lambda: w.counts["delivery"]))
            self.assertEqual(w.units[u].blocked, 0)

    def test_moving_cart_is_followed_without_teleport(self):
        w = World(Grid.plain(12, 6), [Slot(1, age=3)], rules=FP0, hz=4, limit_s=100, trace=True)
        cart = w.spawn(1, "cart", (2.5, 1.5))
        u = w.spawn(1, "worker", (9.5, 4.5))
        n = w.resource("wood", (9.5, 4.5), 8)
        _issue_ok(self, w, {1: [Order(u, "gather", w.resource_handle(1, n))]})
        self.assertTrue(_run(w, 40, lambda: w.units[u].returning))
        _issue_ok(self, w, {1: [Order(cart, "move", point=(6.5, 1.5))]})
        prev = w.units[u].pos
        for _ in range(60):
            w.step()
            audit(w)
            pos = w.units[u].pos
            self.assertLessEqual(hypot(pos[0] - prev[0], pos[1] - prev[1]), 2.0 / 4 + 1e-6)
            prev = pos
            if _deliveries(w, u):
                break
        ev = _deliveries(w, u)[0]
        c = w.units[cart]
        self.assertEqual(ev["target"], cart)
        self.assertGreater(c.x, 2.5)
        self.assertLessEqual(hypot(prev[0] - c.x, prev[1] - c.y) - 0.65, 0.85 + 1e-9)

    def test_zero_footprint_seeded_oracle_and_mirror(self):
        counts = {"layouts": 0, "reachable": 0, "blocked": 0, "mirrored": 0}
        for seed in (20261224, 20261225):
            rng = random.Random(seed)
            for _ in range(12):
                rows = ["".join("#" if rng.random() < 0.3 else "." for _ in range(8)) for _ in range(8)]
                free = [(x, y) for y in range(8) for x in range(8) if rows[y][x] == "."]
                rng.shuffle(free)
                start, carts, walls = free[0], free[1:1 + rng.choice((1, 2))], free[3:3 + rng.randrange(3)]
                results = []
                for sign in (1, -1):
                    fx = (lambda x: x) if sign == 1 else (lambda x: 7 - x)
                    grid = rows if sign == 1 else [r[::-1] for r in rows]
                    w = World(Grid(grid), [Slot(1, age=3, facing=sign), Slot(2, age=3)], rules=FP0,
                              hz=4, limit_s=100, trace=True)
                    ids = [w.spawn(1, "cart", (fx(x) + 0.5, y + 0.5)) for x, y in carts]
                    for x, y in walls:
                        w.spawn(2, "wall", (fx(x) + 0.5, y + 0.5))
                    u = w.spawn(1, "worker", (fx(start[0]) + 0.5, start[1] + 0.5))
                    n = w.resource("wood", w.units[u].pos, 4)
                    _issue_ok(self, w, {1: [Order(u, "gather", w.resource_handle(1, n))]})
                    ok, _, dels = _verify_gather_and_return_against_oracle(
                        self, w, u, "wood", gather_limit=40, return_limit=160, label=f"{seed} {rows} {sign}")
                    target = ids.index(dels[0]["target"]) if dels else None
                    results.append((ok, target, dels[0]["tick"] if dels else None, w.counts["blocked"]))
                self.assertEqual(results[0], results[1], f"mirror mismatch {seed} {rows}")
                counts["layouts"] += 1
                counts["mirrored"] += 1
                counts["reachable" if results[0][0] else "blocked"] += 1
        self.assertEqual(counts["layouts"], 24)
        self.assertGreater(counts["reachable"], 0)
        self.assertGreater(counts["blocked"], 0)


if __name__ == "__main__":
    unittest.main()
