"""Tests for the pure directional scatter helpers."""
from __future__ import annotations

from math import atan2, hypot, inf, nan, pi
import random
import unittest

from sim import deviation
from sim.deviation import miss_point, scatter

GRID = [(i + 0.5) / 40 for i in range(40)]


def _mirror(p, c=0.0):
    return (c - p[0], p[1])


def _frame(origin, aim, point):
    """Return (along, across) of point - aim in the origin->aim frame (left normal)."""
    dx, dy = aim[0] - origin[0], aim[1] - origin[1]
    length = hypot(dx, dy)
    ax, ay = dx / length, dy / length
    ox, oy = point[0] - aim[0], point[1] - aim[1]
    return ox * ax + oy * ay, -ox * ay + oy * ax


class ScatterGeometry(unittest.TestCase):
    def test_zero_draws_land_ahead_along_axis(self):
        self.assertEqual(scatter((0, 0), (10, 0), radius=4, angle=0, radial=0), (10.0, 0.0))
        p = scatter((0, 0), (10, 0), radius=4, angle=0, radial=0.25)
        self.assertAlmostEqual(p[0], 12.0)
        self.assertAlmostEqual(p[1], 0.0)

    def test_axis_follows_shot_direction(self):
        # Quarter turn on the disk is the left normal of origin->aim when facing=1.
        p = scatter((0, 0), (0, 10), radius=4, angle=0.25, radial=0.25)
        self.assertAlmostEqual(p[0], -2.0)
        self.assertAlmostEqual(p[1], 10.0)
        q = scatter((0, 0), (0, 10), radius=4, angle=0.25, radial=0.25, facing=-1)
        self.assertAlmostEqual(q[0], 2.0)
        self.assertAlmostEqual(q[1], 10.0)
        along = scatter((0, 0), (0, 10), radius=4, angle=0.0, radial=0.25)
        self.assertAlmostEqual(along[0], 0.0)
        self.assertAlmostEqual(along[1], 12.0)

    def test_local_frame_is_rotation_invariant(self):
        draws = [(a, r) for a in (0.0, 0.1, 0.37, 0.8) for r in (0.0, 0.2, 0.9)]
        for origin, aim in [((0, 0), (5, 0)), ((3, -2), (-4, 7)), ((1.5, 1.5), (1.5, -9))]:
            for angle, radial in draws:
                base = _frame((0, 0), (1, 0), scatter((0, 0), (1, 0), radius=3, angle=angle, radial=radial))
                got = _frame(origin, aim, scatter(origin, aim, radius=3, angle=angle, radial=radial))
                self.assertAlmostEqual(got[0], base[0])
                self.assertAlmostEqual(got[1], base[1])

    def test_stays_inside_disk(self):
        for angle in GRID:
            for radial in GRID + [0.0, 0.999999]:
                p = scatter((2, 3), (8, -1), radius=2.5, angle=angle, radial=radial)
                self.assertLess(hypot(p[0] - 8, p[1] + 1), 2.5 + 1e-12)

    def test_uniform_area_distribution(self):
        # A regular grid of draws must fill equal-area rings and equal sectors evenly.
        rings = [0] * 4
        sectors = [0] * 8
        for angle in GRID:
            for radial in GRID:
                along, across = _frame((0, 0), (6, 0), scatter((0, 0), (6, 0), radius=1, angle=angle, radial=radial))
                rho = hypot(along, across)
                rings[min(3, int(rho * rho * 4))] += 1
                sector = int(((atan2(across, along) + 2 * pi) % (2 * pi)) / (pi / 4))
                sectors[min(7, sector)] += 1
        self.assertEqual(rings, [400] * 4)
        self.assertEqual(sectors, [200] * 8)

    def test_seeded_sample_mean_and_radius(self):
        rng = random.Random(15)
        n = 20000
        sx = sy = sr2 = 0.0
        for _ in range(n):
            x, y = scatter((0, 0), (0, 0), radius=1, angle=rng.random(), radial=rng.random())
            sx += x
            sy += y
            sr2 += x * x + y * y
        self.assertAlmostEqual(sx / n, 0.0, delta=0.02)
        self.assertAlmostEqual(sy / n, 0.0, delta=0.02)
        self.assertAlmostEqual(sr2 / n, 0.5, delta=0.01)  # E[r^2] = R^2 / 2 for a uniform disk

    def test_deterministic_and_does_not_draw(self):
        state = random.getstate()
        a = scatter((1, 2), (7, 4), radius=3, angle=0.42, radial=0.73, facing=-1)
        b = scatter((1, 2), (7, 4), radius=3, angle=0.42, radial=0.73, facing=-1)
        self.assertEqual(a, b)
        self.assertEqual(random.getstate(), state)
        self.assertFalse(hasattr(deviation, "random"))

    def test_lists_and_ints_accepted(self):
        self.assertEqual(
            scatter([0, 0], [3, 4], radius=2, angle=0.3, radial=0.6),
            scatter((0.0, 0.0), (3.0, 4.0), radius=2.0, angle=0.3, radial=0.6),
        )
        p = scatter((0, 0), (3, 4), radius=1, angle=0, radial=0)
        self.assertIs(type(p), tuple)
        self.assertIs(type(p[0]), float)


class Reflection(unittest.TestCase):
    CASES = [((0, 0), (10, 3)), ((-4, 2), (5, -6)), ((2, 2), (2, 9)), ((7, 1), (-3, 1))]
    DRAWS = [(a, r) for a in (0.0, 0.13, 0.25, 0.5, 0.71, 0.99) for r in (0.0, 0.3, 0.88)]

    def test_left_right_mirror_with_negated_facing_is_exact(self):
        for origin, aim in self.CASES:
            for angle, radial in self.DRAWS:
                for facing in (1, -1):
                    p = scatter(origin, aim, radius=2.5, angle=angle, radial=radial, facing=facing)
                    q = scatter(_mirror(origin), _mirror(aim), radius=2.5, angle=angle, radial=radial, facing=-facing)
                    self.assertEqual(q, _mirror(p))

    def test_mirror_about_any_vertical_line(self):
        for c in (13.0, -7.5):
            for origin, aim in self.CASES:
                for angle, radial in self.DRAWS:
                    p = scatter(origin, aim, radius=2, angle=angle, radial=radial)
                    q = scatter(_mirror(origin, c), _mirror(aim, c), radius=2, angle=angle, radial=radial, facing=-1)
                    m = _mirror(p, c)
                    self.assertAlmostEqual(q[0], m[0])
                    self.assertAlmostEqual(q[1], m[1])

    def test_same_facing_does_not_mirror(self):
        p = scatter((0, 0), (10, 3), radius=2, angle=0.25, radial=0.5)
        q = scatter((0, 0), (-10, 3), radius=2, angle=0.25, radial=0.5)
        self.assertNotAlmostEqual(q[1], p[1])

    def test_miss_point_mirror(self):
        for origin, aim in self.CASES:
            for angle, radial in self.DRAWS:
                p = miss_point(origin, aim, spread=0.2, angle=angle, radial=radial)
                q = miss_point(_mirror(origin), _mirror(aim), spread=0.2, angle=angle, radial=radial, facing=-1)
                self.assertEqual(q, _mirror(p))


class Degenerate(unittest.TestCase):
    def test_zero_radius_returns_aim_exactly(self):
        for angle in (0.0, 0.3, 0.5, 0.999):
            for radial in (0.0, 0.5, 0.999):
                self.assertEqual(scatter((1, 1), (4.25, -2.5), radius=0, angle=angle, radial=radial), (4.25, -2.5))

    def test_zero_direction_is_reproducible(self):
        a = scatter((3, 3), (3, 3), radius=2, angle=0, radial=0.25)
        self.assertAlmostEqual(a[0], 4.0)
        self.assertAlmostEqual(a[1], 3.0)
        b = scatter((3, 3), (3, 3), radius=2, angle=0.25, radial=0.25)
        self.assertAlmostEqual(b[0], 3.0)
        self.assertAlmostEqual(b[1], 4.0)
        self.assertEqual(scatter((3, 3), (3, 3), radius=2, angle=0.6, radial=0.4),
                         scatter((3, 3), (3, 3), radius=2, angle=0.6, radial=0.4))

    def test_zero_direction_mirror(self):
        for angle in (0.0, 0.1, 0.25, 0.6):
            p = scatter((2, 5), (2, 5), radius=3, angle=angle, radial=0.5)
            q = scatter((-2, 5), (-2, 5), radius=3, angle=angle, radial=0.5, facing=-1)
            self.assertEqual(q, _mirror(p))

    def test_miss_point_radius_scales_with_distance(self):
        p = miss_point((0, 0), (10, 0), spread=0.3, angle=0, radial=0.25)
        self.assertAlmostEqual(p[0], 11.5)
        self.assertAlmostEqual(p[1], 0.0)
        for angle in GRID[::5]:
            for radial in GRID[::5]:
                q = miss_point((1, 2), (4, 6), spread=0.5, angle=angle, radial=radial)
                self.assertLess(hypot(q[0] - 4, q[1] - 6), 2.5 + 1e-12)
                self.assertEqual(q, scatter((1, 2), (4, 6), radius=2.5, angle=angle, radial=radial))

    def test_miss_point_degenerate(self):
        self.assertEqual(miss_point((0, 0), (5, 5), spread=0, angle=0.4, radial=0.9), (5.0, 5.0))
        self.assertEqual(miss_point((5, 5), (5, 5), spread=3, angle=0.4, radial=0.9), (5.0, 5.0))

    def test_tiny_and_large_radius_stay_finite(self):
        p = scatter((0, 0), (1, 0), radius=1e-300, angle=0.5, radial=0.5)
        self.assertAlmostEqual(p[0], 1.0)
        q = scatter((0, 0), (1, 0), radius=1e6, angle=0.0, radial=0.25)
        self.assertAlmostEqual(q[0], 1.0 + 5e5)


class Domain(unittest.TestCase):
    GOOD = dict(radius=1.0, angle=0.5, radial=0.5)

    def _bad(self, func=scatter, origin=(0, 0), aim=(1, 1), **override):
        kwargs = dict(self.GOOD) if func is scatter else dict(spread=0.1, angle=0.5, radial=0.5)
        kwargs.update(override)
        with self.assertRaises(ValueError):
            func(origin, aim, **kwargs)

    def test_rejects_nan_and_infinity(self):
        for bad in (nan, inf, -inf):
            self._bad(radius=bad)
            self._bad(angle=bad)
            self._bad(radial=bad)
            self._bad(origin=(bad, 0))
            self._bad(aim=(0, bad))
            self._bad(miss_point, spread=bad)

    def test_rejects_pseudo_booleans(self):
        for flag in (True, False):
            self._bad(radius=flag)
            self._bad(angle=flag)
            self._bad(radial=flag)
            self._bad(facing=flag)
            self._bad(origin=(flag, 0))
            self._bad(aim=(0, flag))
            self._bad(miss_point, spread=flag)
            self._bad(miss_point, facing=flag)

    def test_rejects_out_of_range_draws(self):
        for bad in (-0.01, 1.0, 1, 1.5):
            self._bad(angle=bad)
            self._bad(radial=bad)
            self._bad(miss_point, angle=bad)
            self._bad(miss_point, radial=bad)

    def test_rejects_negative_radius_and_spread(self):
        self._bad(radius=-1e-9)
        self._bad(radius=-1)
        self._bad(miss_point, spread=-0.1)

    def test_rejects_bad_facing(self):
        for bad in (0, 2, -2, 1.0, -1.0, "1", None):
            self._bad(facing=bad)
            self._bad(miss_point, facing=bad)

    def test_rejects_non_numbers_and_bad_points(self):
        for bad in ("1", None, 1j, [1]):
            self._bad(radius=bad)
            self._bad(angle=bad)
        for point in ((0,), (0, 0, 0), "ab", None, {0: 1, 1: 2}, (0, "1")):
            self._bad(origin=point)
            self._bad(aim=point)
            self._bad(miss_point, origin=point)

    def test_rejects_overflowing_geometry(self):
        self._bad(origin=(-1e308, 0), aim=(1e308, 0))
        self._bad(miss_point, origin=(0, 0), aim=(1e300, 0), spread=1e10)
        self._bad(aim=(1.7e308, 0), radius=1e308, angle=0.0, radial=0.99)

    def test_keyword_only(self):
        with self.assertRaises(TypeError):
            scatter((0, 0), (1, 1), 1.0, 0.5, 0.5)
        with self.assertRaises(TypeError):
            miss_point((0, 0), (1, 1), 0.1, 0.5, 0.5)

    def test_edge_draws_accepted(self):
        scatter((0, 0), (1, 1), radius=0, angle=0, radial=0)
        scatter((0, 0), (1, 1), radius=1, angle=0.9999999999999999, radial=0.9999999999999999)


if __name__ == "__main__":
    unittest.main()
