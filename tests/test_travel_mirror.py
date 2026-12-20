"""Focused regressions for local-frame half-tick rounding in sim.combat.travel."""
from __future__ import annotations

from math import dist, hypot
import unittest

from sim import Grid, Order, Slot, World
from sim.combat import _Q, _step_x, travel


class TravelMirrorTests(unittest.TestCase):
    def test_integer_spawn_matches_float_spawn_with_both_facings(self):
        def step(x, axis):
            world = World(Grid.plain(18, 9), [Slot(1, facing=axis)], hz=4)
            actor = world.spawn(1, "villager", (x, 5))
            receipt = world.issue({1: [Order(actor, "move", point=(9.5, 6))]})
            self.assertEqual(receipt, ((1, actor, ""),))
            world.step()
            self.assertNotEqual(world.units[actor].pos, (x, 5))
            return world.units[actor].pos

        for x, axis in ((2, 1), (16, -1)):
            with self.subTest(axis=axis):
                self.assertEqual(step(x, axis), step(float(x), axis))

    def test_exact_ffa_tick5179_half_tick_counterexample(self):
        # Exact state from standard seed=17 ffa tick 5179 (pikeman 4294967404).
        width, height = 74, 32
        start_f = (53.149387527257204, 17.1869622990489)
        start_r = (width - start_f[0], start_f[1])
        goal_f = (54.5, 17.5)
        goal_r = (width - goal_f[0], goal_f[1])

        # First prove the unseparated formula fails mirror symmetry by 1 tick.
        dx_f, dy = goal_f[0] - start_f[0], goal_f[1] - start_f[1]
        dx_r = goal_r[0] - start_r[0]
        self.assertEqual(dx_r, -dx_f)
        ratio = 0.5 / hypot(dx_f, dy)
        old_f = start_f[0] + dx_f * ratio
        old_r = start_r[0] + dx_r * ratio
        self.assertNotEqual(round(old_f * _Q) + round(old_r * _Q), width * _Q)

        # Now verify fixed travel() + move() stay physically identical under reflection.
        proposals = []
        settled = []
        for axis, start, goal in ((1, start_f, goal_f), (-1, start_r, goal_r)):
            w = World(Grid.plain(width, height), [Slot(1, facing=axis)], hz=2)
            uid = w.spawn(1, "pikeman", start)
            w.issue({1: [Order(uid, "move", point=goal)]})
            moves = {}
            travel(w, w.units[uid], goal, 0.0, moves)
            proposals.append(moves[uid])
            # Re-run cleanly through a full tick.
            w2 = World(Grid.plain(width, height), [Slot(1, facing=axis)], hz=2)
            uid2 = w2.spawn(1, "pikeman", start)
            w2.issue({1: [Order(uid2, "move", point=goal)]})
            w2.step()
            pos = w2.units[uid2].pos
            self.assertLessEqual(dist(start, pos), 0.5 + 1e-7)
            self.assertTrue(w2.grid.straight(start, pos, "land"))
            settled.append(pos)

        self.assertEqual(proposals[0][0] + proposals[1][0], float(width))
        self.assertEqual(proposals[0][1], proposals[1][1])
        self.assertEqual(settled[0][0] + settled[1][0], float(width))
        self.assertEqual(settled[0][1], settled[1][1])

    def test_near_half_tick_both_directions_and_ordinary_step_unchanged(self):
        for width in (74, 128):
            base_f = 53.149387527257204
            base_r = width - base_f
            # Test exact half-tick and tiny perturbations on both sides, forward & backward.
            for sign in (1, -1):
                for eps in (-5e-7, 0.0, 5e-7):
                    delta_f = sign * (130751710.5 + eps) / _Q
                    delta_r = -delta_f
                    nx_f = _step_x(base_f, delta_f, 1, width)
                    nx_r = _step_x(base_r, delta_r, -1, width)
                    self.assertEqual(nx_f + nx_r, float(width))
                    self.assertEqual(round(nx_f * _Q) + round(nx_r * _Q), width * _Q)

            # Ordinary non-half-tick steps are NOT pre-quantized (bit-for-bit u.x + delta).
            ordinary = (130751710.25) / _Q
            self.assertEqual(_step_x(base_f, ordinary, 1, width), base_f + ordinary)
            self.assertEqual(_step_x(base_r, -ordinary, -1, width), base_r - ordinary)

    def test_unoriented_and_off_grid_units_stay_unchanged(self):
        width = 74
        start = 53.149387527257204
        delta = 130751710.49999946 / _Q
        # Unoriented (facing == 0) keeps exact raw addition.
        self.assertEqual(_step_x(start, delta, 0, width), start + delta)
        # Off-grid x (not a 2^-28 multiple) keeps exact raw addition.
        off_grid = 10.1
        self.assertFalse((off_grid * _Q).is_integer())
        self.assertEqual(_step_x(off_grid, delta, 1, width), off_grid + delta)

    def test_obstacle_wall_and_boundary_symmetry(self):
        # 1. Exact integer landing next to a wall cannot clip through and mirrors cleanly.
        width, height = 24, 10
        delta = (0.5 * _Q - 0.5) / _Q  # local = 0.5*Q - 0.5 -> rounds to exact integer 10.0 / 14.0
        nx_f = _step_x(9.5, delta, 1, width)
        nx_r = _step_x(14.5, -delta, -1, width)
        self.assertEqual(nx_f + nx_r, float(width))
        self.assertFalse(nx_f.is_integer())
        self.assertFalse(nx_r.is_integer())

        # 2. Movement around a wall obstacle and along map boundary stays mirrored without wall clips.
        traces = []
        for axis in (1, -1):
            x = (lambda v: v) if axis == 1 else (lambda v: width - v)
            w = World(Grid.plain(width, height), [Slot(1, facing=axis)], hz=2)
            for y in range(2, 7):
                w.spawn(1, "wall", (x(12.5), y + 0.5))
            u1 = w.spawn(1, "pikeman", (x(9.149387527257204), 4.1869622990489))
            u2 = w.spawn(1, "pikeman", (x(1.149387527257204), 0.5))
            w.issue({
                1: [
                    Order(u1, "move", point=(x(16.5), 4.5)),
                    Order(u2, "move", point=(x(0.25), 0.5)),
                ]
            })
            hist = []
            for _ in range(30):
                prev = {uid: w.units[uid].pos for uid in (u1, u2)}
                w.step()
                for uid in (u1, u2):
                    cur = w.units[uid].pos
                    self.assertTrue(w.grid.allows(cur, "land"))
                    self.assertTrue(w.grid.straight(prev[uid], cur, "land"))
                hist.append(tuple((x(w.units[uid].x), w.units[uid].y) for uid in (u1, u2)))
            traces.append(hist)
        self.assertEqual(traces[0], traces[1])

    def test_close_contact_and_pure_move_exactness(self):
        # Cluster of pikemen around the tick-5179 step to verify soft contact stays mirrored.
        width, height = 74, 32
        traces = []
        for axis in (1, -1):
            x = (lambda v: v) if axis == 1 else (lambda v: width - v)
            w = World(Grid.plain(width, height), [Slot(1, facing=axis)], hz=2)
            a = w.spawn(1, "pikeman", (x(53.149387527257204), 17.1869622990489))
            b = w.spawn(1, "pikeman", (x(53.62), 17.30))
            c = w.spawn(1, "pikeman", (x(53.90), 17.35))
            goal = (x(56.5), 17.5)
            w.issue({1: [Order(uid, "move", point=goal) for uid in (a, b, c)]})
            hist = []
            for _ in range(16):
                w.step()
                hist.append(tuple((x(w.units[uid].x), w.units[uid].y) for uid in (a, b, c)))
            traces.append(hist)
        self.assertEqual(traces[0], traces[1])

        # Pure move to an exact interior target still arrives accurately.
        w = World(Grid.plain(32, 16), [Slot(1, facing=1)], hz=2)
        u = w.spawn(1, "pikeman", (4.5, 8.5))
        target = (9.375, 10.125)
        w.issue({1: [Order(u, "move", point=target)]})
        w.advance(until=20)
        self.assertEqual(w.units[u].pos, target)
        self.assertEqual(w.units[u].order.verb, "idle")


if __name__ == "__main__":
    unittest.main()
