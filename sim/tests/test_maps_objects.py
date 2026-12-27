"""Coordinates, budgets, and isolation of the RMS object sampling pass."""
from collections import Counter
from copy import deepcopy
import unittest

from sim.maps.rms_draws import MapRandom
from sim.maps.rms_objects import _promoted, _weighted, Placement


class PlacementTests(unittest.TestCase):
    def test_ordinary_window_keeps_the_tail_and_visits_each_point_once(self):
        for w, h in ((0, 9), (1, 3), (2, 6), (6, 2), (5, 8), (21, 17)):
            rng = MapRandom(771)
            xs, ys = range(5, 5+w), range(7, 7+h)
            expected = [(i, j) for j in ys for i in xs]
            before = deepcopy(rng)
            if w > 3 and h > 3:
                for _ in range((w-2)*(h-2)//4):
                    point = 5+before.bounded(w-2), 7+before.bounded(h-2)
                    expected.remove(point)
                    expected.insert(0, point)
            self.assertEqual(list(_promoted(xs, ys, rng)), expected)
            self.assertEqual(rng.draws, before.draws)
            self.assertEqual(rng.raw(), before.raw())

    def test_area_stream_matches_independent_enumeration_with_overlap(self):
        regions = [(0, 4, 1, 6), (3, 4, 4, 6), (1, 3, 2, 5), (0, 4, 1, 6)]
        counts = Counter((x, y) for l, r, t, b in regions for x in range(l, r) for y in range(t, b))
        for seed in (1, 27, 771, -12):
            rng = MapRandom(seed)
            control = deepcopy(rng)
            costs = []
            result = list(_weighted(regions, rng, costs.append))
            pool = list(counts.elements())
            expected = []
            while pool:
                expected.append(pool.pop(control.bounded(len(pool))))
            self.assertEqual(result, expected)
            self.assertEqual(Counter(result), counts)
            self.assertEqual(control.raw(), rng.raw())
            self.assertGreater(sum(costs), len(result))

    def test_reject_massive_overlap_before_drawing(self):
        def guard(size):
            if size > 10000:
                raise ValueError("budget")
        rng = MapRandom(5)
        with self.assertRaisesRegex(ValueError, "budget"):
            list(_weighted([(0, 480, 0, 480)]*2048, rng, guard))
        self.assertEqual(rng.draws, 0)

    def test_last_tight_member_still_admits_its_neighbours(self):
        roll = Placement(MapRandom(7), lambda n: None, {})
        reserved, removed = set(), set()
        group = roll.members((5, 5), 3, 3, 18, 0, True, reserved, removed,
                             lambda point, used: point not in used)
        members = []
        for pt in group:
            members.append(pt)
            reserved.add(pt)
        self.assertEqual(len(members), 3)
        self.assertGreaterEqual(roll.rng.draws, 9)
        self.assertTrue(removed >= set(members[1:]))
        self.assertEqual(members[0], (5, 5))
        self.assertEqual(sum(abs(i-j) for i, j in zip(members[0], members[1])), 1)
