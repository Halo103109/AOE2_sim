"""Unit tests for sim.flight_index.SweepIndex."""
from __future__ import annotations

from random import Random
import unittest

from sim.flight_index import SweepIndex

_EPS = 1e-9


def _brute(rows, p0, p1, radius: float) -> tuple[int, ...]:
    qx0, qy0 = min(p0[0], p1[0]) - radius - _EPS, min(p0[1], p1[1]) - radius - _EPS
    qx1, qy1 = max(p0[0], p1[0]) + radius + _EPS, max(p0[1], p1[1]) + radius + _EPS
    return tuple(sorted({
        uid for uid, s, e, ext in rows
        if (max(s[0], e[0]) + ext >= qx0 and min(s[0], e[0]) - ext <= qx1
            and max(s[1], e[1]) + ext >= qy0 and min(s[1], e[1]) - ext <= qy1)
    }))


class SweepIndexTests(unittest.TestCase):
    def test_seeded_random_matches_bruteforce_small_and_grid(self):
        rng = Random(20260610)
        for count in (0, 12, 120):
            rows = []
            for i in range(count):
                uid = (i % 4 << 32) + rng.randrange(1, 500)
                sx, sy = rng.uniform(-40.0, 40.0), rng.uniform(-40.0, 40.0)
                if i % 5 == 0:
                    ex, ey = sx, sy
                elif i == count - 1 and count > 32:
                    ex, ey = sx + 5e4, sy - 5e4
                else:
                    ex, ey = sx + rng.uniform(-6.0, 6.0), sy + rng.uniform(-6.0, 6.0)
                rows.append((uid, (sx, sy), (ex, ey), 0.0 if i % 7 == 0 else rng.uniform(0.1, 2.5)))
            idx = SweepIndex(row for row in rows)
            self.assertEqual(len(idx), count)
            for q in range(150):
                p0 = (rng.uniform(-45.0, 45.0), rng.uniform(-45.0, 45.0))
                p1 = p0 if q % 6 == 0 else (p0[0] + rng.uniform(-12.0, 12.0), p0[1] + rng.uniform(-12.0, 12.0))
                r = 0.0 if q % 9 == 0 else rng.uniform(0.0, 3.0)
                got = idx.query(p0, p1, r)
                self.assertEqual(got, _brute(rows, p0, p1, r))
                self.assertEqual(got, idx.query(p0, p1, r))

    def test_tangency_tolerance_and_aabb_only(self):
        rows = [
            (20, (0.0, 0.0), (0.0, 0.0), 1.0),
            (10, (0.0, 10.0), (0.0, 10.0), 0.2),
            (30, (0.0, 20.0), (4.0 - 5e-10, 20.0), 0.0),
        ] + [(100 + i, (50.0 + i, 50.0), (50.0 + i, 50.0), 0.2) for i in range(40)]
        idx = SweepIndex(rows)
        self.assertEqual(idx.query((1.5, 0.0), (2.5, 0.0), 0.5), (20,))
        self.assertEqual(idx.query((1.5, 1.5), (2.5, 2.5), 0.5), (20,))
        self.assertEqual(idx.query((1.0 + 5e-10, 0.0), (2.0, 0.0), 0.0), (20,))
        self.assertEqual(idx.query((1.0 + 5e-9, 0.0), (2.0, 0.0), 0.0), ())
        # Straddling cell edge x=4.0 within 1e-9 outward tolerance.
        self.assertEqual(idx.query((4.0 + 3e-10, 20.0), (5.0, 20.0), 0.0), (30,))
        self.assertEqual(idx.query((4.0 + 5e-9, 20.0), (5.0, 20.0), 0.0), ())
        # Diagonal AABB includes corner unit without circular segment check.
        self.assertEqual(idx.query((0.0, 0.0), (10.0, 10.0), 0.0), (10, 20))

    def test_cross_cell_stationary_dedup_and_order(self):
        rows = [
            (9, (-1.0, -1.0), (9.0, 5.0), 0.5),
            (9, (20.0, 20.0), (20.0, 20.0), 0.5),
            (-3, (4.0, 4.0), (4.0, 4.0), 0.0),
            (1 << 40, (3.8, 3.8), (4.2, 4.2), 0.3),
        ] + [(1000 + i, (-100.0 - i, 0.0), (-100.0 - i, 0.0), 0.2) for i in range(40)]
        idx = SweepIndex(rows)
        self.assertEqual(idx.query((4.0, 4.0), (4.0, 4.0), 0.0), (-3, 9, 1 << 40))
        self.assertEqual(idx.query((-0.5, -0.5), (8.5, 4.5), 0.1), (-3, 9, 1 << 40))
        self.assertEqual(idx.query((20.0, 20.0), (20.0, 20.0), 0.0), (9,))

    def test_huge_spans_and_extreme_coordinates_do_not_hang(self):
        rows = [
            (1, (-1e9, -1e9), (1e9, 1e9), 1e6),
            (2, (1e12, 1e12), (1e12, 1e12), 2.0),
            (3, (0.0, 0.0), (1.0, 1.0), 0.5),
        ] + [(10 + i, (float(i), 0.0), (float(i), 0.0), 0.25) for i in range(50)]
        idx = SweepIndex(rows)
        self.assertIsNotNone(idx._cells)
        self.assertEqual(len(idx._overflow), 1)
        self.assertEqual(idx.query((0.5, 0.5), (0.5, 0.5), 0.0), (1, 3))
        self.assertEqual(idx.query((0.5, 0.0), (0.5, 0.0), 0.5), (1, 3, 10, 11))
        self.assertEqual(idx.query((1e12, 1e12), (1e12, 1e12), 1.0), (2,))
        self.assertEqual(
            idx.query((-1e13, -1e13), (1e13, 1e13), 1e12),
            tuple(sorted(r[0] for r in rows)),
        )
        all_huge = SweepIndex([(i, (-1e9, 0.0), (1e9, 0.0), 1.0) for i in range(40)])
        self.assertEqual(all_huge.query((0.0, 0.0), (0.0, 0.0), 0.0), tuple(range(40)))

    def test_invalid_inputs(self):
        nan, inf = float("nan"), float("inf")
        bad_rows = [
            [(True, (0, 0), (1, 1), 0.5)], [(1.5, (0, 0), (1, 1), 0.5)],
            [(1, (nan, 0), (1, 1), 0.5)], [(1, (0, inf), (1, 1), 0.5)],
            [(1, (0, 0), (1, -inf), 0.5)], [(1, (0, 0), (1, 1), -0.1)],
            [(1, (0, 0), (1, 1), nan)], [(1, (0, 0), (1, 1), True)],
            [(1, (0,), (1, 1), 0.5)], [(1, "ab", (1, 1), 0.5)],
            [(1, (10**400, 0), (0, 0), 0.5)], [(1, (1e308, 0), (1e308, 0), 1e308)],
            [(1, (0, 0), (1, 1))], ["abcd"],
        ]
        for rows in bad_rows:
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                SweepIndex(rows)
        for bad_cell in (0, -2.0, nan, inf, True):
            with self.subTest(cell_size=bad_cell), self.assertRaises(ValueError):
                SweepIndex([], cell_size=bad_cell)
        for idx in (SweepIndex(()), SweepIndex([(1, (0, 0), (1, 1), 0.5)])):
            for q in (
                ((nan, 0), (1, 1), 0.5), ((0, 0), (inf, 1), 0.5), ((0, 0), (1, 1), -1e-6),
                ((0, 0), (1, 1), nan), ((0, 0), (1, 1), inf), ((0, 0), (1, 1), False),
                ((0,), (1, 1), 0.5), ("ab", (1, 1), 0.5), ((1e308, 0), (1e308, 0), 1e308),
            ):
                with self.subTest(empty=len(idx) == 0, q=q), self.assertRaises(ValueError):
                    idx.query(*q)


if __name__ == "__main__":
    unittest.main()
