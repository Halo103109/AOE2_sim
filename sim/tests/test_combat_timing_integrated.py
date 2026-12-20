"""Hand-computed combat timing and projectile flight quantization checks on World."""
from __future__ import annotations

import unittest

from sim import Grid, Order, Rules, Slot, World


def _run(attacker, *, hz, pos_a=(10.0, 10.0), pos_b=(14.5, 10.0), steps=60, verb="attack", target=None):
    base_a = dict(hp=100, speed=1.0, sight=20.0, radius=0.25, attack=10, reach=10.0,
                  minimum=0.0, reload=2.0, windup=0.0, projectile=0.0, accuracy=1.0, shots=1)
    base_b = dict(hp=1000, speed=0.0, sight=10.0, radius=0.25, attack=0, reach=0.0, reload=2.0)
    rules = Rules.from_dict({
        "schema": "sim.rules.v1",
        "label": "synthetic-combat-timing",
        "types": {"attacker": {**base_a, **attacker}, "target": {**base_b, **(target or {})}},
        "techs": {},
    })
    w = World(Grid.plain(32, 24), [Slot(1), Slot(2)], rules=rules, hz=hz, limit_s=120)
    a = w.spawn(1, "attacker", pos_a)
    b = w.spawn(2, "target", pos_b)
    if verb in ("attack", "guard"):
        order = Order(a, "attack", w.contact_id(1, b)) if verb == "attack" else Order(a, "guard")
        receipts = w.issue({1: [order]})
        if any(why for _, _, why in receipts):
            raise AssertionError(f"{verb} order rejected: {receipts}")
    for _ in range(steps):
        w.step()
    fires = [(e["tick"], e["flight_ticks"], e["impact"]) for e in w.events if e["event"] == "fire"]
    damages = [e["tick"] for e in w.events if e["event"] == "damage"]
    return w, a, b, fires, damages


class CombatTimingQuantizationTests(unittest.TestCase):
    def test_exact_integer_windup_flight_and_reload_across_hz(self):
        # Edge separation d = (14.5 - 10.0) - (0.25 + 0.25) = 4.0 tiles.
        # windup = 0.5s, d/projectile = 4.0/8.0 = 0.5s, reload = 2.0s.
        # Relative to first evaluation tick 1: first_fire = 1 + W, impact = fire + D, next = fire + R.
        spec = {"windup": 0.5, "reload": 2.0, "projectile": 8.0}
        expected = {
            2:  ([(2, 1, 3), (6, 1, 7), (10, 1, 11)], [3, 7, 11]),
            4:  ([(3, 2, 5), (11, 2, 13), (19, 2, 21)], [5, 13, 21]),
            8:  ([(5, 4, 9), (21, 4, 25), (37, 4, 41)], [9, 25, 41]),
            10: ([(6, 5, 11), (26, 5, 31), (46, 5, 51)], [11, 31, 51]),
        }
        for hz, (want_fires, want_dmgs) in expected.items():
            with self.subTest(hz=hz):
                w, a, b, fires, dmgs = _run(spec, hz=hz, steps=want_dmgs[-1])
                self.assertEqual(fires, want_fires)
                self.assertEqual(dmgs, want_dmgs)
                self.assertEqual(w.units[a].pos, (10.0, 10.0))
                self.assertEqual(w.units[b].hp, 970)

    def test_near_integer_quantization_boundaries(self):
        # Slightly below integer ticks at hz=4: 0.499*4=1.996 -> 2, 1.999*4=7.996 -> 8, 3.999/8*4=1.9995 -> 2.
        _, _, _, fires, dmgs = _run(
            {"windup": 0.499, "reload": 1.999, "projectile": 8.0},
            hz=4, pos_b=(14.499, 10.0), steps=15,
        )
        self.assertEqual(fires, [(3, 2, 5), (11, 2, 13)])
        self.assertEqual(dmgs, [5, 13])

        # Exact decimal ratios with binary-float representation noise:
        # d = 2.1, projectile = 7.0 -> d/v = 0.3s; windup = 0.3s, reload = 0.9s.
        ratio_spec = {"windup": 0.3, "reload": 0.9, "projectile": 7.0}
        ratio_cases = {
            3:  ([(2, 1, 3), (5, 1, 6)], [3, 6]),
            4:  ([(3, 2, 5), (7, 2, 9)], [5, 9]),
            10: ([(4, 3, 7), (13, 3, 16)], [7, 16]),
        }
        for hz, (want_fires, want_dmgs) in ratio_cases.items():
            with self.subTest(ratio_hz=hz):
                _, _, _, fires, dmgs = _run(ratio_spec, hz=hz, pos_b=(12.6, 10.0), steps=want_dmgs[-1])
                self.assertEqual(fires, want_fires)
                self.assertEqual(dmgs, want_dmgs)

        # Slightly above integer within 1e-10 tick tolerance stays at integer ticks (2, 2, 4 at hz=4).
        _, _, _, fires, dmgs = _run(
            {"windup": 0.5 + 1e-11, "reload": 1.0 + 1e-11, "projectile": 8.0},
            hz=4, pos_b=(14.5 + 1e-11, 10.0), steps=10,
        )
        self.assertEqual(fires, [(3, 2, 5), (7, 2, 9)])
        self.assertEqual(dmgs, [5, 9])

        # Slightly above integer beyond 1e-10 rounds up by 1 tick (3, 3, 5 at hz=4).
        _, _, _, fires, dmgs = _run(
            {"windup": 0.5 + 1e-6, "reload": 1.0 + 1e-6, "projectile": 8.0},
            hz=4, pos_b=(14.5 + 1e-6, 10.0), steps=13,
        )
        self.assertEqual(fires, [(4, 3, 7), (9, 3, 12)])
        self.assertEqual(dmgs, [7, 12])

    def test_zero_windup_melee_hits_immediately_and_reloads_on_clock(self):
        spec = {"windup": 0.0, "reload": 1.0, "projectile": 0.0, "reach": 0.45}
        expected = {1: [1, 2, 3], 2: [1, 3, 5], 4: [1, 5, 9], 5: [1, 6, 11], 10: [1, 11, 21]}
        for hz, ticks in expected.items():
            with self.subTest(hz=hz):
                w, _, b, fires, dmgs = _run(spec, hz=hz, pos_b=(10.7, 10.0), steps=ticks[-1])
                self.assertEqual(fires, [(t, 0, t) for t in ticks])
                self.assertEqual(dmgs, ticks)
                self.assertEqual(w.shots, [])
                self.assertEqual(w.units[b].hp, 970)

        # Touching edges (d = 0.0) also resolve on tick 1 with zero flight ticks.
        w, _, _, fires, dmgs = _run(spec, hz=4, pos_b=(10.5, 10.0), steps=1)
        self.assertEqual(fires, [(1, 0, 1)])
        self.assertEqual(dmgs, [1])
        self.assertEqual(w.shots, [])

    def test_projectile_minimum_one_tick_floor_and_overlapping_flights(self):
        # Fast projectile (d/v = 0.01s < 1/hz) and zero-edge-distance projectile both clamp to 1 tick.
        for label, proj, bx in (("fast", 100.0, 11.5), ("zero_edge", 7.0, 10.5)):
            for hz in (4, 10):
                with self.subTest(case=label, hz=hz):
                    w, _, b, fires, dmgs = _run(
                        {"windup": 0.0, "reload": 1.0, "projectile": proj},
                        hz=hz, pos_b=(bx, 10.0), steps=1,
                    )
                    self.assertEqual(fires, [(1, 1, 2)])
                    self.assertEqual(dmgs, [])
                    self.assertEqual(len(w.shots), 1)
                    self.assertEqual(w.units[b].hp, 1000)
                    w.step()
                    self.assertEqual([e["tick"] for e in w.events if e["event"] == "damage"], [2])
                    self.assertEqual(w.units[b].hp, 990)

        # Reload shorter than flight time: R=2, D=8 at hz=4 -> concurrent shots resolve cleanly.
        _, _, _, fires, dmgs = _run(
            {"windup": 0.0, "reload": 0.5, "projectile": 2.0},
            hz=4, pos_b=(14.5, 10.0), steps=13,
        )
        self.assertEqual(fires[:3], [(1, 8, 9), (3, 8, 11), (5, 8, 13)])
        self.assertEqual(dmgs, [9, 11, 13])

    def test_minimum_range_exact_inside_retreat_and_building_guard(self):
        # Binary-exact d = 1.0 == minimum fires at tick 1 without retreating.
        w, a, _, fires, dmgs = _run(
            {"minimum": 1.0, "reach": 5.0, "reload": 1.0, "projectile": 4.0},
            hz=4, pos_b=(11.5, 10.0), steps=6,
        )
        self.assertEqual(fires, [(1, 1, 2), (5, 1, 6)])
        self.assertEqual(dmgs, [2, 6])
        self.assertEqual(w.units[a].pos, (10.0, 10.0))

        # Strictly inside minimum (d = 0.5 < 1.0): immobile and guard never fire.
        for cfg, verb in (
            ({"minimum": 1.0, "reach": 5.0, "speed": 0.0, "projectile": 4.0}, "attack"),
            ({"minimum": 1.0, "reach": 5.0, "speed": 1.0, "projectile": 4.0}, "guard"),
        ):
            _, _, _, fires, dmgs = _run(cfg, hz=4, pos_b=(11.0, 10.0), steps=10, verb=verb)
            self.assertEqual((fires, dmgs), ([], []))

        # Mobile attacker at d=0.5 (speed=1.0, hz=4 -> 0.25/tick) retreats ticks 1-2 to d=1.0,
        # acquires tick 3, pays windup W=2, fires tick 5 (flight 1 -> hit tick 6), next shot tick 9.
        _, _, _, fires, dmgs = _run(
            {"minimum": 1.0, "reach": 5.0, "speed": 1.0, "windup": 0.5, "reload": 1.0, "projectile": 4.0},
            hz=4, pos_b=(11.0, 10.0), steps=10,
        )
        self.assertEqual(fires, [(5, 1, 6), (9, 1, 10)])
        self.assertEqual(dmgs, [6, 10])

        # Building (footprint=2 at (10,10), half-width=1.0; target radius=0.25): d=0.99 blocked, d=1.0 fires.
        tower = {"footprint": 2, "speed": 0.0, "pop": 0, "minimum": 1.0, "reach": 8.0, "projectile": 7.0}
        _, _, _, near_fires, _ = _run(tower, hz=4, pos_b=(12.24, 10.0), steps=4, verb="guard")
        _, _, _, exact_fires, _ = _run(tower, hz=4, pos_b=(12.25, 10.0), steps=4, verb="guard")
        self.assertEqual(near_fires, [])
        self.assertEqual(exact_fires[:1], [(1, 1, 2)])

    @unittest.expectedFailure
    def test_defect_reload_overcounts_when_quantized_windup_reaches_reload(self):
        # Confirmed defect: _launch() clears u.aiming=0, so plan() re-acquires the same stationary
        # target at T1+1 and sets u.windup = T1+1+W. Whenever W >= R (even with 0 < windup < reload),
        # T2 = max(T1+R, T1+1+W) = T1+1+W adds +1 extra tick to every reload cycle.
        # Control: at hz=10, windup=0.4 (W=4) < reload=0.5 (R=5), so T2-T1 == 5 matches theory.
        _, _, _, ok_fires, _ = _run({"windup": 0.4, "reload": 0.5}, hz=10, steps=15)
        self.assertEqual(ok_fires[1][0] - ok_fires[0][0], 5)

        # Counterexamples: expected deltas are R=(1, 2, 5); current engine yields (2, 3, 6).
        _, _, _, f_hz2, _ = _run({"windup": 0.4, "reload": 0.5}, hz=2, steps=10)
        _, _, _, f_hz4, _ = _run({"windup": 0.4, "reload": 0.5}, hz=4, steps=12)
        _, _, _, f_eq, _ = _run({"windup": 0.5, "reload": 0.5}, hz=10, steps=20)
        actual = (f_hz2[1][0] - f_hz2[0][0], f_hz4[1][0] - f_hz4[0][0], f_eq[1][0] - f_eq[0][0])
        self.assertEqual(actual, (1, 2, 5))

    @unittest.expectedFailure
    def test_defect_minimum_range_lacks_float_tolerance_unlike_max_reach(self):
        # Confirmed defect: reach uses <= spec.reach + 1e-8, while minimum uses strict d < spec.minimum.
        # Exact mathematical d == 1.0 underflows by 1-2 ULPs in IEEE-754 and is wrongly rejected.
        immobile = {"minimum": 1.0, "reach": 5.0, "speed": 0.0, "reload": 1.0, "projectile": 4.0}
        # 1) Axis-aligned (2.8 - 1.3) - 0.5 = 1.0 -> separation() = 0.9999999999999998 (fires=[])
        _, _, _, f_axis, _ = _run(immobile, hz=4, pos_a=(1.3, 10.0), pos_b=(2.8, 10.0), steps=4)
        # 2) Diagonal 3-4-5 hypot(0.9, 1.2) - 0.5 = 1.0 -> separation() = 0.9999999999999996 (fires=[])
        _, _, _, f_diag, _ = _run(immobile, hz=4, pos_a=(10.0, 10.0), pos_b=(10.9, 11.2), steps=4)
        # 3) Mobile axis-aligned retreats on tick 1 -> fires=(2,2,4) instead of (1,1,2)
        _, _, _, f_mob, _ = _run({**immobile, "speed": 1.0}, hz=4, pos_a=(1.3, 10.0), pos_b=(2.8, 10.0), steps=4)
        # 4) Retreat from d=0.6 at 0.2/tick: 2 ticks reach exact d=1.0, but underflow forces a 3rd step -> tick 4.
        _, _, _, f_retreat, _ = _run({**immobile, "speed": 0.8}, hz=4, pos_a=(10.0, 10.0), pos_b=(11.1, 10.0), steps=6)
        actual = (f_axis[:1], f_diag[:1], f_mob[:1], [f[0] for f in f_retreat[:1]])
        self.assertEqual(actual, ([(1, 1, 2)], [(1, 1, 2)], [(1, 1, 2)], [3]))


if __name__ == "__main__":
    unittest.main()
