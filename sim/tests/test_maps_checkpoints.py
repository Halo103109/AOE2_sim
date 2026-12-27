"""Map CLI checkpoint retention across Studio tape thinning."""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from sim.maps.diagnostics import _RequestedPoint
from sim.studio.branch import Point, Points


def fake(battle):
    tick = battle.world.tick
    return Point(tick, f"{tick:x}", bytes(battle.size))


class CheckpointTests(unittest.TestCase):
    def stream(self, *, budget=500, limit=6):
        self.enterContext(patch("sim.studio.branch.freeze", fake))
        self.enterContext(patch("sim.maps.diagnostics.freeze", fake))
        b = SimpleNamespace(closed=False, world=SimpleNamespace(tick=0), size=10,
                            s=SimpleNamespace(mode="match"))
        return b, Points(b, budget=budget, limit=limit)

    def test_off_stride_checkpoint_retains_state_when_periodic_points_are_thinned(self):
        for limit, budget in ((256, 240), (16, 100000)):
            with self.subTest(limit=limit, budget=budget):
                battle, points = self.stream(budget=budget, limit=limit)
                for tick in (*range(64, 2400, 64), 2400, *range(2432, 10800, 64)):
                    battle.world.tick = tick
                    points.capture(battle)
                    if tick == 2400:
                        points = _RequestedPoint(points, battle)
                battle.world.tick = 10800
                points.capture(battle, True)
                self.assertEqual(points.ticks, sorted(set(points.ticks)))
                self.assertEqual((points.ticks[0], points.ticks[-1]), (0, 10800))
                self.assertIn(2400, points.ticks)
                self.assertEqual(points.rows[points.ticks.index(2400)], Point(2400, "960", bytes(10)))
                self.assertLessEqual(len(points.rows), limit)
                self.assertLessEqual(sum(len(row.blob) for row in points.rows), budget)

    def test_one_copy_on_stride_and_no_more_than_one_reserved_slot(self):
        battle, points = self.stream(limit=3)
        battle.world.tick = 64
        points.capture(battle)
        sample = points.rows[-1]
        pinned = _RequestedPoint(points, battle)
        self.assertIs(pinned.rows[-1], sample)
        self.assertEqual(points.ticks, [0])
        self.assertEqual(points.limit, 2)
        self.assertEqual(points.budget, 490)
        for tick in range(128, 1025, 64):
            battle.world.tick = tick
            pinned.capture(battle)
        pinned.capture(battle, True)
        self.assertEqual(pinned.ticks, [0, 64, 1024])
        self.assertIs(pinned.rows[1], sample)

    def test_do_not_publish_a_substitute_when_state_will_not_fit(self):
        battle, points = self.stream(budget=17)
        battle.world.tick = 17
        with self.assertRaisesRegex(ValueError, "指定恢复点和起点"):
            _RequestedPoint(points, battle)
        battle, points = self.stream(budget=29)
        battle.world.tick = 17
        kept = _RequestedPoint(points, battle)
        battle.world.tick = 33
        kept.capture(battle, True)
        with self.assertRaisesRegex(ValueError, "指定恢复点与首尾"):
            _ = kept.rows
