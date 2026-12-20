"""Controlled contact cases without agents, resource labels, or formation scripts."""
from functools import partial
from math import dist
import unittest
from unittest.mock import patch

from sim import Grid, Order, Slot, World, combat


class Traffic(unittest.TestCase):
    def lane(
        self, *, reverse=False, stationary=False, cross=False, enemy=False, enabled=True, unit="villager"
    ):
        axis = -1 if reverse else 1
        grid = Grid.plain(24, 14, water_y=1 if unit == "galley" else None)
        w = World(grid, [Slot(1, facing=axis), Slot(2, facing=-axis)], hz=4)

        def reflect(x, y):
            return (24 - x if reverse else x, y)

        start, end = reflect(6.5, 6.5), reflect(13.5, 6.5)
        stop = reflect(10, 6.5)
        other, goal = (reflect(10, 3), reflect(10, 10)) if cross else (end, start)
        side = 2 if enemy else 1
        a = w.spawn(1, unit, start)
        b = w.spawn(side, unit, stop if stationary else other)
        commands = {1: [Order(a, "move", point=end)]}
        if not stationary:
            commands.setdefault(side, []).append(Order(b, "move", point=goal))
        self.assertFalse(any(e for _, _, e in w.issue(commands)))
        history = []
        with patch.object(combat, "move", partial(combat.move, sidestep=enabled)):
            for _ in range(w.ticks(30)):
                old = {k: u.pos for k, u in w.units.items()}
                w.step()
                for uid, u in w.units.items():
                    spec = w.spec(u)
                    self.assertLessEqual(dist(u.pos, old[uid]), spec.speed / w.hz + 1e-7)
                    self.assertTrue(grid.straight(old[uid], u.pos, spec.medium))
                    self.assertTrue(grid.allows(u.pos, spec.medium))
                if stationary:
                    self.assertEqual(w.units[b].pos, stop)
                history.append(tuple(reflect(*u.pos) for u in w.units.values()))
                if all(u.order.verb == "idle" for u in w.units.values()):
                    break
        if enabled:
            self.assertEqual(w.units[a].pos, end)
            self.assertLessEqual(dist(w.units[b].pos, stop if stationary else goal), 2**-28)
        return w, history

    def test_contact_can_prevent_two_workers_passing(self):
        w, path = self.lane(enabled=False)
        self.assertEqual(len(path), 120)
        self.assertEqual(len(set(path[-40:])), 1)
        self.assertEqual(w.counts["sidestep"], 0)
        corrected, moving = self.lane()
        self.assertEqual(corrected.counts["sidestep"], 2)
        self.assertEqual(len(moving), 42)

    def test_land_water_friendly_and_opposing_reflect(self):
        for unit in ("villager", "knight", "galley"):
            for enemy in (False, True):
                with self.subTest(unit=unit, enemy=enemy):
                    a, path = self.lane(unit=unit, enemy=enemy)
                    _, mirror = self.lane(unit=unit, enemy=enemy, reverse=True)
                    self.assertGreater(a.counts["sidestep"], 0)
                    self.assertEqual(path, mirror)

    def test_crosswalk_and_stationary_blocker(self):
        for options in ({"stationary": True}, {"cross": True}):
            a, path = self.lane(**options)
            _, reverse = self.lane(**options, reverse=True)
            self.assertEqual(path, reverse)
            self.assertLess(len(path), 120)
            if "stationary" in options:
                self.assertEqual(a.counts["sidestep"], 1)

    def test_shore_cliff_and_idle(self):
        for symbol in ("~", "#"):
            grid = Grid(["." * 12] * 7 + [symbol * 12])
            w = World(grid, [Slot(1, facing=1)], hz=4)
            a = w.spawn(1, "villager", (5.5, 6.96))
            u = w.units[a]
            step = combat._sidestep(w, u, (5.7, u.y), w.spec(u), 1)
            self.assertLess(step[1], u.y)
            self.assertTrue(grid.allows(step, "land"))
            self.assertIsNone(combat._sidestep(w, u, u.pos, w.spec(u), 1))
            w.issue({1: [Order(a, "move", point=(8.5, u.y))]})
            w.advance(until=10)
            self.assertEqual(u.pos[0], 8.5)
            self.assertEqual(w.counts["sidestep"], 0)
            stopped = u.pos
            w.advance(until=20)
            self.assertEqual(u.pos, stopped)
            self.assertEqual(w.counts["sidestep"], 0)
