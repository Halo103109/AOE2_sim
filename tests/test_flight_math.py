"""Closed-form first contact and lead: geometry, boundaries and invariances."""
from math import hypot, inf, nan, sqrt
import random
import unittest

from sim.flight_math import TOUCH, first_hit, lead

O = (0.0, 0.0)


def mirror(case, fx):
    """Apply one point transform to every point of a first_hit case."""
    p0, p1, c0, c1, kw = case
    return fx(p0), fx(p1), fx(c0), fx(c1), kw


def hit(case):
    p0, p1, c0, c1, kw = case
    return first_hit(p0, p1, c0, c1, **kw)


def cases():
    rng = random.Random(1510)
    out = []
    for _ in range(300):
        pts = [(rng.uniform(-6, 6), rng.uniform(-6, 6)) for _ in range(4)]
        kw = dict(radius=rng.choice([0.0, 0.3, 1.0, 2.5]), half_side=rng.choice([0.0, 0.5, 1.5]))
        out.append((*pts, kw))
    return out


class TestCircle(unittest.TestCase):
    def test_head_on(self):
        self.assertAlmostEqual(first_hit((0, 0), (10, 0), (10, 0), (0, 0), radius=1), 0.45)

    def test_receding_faster_target_is_missed(self):
        self.assertIsNone(first_hit((0, 0), (5, 0), (3, 0), (12, 0), radius=1))

    def test_receding_slower_target_is_caught(self):
        # gap 3 closes at 6 per unit to radius 1: t = 2/6
        self.assertAlmostEqual(first_hit((0, 0), (10, 0), (3, 0), (7, 0), radius=1), 1 / 3)

    def test_crossing_target(self):
        # target slides across the line of fire; relative path enters at distance 1
        t = first_hit((0, 0), (10, 0), (5, -5), (5, 5), radius=1)
        rel = lambda t: (-5 + 10 * t, 5 - 10 * t)  # p - c
        self.assertAlmostEqual(hypot(*rel(t)), 1.0)
        self.assertAlmostEqual(t, 0.5 - 1 / (10 * sqrt(2)))

    def test_crossing_too_late_misses(self):
        self.assertIsNone(first_hit((0, 0), (10, 0), (5, -12), (5, -2), radius=1))

    def test_tangent_counts(self):
        self.assertEqual(first_hit((-5, 1), (5, 1), O, O, radius=1), 0.5)
        self.assertIsNone(first_hit((-5, 1.001), (5, 1.001), O, O, radius=1))

    def test_float_tangent_with_inexact_values(self):
        # each offset is inexact in binary; the pass is tangent in exact arithmetic
        for k in range(1, 40):
            off = k * 0.1
            t = first_hit((off - 3, off + 0.1), (off + 3, off + 0.1), (off, off), (off, off), radius=0.1)
            self.assertIsNotNone(t, off)
            self.assertAlmostEqual(t, 0.5, places=6)

    def test_initial_overlap_and_touch_return_zero(self):
        self.assertEqual(first_hit((0.5, 0), (9, 9), O, (-9, 0), radius=1), 0.0)
        self.assertEqual(first_hit((1, 0), (9, 0), O, O, radius=1), 0.0)
        self.assertEqual(first_hit((2, 2), (5, 5), (2, 2), (0, 0), radius=0), 0.0)

    def test_still_and_comoving(self):
        self.assertIsNone(first_hit((3, 0), (3, 0), O, O, radius=1))
        self.assertIsNone(first_hit((3, 0), (8, 4), (0, 0), (5, 4), radius=1))
        self.assertEqual(first_hit((0.5, 0), (5.5, 4), (0, 0), (5, 4), radius=1), 0.0)

    def test_target_runs_into_still_projectile(self):
        self.assertAlmostEqual(first_hit((4, 0), (4, 0), O, (10, 0), radius=1), 0.3)

    def test_point_target(self):
        self.assertAlmostEqual(first_hit((-4, 0), (4, 0), O, O, radius=0), 0.5)
        self.assertIsNone(first_hit((-4, 1e-6), (4, 1e-6), O, O, radius=0))

    def test_end_of_interval_is_inclusive(self):
        self.assertEqual(first_hit((0, 0), (4, 0), (5, 0), (5, 0), radius=1), 1.0)
        self.assertIsNone(first_hit((0, 0), (3.99, 0), (5, 0), (5, 0), radius=1))

    def test_contact_already_passed_is_not_reported(self):
        self.assertIsNone(first_hit((3, 0), (9, 0), O, O, radius=1))


class TestRoundedSquare(unittest.TestCase):
    KW = dict(radius=0.5, half_side=1.0)

    def test_flat_face(self):
        self.assertAlmostEqual(first_hit((-5, 0.3), (5, 0.3), O, O, **self.KW), 0.35)

    def test_slide_along_face_is_contact(self):
        # the top face y = 1.5 spans only |x| <= 1; the corner arcs below it are lower
        self.assertAlmostEqual(first_hit((-5, 1.5), (5, 1.5), O, O, **self.KW), 0.4)
        self.assertIsNone(first_hit((-5, 1.51), (5, 1.51), O, O, **self.KW))

    def test_corner_arc(self):
        k = 1 + 0.5 / sqrt(2)  # first point of the corner arc on the diagonal
        t = first_hit((5, 5), (-5, -5), O, O, **self.KW)
        self.assertAlmostEqual(t, (5 - k) / 10)

    def test_not_the_circumscribed_disc(self):
        # x = 1.6 crosses the disc of radius sqrt(2) + 0.5 but clears the shape
        self.assertLess(1.6, sqrt(2) + 0.5)
        self.assertIsNone(first_hit((1.6, -5), (1.6, 5), O, O, **self.KW))
        self.assertIsNotNone(first_hit((1.6, -5), (1.6, 5), O, O, radius=sqrt(2) + 0.5))

    def test_not_an_enlarged_square(self):
        # the line x + y = 2.9 cuts the 1.5 square's corner, but is 0.636 from (1, 1)
        self.assertIsNone(first_hit((5, -2.1), (-2.1, 5), O, O, **self.KW))
        self.assertIsNotNone(first_hit((5, -2.1), (-2.1, 5), O, O, radius=0, half_side=1.5))

    def test_sharp_square_corner_tangent(self):
        self.assertAlmostEqual(first_hit((-1, 3), (3, -1), O, O, radius=0, half_side=1), 0.5)
        self.assertIsNone(first_hit((-1, 3.01), (3, -0.99), O, O, radius=0, half_side=1))

    def test_moving_square_lateral(self):
        # target strafes up into a projectile flying right along y = 2
        t = first_hit((-4, 2), (4, 2), (0, -2), (0, 2), **self.KW)
        self.assertIsNotNone(t)
        x, cy = -4 + 8 * t, -2 + 4 * t
        dx, dy = max(abs(x) - 1, 0), max(abs(2 - cy) - 1, 0)
        self.assertAlmostEqual(hypot(dx, dy), 0.5)

    def test_initial_overlap(self):
        self.assertEqual(first_hit((1.2, 1.2), (9, 9), O, O, **self.KW), 0.0)
        self.assertEqual(first_hit((1.5, 0), (9, 0), O, O, **self.KW), 0.0)
        self.assertIsNone(first_hit((1.4, 1.4), (1.4, 1.4), O, O, **self.KW))


class TestInvariance(unittest.TestCase):
    def test_reflections_and_axis_swap(self):
        transforms = [lambda q: (-q[0], q[1]), lambda q: (q[0], -q[1]),
                      lambda q: (q[1], q[0]), lambda q: (-q[0], -q[1])]
        for case in cases():
            base = hit(case)
            for fx in transforms:
                got = hit(mirror(case, fx))
                if base is None:
                    self.assertIsNone(got, case)
                else:
                    self.assertAlmostEqual(got, base, places=9, msg=case)

    def test_translation(self):
        for case in cases()[:60]:
            base = hit(case)
            got = hit(mirror(case, lambda q: (q[0] + 37.25, q[1] - 11.5)))
            self.assertEqual(base is None, got is None, case)
            if base is not None:
                self.assertAlmostEqual(got, base, places=9)

    def test_time_subdivision(self):
        lerp = lambda a, b, s: (a[0] + (b[0] - a[0]) * s, a[1] + (b[1] - a[1]) * s)
        seen = 0
        for p0, p1, c0, c1, kw in cases():
            whole = first_hit(p0, p1, c0, c1, **kw)
            for s in (0.25, 0.5, 0.8):
                pm, cm = lerp(p0, p1, s), lerp(c0, c1, s)
                early = first_hit(p0, pm, c0, cm, **kw)
                late = first_hit(pm, p1, cm, c1, **kw)
                split = s * early if early is not None else (
                    s + (1 - s) * late if late is not None else None)
                self.assertEqual(whole is None, split is None, (p0, p1, c0, c1, kw, s))
                if whole is not None:
                    seen += 1
                    self.assertAlmostEqual(split, whole, places=9)
        self.assertGreater(seen, 100)

    def test_repeatable(self):
        first = [hit(c) for c in cases()]
        self.assertEqual(first, [hit(c) for c in cases()])


class TestLead(unittest.TestCase):
    def test_still_target(self):
        self.assertEqual(lead(O, (3, 4), (0, 0), 2, 10), (3.0, 4.0))
        self.assertIsNone(lead(O, (3, 4), (0, 0), 2, 2.4))

    def test_crossing_target(self):
        # |(10, 3t)| = 5t  ->  t = 2.5
        self.assertEqual(lead(O, (10, 0), (0, 3), 5, 10), (10.0, 7.5))
        self.assertEqual(lead(O, (10, 0), (0, 3), 5, 2.5), (10.0, 7.5))
        self.assertIsNone(lead(O, (10, 0), (0, 3), 5, 2.49))

    def test_equal_speed(self):
        self.assertEqual(lead(O, (10, 0), (-5, 0), 5, 10), (5.0, 0.0))
        self.assertIsNone(lead(O, (10, 0), (5, 0), 5, 1e6))
        self.assertIsNone(lead(O, (10, 0), (0, 5), 5, 1e6))

    def test_faster_target(self):
        self.assertIsNone(lead(O, (10, 0), (8, 0), 5, 1e6))
        # approaching faster target: earliest of the two crossings, t = 10 / 13
        self.assertEqual(lead(O, (10, 0), (-8, 0), 5, 10), (10 - 8 * 10 / 13, 0.0))

    def test_same_place(self):
        self.assertEqual(lead((2, 2), (2, 2), (9, 9), 1, 0), (2.0, 2.0))

    def test_point_is_reached_on_time(self):
        rng = random.Random(15)
        for _ in range(200):
            o = (rng.uniform(-20, 20), rng.uniform(-20, 20))
            q = (rng.uniform(-20, 20), rng.uniform(-20, 20))
            w = (rng.uniform(-4, 4), rng.uniform(-4, 4))
            s = rng.uniform(0.5, 6)
            aim = lead(o, q, w, s, 1e6)
            if aim is None:
                self.assertGreaterEqual(hypot(*w), s - 1e-12)
                continue
            if w == (0.0, 0.0):
                continue
            t = hypot(aim[0] - q[0], aim[1] - q[1]) / hypot(*w)
            self.assertAlmostEqual(hypot(aim[0] - o[0], aim[1] - o[1]), s * t, places=7)

    def test_agrees_with_first_hit(self):
        o, q, w, s = (0, 0), (12, -3), (-1.5, 2.0), 4.0
        aim = lead(o, q, w, s, 100)
        t = hypot(aim[0] - o[0], aim[1] - o[1]) / s
        end = (q[0] + w[0] * t, q[1] + w[1] * t)
        self.assertAlmostEqual(first_hit(o, aim, q, end, radius=1e-6), 1.0, places=6)


class TestRejects(unittest.TestCase):
    def test_bad_first_hit_inputs(self):
        ok = dict(radius=1)
        for bad in [dict(radius=-0.1), dict(radius=nan), dict(radius=inf), dict(radius=True),
                    dict(radius="1"), dict(radius=1, half_side=-1), dict(radius=1, half_side=nan)]:
            with self.assertRaises(ValueError, msg=bad):
                first_hit(O, O, O, O, **bad)
        for pts in [((0,), O, O, O), (O, (0, 0, 0), O, O), (O, O, (nan, 0), O),
                    (O, O, O, (0, inf)), (O, None, O, O), (O, O, ("a", 0), O), ((True, 0), O, O, O)]:
            with self.assertRaises(ValueError, msg=pts):
                first_hit(*pts, **ok)

    def test_bad_lead_inputs(self):
        for args in [(O, O, O, 0, 1), (O, O, O, -1, 1), (O, O, O, 1, -1), (O, O, O, 1, inf),
                     (O, O, O, nan, 1), ((0,), O, O, 1, 1), (O, O, (nan, 0), 1, 1)]:
            with self.assertRaises(ValueError, msg=args):
                lead(*args)

    def test_touch_tolerance_is_tiny(self):
        self.assertLess(TOUCH, 1e-6)


if __name__ == "__main__":
    unittest.main()
