"""Boundaries of the experimental terrain passes. See test_maps_editor_cases for real maps."""
from __future__ import annotations

from math import isqrt
import random
from types import SimpleNamespace
import unittest

from sim.maps.cliffs import connect, editor_piece
from sim.maps.projection import Issues
from sim.maps.rms_draws import MapRandom
from sim.maps.rms_elevation import smooth
from sim.maps.rms_frontiers import Frontiers, weights
from sim.maps.rms_regions import Expansion


class FrontiersTests(unittest.TestCase):
    def test_transfer_invalidates_another_patch_and_ties_prefer_last(self):
        f = Frontiers(20, self.assert_nonnegative)
        earlier, later = [], []
        f.offer(earlier, 76, -5)
        f.offer(earlier, 77, -4)
        f.offer(later, 76, 10)
        f.offer(later, 78, 10)
        self.assertEqual(f.take(earlier), 77)
        self.assertIsNone(f.take(earlier))
        self.assertEqual(f.take(later), 78)
        self.assertEqual(f.take(later), 76)
        self.assertIsNone(f.take(later))

    def assert_nonnegative(self, value):
        self.assertGreaterEqual(value, 0)

    def test_hill_seed_does_not_wrap_or_cancel_southern_rows(self):
        for x, y in ((0, 0), (12, 15), (19, 0), (0, 19)):
            for hill in (False, True):
                f = Frontiers(20, self.assert_nonnegative)
                i = y*20+x
                queue = f.seed(i, 3, elevation=hill)
                actual = set()
                while (u := f.take(queue)) is not None:
                    actual.add(u)
                adjacent = {v for v in range(400) if abs(v%20-x)+abs(v//20-y) == 1}
                self.assertEqual(actual, adjacent)
                self.assertEqual(len(f.tickets), 400)
                for j in range(400):
                    excluded = abs(j%20-x) <= 3 and y-3 <= j//20 <= (x if hill else y)+3
                    self.assertEqual(f.tickets[j] == 0, j == i or j in adjacent or excluded)

    def test_weight_saturates_without_double_counting_the_same_home(self):
        for r in (0, 1, 13, 24):
            p = [(2, 1), (2, 1), (20, 4)]
            got = weights(32, p, r, self.assert_nonnegative)
            for k in range(32*32):
                y, x = divmod(k, 32)
                force = sum(max(0, r-isqrt((x-u)**2+(y-v)**2)) for u, v in set(p))
                self.assertEqual(got[k], min(101, 20*force))

    def test_layer_smoothing_is_idempotent_and_charge_is_mandatory(self):
        z = [[0]*11 for _ in range(11)]
        z[5][5] = 4
        z[0][10] = 16
        smooth(z, self.assert_nonnegative)
        self.assertEqual(z[5][5], 4)
        self.assertGreater(z[5][4], 0)
        for y, row in enumerate(z):
            for x, t in enumerate(row):
                for near in z[max(0, y-1):y+2]:
                    self.assertTrue(all(abs(u-t) <= 1 for u in near[max(0, x-1):x+2]))
        copy = [r[:] for r in z]
        smooth(copy, self.assert_nonnegative)
        self.assertEqual(copy, z)
        with self.assertRaisesRegex(ValueError, "budget"):
            smooth(z, lambda n: self.stop(n))

    def stop(self, n):
        self.assertGreater(n, 0)
        raise ValueError("budget")

    def test_cliff_directions_must_agree_and_water_stays_open(self):
        def piece(i, x, angle):
            return dict(id=264, ref=i, pos=[x, 1.5], rotation=float(angle), initialFrame=angle)

        left = piece(10, 1.5, 16)
        a, key = editor_piece(left, 9, 9)
        self.assertEqual(a, (1, 1))
        self.assertNotIn("facet", left)
        self.assertIsNone(editor_piece(dict(left, initialFrame=17), 9, 9))
        self.assertIsNone(editor_piece(dict(left, rotation=-1), 9, 9))
        self.assertIsNone(editor_piece(dict(left, pos=[1.25, 1.5]), 9, 9))
        self.assertIsNone(editor_piece(dict(left, pos=[10.5, 1.5]), 9, 9))
        for angle, mid, expected in ((17, ".", "####"), (17, "~", "#~.#"), (16, ".", "#..#")):
            grid = [list("."*9) for _ in range(9)]
            grid[1][1] = grid[1][4] = "#"
            grid[1][2] = mid
            _, right = editor_piece(piece(11, 4.5, angle), 9, 9)
            connect([key, right], grid, Issues())
            self.assertEqual("".join(grid[1][1:5]), expected)

    def test_row_masks_match_direct_scan_after_overlap_and_border_rejection(self):
        rng = random.Random(6709)
        for n in (40, 129, 480):
            b = Expansion([[0]*n for _ in range(n)], [[0]*n for _ in range(n)], MapRandom(1),
                          self.assert_nonnegative)
            for step in range(1100):
                x, y = rng.randrange(n), rng.randrange(n)
                b._claim(x, y, rng.choice((-2, -1, 0, 1, 17)))
                if step % 3 == 0:
                    b._claim(x, y, rng.choice((-2, 0, 17)))
                radius, zone = rng.choice((1, 2, 3, 8, 19, 66)), rng.choice((0, 1, 17, 51))
                test = SimpleNamespace(avoid=radius, tag=zone)
                want = False
                for j in range(max(0, y-radius), min(n, y+radius+1)):
                    d = radius+min(0, max(2, (2*radius-1)//3)+j-y)
                    want |= any(v >= 0 and v != zone for v in b.owner[j][max(0, x-d):x+d+1])
                self.assertEqual(b.conflict(test, x, y), want)
