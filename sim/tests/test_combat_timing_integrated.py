"""Hand-computed combat timing and projectile flight quantization checks on World."""
from __future__ import annotations

import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.combat import can_fire, separation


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

    def test_defect_reload_overcounts_when_quantized_windup_reaches_reload(self):
        # Regression: _launch() keeps u.aiming=target.id and sets u.windup=w.tick+W alongside
        # u.ready=w.tick+R, so a stationary target fires every max(1, W, R) ticks without +1 drift.
        # Control: at hz=10, windup=0.4 (W=4) < reload=0.5 (R=5), so T2-T1 == 5 matches theory.
        _, _, _, ok_fires, _ = _run({"windup": 0.4, "reload": 0.5}, hz=10, steps=15)
        self.assertEqual(ok_fires[1][0] - ok_fires[0][0], 5)

        # Counterexamples: expected deltas are R=(1, 2, 5).
        _, _, _, f_hz2, _ = _run({"windup": 0.4, "reload": 0.5}, hz=2, steps=10)
        _, _, _, f_hz4, _ = _run({"windup": 0.4, "reload": 0.5}, hz=4, steps=12)
        _, _, _, f_eq, _ = _run({"windup": 0.5, "reload": 0.5}, hz=10, steps=20)
        actual = (f_hz2[1][0] - f_hz2[0][0], f_hz4[1][0] - f_hz4[0][0], f_eq[1][0] - f_eq[0][0])
        self.assertEqual(actual, (1, 2, 5))

    def test_defect_minimum_range_lacks_float_tolerance_unlike_max_reach(self):
        # Regression: minimum range uses >= spec.minimum - 1e-8 symmetrically with <= spec.reach + 1e-8,
        # so exact mathematical d == 1.0 underflowing by 1-2 ULPs is not wrongly rejected.
        immobile = {"minimum": 1.0, "reach": 5.0, "speed": 0.0, "reload": 1.0, "projectile": 4.0}
        # 1) Axis-aligned (2.8 - 1.3) - 0.5 = 1.0 -> separation() = 0.9999999999999998
        _, _, _, f_axis, _ = _run(immobile, hz=4, pos_a=(1.3, 10.0), pos_b=(2.8, 10.0), steps=4)
        # 2) Diagonal 3-4-5 hypot(0.9, 1.2) - 0.5 = 1.0 -> separation() = 0.9999999999999996
        _, _, _, f_diag, _ = _run(immobile, hz=4, pos_a=(10.0, 10.0), pos_b=(10.9, 11.2), steps=4)
        # 3) Mobile axis-aligned fires immediately on tick 1 without retreating
        _, _, _, f_mob, _ = _run({**immobile, "speed": 1.0}, hz=4, pos_a=(1.3, 10.0), pos_b=(2.8, 10.0), steps=4)
        # 4) Retreat from d=0.6 at 0.2/tick: 2 ticks reach exact d=1.0 (float underflow) -> fire tick 3.
        _, _, _, f_retreat, _ = _run({**immobile, "speed": 0.8}, hz=4, pos_a=(10.0, 10.0), pos_b=(11.1, 10.0), steps=6)
        actual = (f_axis[:1], f_diag[:1], f_mob[:1], [f[0] for f in f_retreat[:1]])
        self.assertEqual(actual, ([(1, 1, 2)], [(1, 1, 2)], [(1, 1, 2)], [3]))

    def test_stationary_cadence_follows_t1_and_max_one_w_r_across_regimes(self):
        # Covers W < R, W == R, W > R, and sub-epsilon R == 0 (clamped to 1 tick cadence).
        cases = [
            # (windup, reload, hz, expected_W, expected_R)
            (0.0, 1e-12, 4, 0, 0),   # max(1, 0, 0) == 1
            (0.5, 1e-12, 4, 2, 0),   # max(1, 2, 0) == 2
            (0.75, 0.5, 4, 3, 2),    # W > R -> max(1, 3, 2) == 3
            (0.5, 0.5, 4, 2, 2),     # W == R -> max(1, 2, 2) == 2
            (0.4, 0.5, 2, 1, 1),     # W == R == 1 -> max(1, 1, 1) == 1
            (0.5, 1.0, 4, 2, 4),     # W < R -> max(1, 2, 4) == 4
        ]
        for verb in ("attack", "guard"):
            for windup, reload_s, hz, want_w, want_r in cases:
                with self.subTest(verb=verb, windup=windup, reload=reload_s, hz=hz):
                    interval = max(1, want_w, want_r)
                    t1 = 1 + want_w
                    want = [t1, t1 + interval, t1 + 2 * interval]
                    _, _, _, fires, _ = _run(
                        {"windup": windup, "reload": reload_s},
                        hz=hz, steps=want[-1], verb=verb,
                    )
                    self.assertEqual([f[0] for f in fires], want)

    def test_switch_target_does_not_grant_free_windup_or_drop_cooldown(self):
        def make(attacker_cfg, *, hz=4):
            base_a = dict(hp=100, speed=0.0, sight=20.0, radius=0.25, attack=10, reach=10.0,
                          minimum=0.0, reload=0.5, windup=0.5, projectile=0.0, accuracy=1.0, shots=1)
            base_b = dict(hp=1000, speed=0.0, sight=10.0, radius=0.25, attack=0, reach=0.0, reload=2.0)
            rules = Rules.from_dict({
                "schema": "sim.rules.v1",
                "label": "synthetic-switch",
                "types": {"attacker": {**base_a, **attacker_cfg}, "target": base_b},
                "techs": {},
            })
            w = World(Grid.plain(32, 24), [Slot(1), Slot(2)], rules=rules, hz=hz, limit_s=120)
            a = w.spawn(1, "attacker", (10.0, 10.0))
            t1 = w.spawn(2, "target", (14.5, 10.0))
            t2 = w.spawn(2, "target", (14.5, 12.0))
            return w, a, t1, t2

        # 1) W == R == 2: stay on t1 fires at [3, 5]; switching to t2 after tick 3 pays full windup -> tick 6.
        w, a, t1, t2 = make({"windup": 0.5, "reload": 0.5}, hz=4)
        w.issue({1: [Order(a, "attack", w.contact_id(1, t1))]})
        for _ in range(3):
            w.step()
        w.issue({1: [Order(a, "attack", w.contact_id(1, t2))]})
        for _ in range(4):
            w.step()
        fires = [(e["tick"], e["target"]) for e in w.events if e["event"] == "fire"]
        self.assertEqual(fires, [(3, t1), (6, t2)])

        # 2) W=2 < R=6: switching immediately after T1=3 keeps u.ready=9 (no dropped cooldown).
        w, a, t1, t2 = make({"windup": 0.5, "reload": 1.5}, hz=4)
        w.issue({1: [Order(a, "attack", w.contact_id(1, t1))]})
        for _ in range(3):
            w.step()
        w.issue({1: [Order(a, "attack", w.contact_id(1, t2))]})
        for _ in range(7):
            w.step()
        fires = [(e["tick"], e["target"]) for e in w.events if e["event"] == "fire"]
        self.assertEqual(fires, [(3, t1), (9, t2)])

        # 3) W=2 < R=6: switching late (after tick 8, right before ready=9) still pays full windup -> tick 11.
        w, a, t1, t2 = make({"windup": 0.5, "reload": 1.5}, hz=4)
        w.issue({1: [Order(a, "attack", w.contact_id(1, t1))]})
        for _ in range(8):
            w.step()
        w.issue({1: [Order(a, "attack", w.contact_id(1, t2))]})
        for _ in range(4):
            w.step()
        fires = [(e["tick"], e["target"]) for e in w.events if e["event"] == "fire"]
        self.assertEqual(fires, [(3, t1), (11, t2)])

        # 4) Auto-switch under guard when t1 dies on T1=3 (W=2, R=2): t2 acquired on tick 4 -> fires tick 6.
        w, a, t1, t2 = make({"windup": 0.5, "reload": 0.5, "attack": 10}, hz=4)
        w.units[t1].hp = 10
        w.issue({1: [Order(a, "guard")]})
        for _ in range(7):
            w.step()
        fires = [(e["tick"], e["target"]) for e in w.events if e["event"] == "fire"]
        self.assertEqual(fires, [(3, t1), (6, t2)])

    def test_out_of_range_lost_sight_retreat_and_sneaky_reorders_reset_windup_keep_cooldown(self):
        def make_world(attacker_cfg, target_cfg=None, *, pos_a=(10.0, 10.0), pos_b=(14.5, 10.0), hz=4):
            base_a = dict(hp=100, speed=1.0, sight=10.0, radius=0.25, attack=10, reach=5.0,
                          minimum=0.0, reload=0.5, windup=0.5, projectile=0.0, accuracy=1.0, shots=1)
            base_b = dict(hp=1000, speed=4.0, sight=10.0, radius=0.25, attack=0, reach=0.0, reload=2.0)
            rules = Rules.from_dict({
                "schema": "sim.rules.v1",
                "label": "synthetic-interrupt",
                "types": {
                    "attacker": {**base_a, **attacker_cfg},
                    "target": {**base_b, **(target_cfg or {})},
                    "crew": dict(hp=50, speed=4.0, sight=5.0, radius=0.25, attack=0, reach=0.0, reload=2.0),
                },
                "techs": {},
            })
            w = World(Grid.plain(40, 24), [Slot(1), Slot(2)], rules=rules, hz=hz, limit_s=120)
            a = w.spawn(1, "attacker", pos_a)
            b = w.spawn(2, "target", pos_b)
            return w, a, b

        # 1) Target leaves max reach on tick 4 and returns on tick 5 (W=2, R=2, speed_a=0):
        # T1=3; tick 4 moves b to x=15.5 (d=5.0); tick 5 plan sees b out of reach and clears aiming
        # while b moves back to x=14.5; tick 6 re-acquires -> windup=8, fires tick 8 (not tick 5).
        w, a, b = make_world({"speed": 0.0, "reach": 4.0, "windup": 0.5, "reload": 0.5},
                             {"speed": 4.0}, pos_b=(14.5, 10.0))
        w.issue({1: [Order(a, "attack", w.contact_id(1, b))]})
        for _ in range(3):
            w.step()
        w.step({2: [Order(b, "move", point=(15.5, 10.0))]})
        w.step({2: [Order(b, "move", point=(14.5, 10.0))]})
        self.assertEqual((w.units[a].aiming, w.units[a].windup), (0, 0))
        for _ in range(3):
            w.step()
        fires = [e["tick"] for e in w.events if e["event"] == "fire"]
        self.assertEqual(fires, [3, 8])

        # 1b) Target leaves max reach and returns while reload cooldown (R=8, W=2) is still active:
        # T1=3, ready=11; re-acquires at tick 6 (windup=8), still waits until ready=11.
        w, a, b = make_world({"speed": 0.0, "reach": 4.0, "windup": 0.5, "reload": 2.0},
                             {"speed": 4.0}, pos_b=(14.5, 10.0))
        w.issue({1: [Order(a, "attack", w.contact_id(1, b))]})
        for _ in range(3):
            w.step()
        w.step({2: [Order(b, "move", point=(15.5, 10.0))]})
        w.step({2: [Order(b, "move", point=(14.5, 10.0))]})
        for _ in range(6):
            w.step()
        fires = [e["tick"] for e in w.events if e["event"] == "fire"]
        self.assertEqual(fires, [3, 11])

        # 2) Target lost from sight and returns (W=2, R=4): loses aiming and keeps cooldown.
        w, a, b = make_world({"speed": 0.0, "sight": 5.0, "reach": 5.0, "windup": 0.5, "reload": 1.0},
                             {"speed": 4.0}, pos_b=(14.5, 10.0))
        w.issue({1: [Order(a, "guard")]})
        for _ in range(3):
            w.step()
        # Tick 4 moves b to x=15.5 (dist 5.5 > sight 5.0 -> invisible on tick 5).
        w.step({2: [Order(b, "move", point=(15.5, 10.0))]})
        w.step({2: [Order(b, "move", point=(14.5, 10.0))]})
        self.assertEqual((w.units[a].aiming, w.units[a].windup), (0, 0))
        # Tick 6 sees b again -> windup=8 >= ready=7 -> fires tick 8 (not tick 7).
        for _ in range(3):
            w.step()
        fires = [e["tick"] for e in w.events if e["event"] == "fire"]
        self.assertEqual(fires, [3, 8])

        # 3) Forced minimum-range retreat after T1 (W=2, R=2): stepping inside minimum clears aiming,
        # retreating back to d >= minimum pays full windup W=2.
        w, a, b = make_world({"speed": 2.0, "minimum": 1.0, "reach": 5.0, "windup": 0.5, "reload": 0.5},
                             {"speed": 4.0}, pos_b=(11.5, 10.0))
        w.issue({1: [Order(a, "attack", w.contact_id(1, b))]})
        for _ in range(3):
            w.step()
        # Tick 3 fired; tick 4 b dives to x=11.0 (d=0.5 < minimum=1.0).
        w.step({2: [Order(b, "move", point=(11.0, 10.0))]})
        # Tick 5 plan sees d=0.5 < 1.0 -> clears aiming/windup and retreats 0.5 to x=9.5 (d=1.0).
        w.step()
        self.assertEqual((w.units[a].aiming, w.units[a].windup), (0, 0))
        # Tick 6 sees d=1.0 -> acquires target (windup = 6 + 2 = 8), fires tick 8.
        for _ in range(3):
            w.step()
        fires = [e["tick"] for e in w.events if e["event"] == "fire"]
        self.assertEqual(fires, [3, 8])

        # 4) Manual kite retreat (attack -> move -> attack): keeps cooldown when returning early,
        # and still pays full windup when returning after cooldown.
        for move_ticks, want_t2 in ((1, 9), (6, 12)):
            with self.subTest(kite_move_ticks=move_ticks):
                w, a, b = make_world({"speed": 1.0, "reach": 8.0, "windup": 0.5, "reload": 1.5},
                                     {"speed": 0.0}, pos_b=(14.5, 10.0))
                cid = w.contact_id(1, b)
                w.issue({1: [Order(a, "attack", cid)]})
                for _ in range(3):
                    w.step()  # T1=3, ready=9
                w.issue({1: [Order(a, "move", point=(6.0, 10.0))]})
                for _ in range(move_ticks):
                    w.step()
                self.assertEqual((w.units[a].aiming, w.units[a].windup, w.units[a].ready), (0, 0, 9))
                w.issue({1: [Order(a, "attack", cid)]})
                for _ in range(want_t2 - 3 - move_ticks):
                    w.step()
                fires = [e["tick"] for e in w.events if e["event"] == "fire"]
                self.assertEqual(fires, [3, want_t2])

        # 5) Sneaky same-tick reorder (attack -> idle -> attack, and attack -> guard):
        # Never grants free windup (fires at T1+1+W=6 instead of T1+W=5) and never drops cooldown.
        for sneaky_seq, reload_s, want_t2 in (
            (("idle", "attack"), 0.5, 6),   # W=2, R=2: re-acquires on tick 4 -> 4+2=6
            (("guard",), 0.5, 6),           # W=2, R=2: switching to guard re-acquires -> 6
            (("idle", "attack"), 1.5, 9),   # W=2, R=6: keeps ready=9
        ):
            with self.subTest(sneaky=sneaky_seq, reload=reload_s):
                w, a, b = make_world({"speed": 0.0, "windup": 0.5, "reload": reload_s},
                                     {"speed": 0.0}, pos_b=(14.5, 10.0))
                cid = w.contact_id(1, b)
                w.issue({1: [Order(a, "attack", cid)]})
                for _ in range(3):
                    w.step()
                for verb in sneaky_seq:
                    order = Order(a, "attack", cid) if verb == "attack" else Order(a, verb)
                    w.issue({1: [order]})
                for _ in range(want_t2 - 3):
                    w.step()
                fires = [e["tick"] for e in w.events if e["event"] == "fire"]
                self.assertEqual(fires, [3, want_t2])

        # 6) Disarming a needs_crew tower via unload clears aiming/windup while keeping ready,
        # and re-boarding pays full windup again.
        w, a, b = make_world(
            {"footprint": 2, "speed": 0.0, "pop": 0, "garrison": 5, "needs_crew": True,
             "reach": 8.0, "windup": 0.5, "reload": 0.5},
            {"speed": 0.0}, pos_a=(10.0, 10.0), pos_b=(14.5, 10.0),
        )
        w.units[a].capacity_used = 1
        crew = w.spawn(1, "crew", (10.0, 13.0))
        w.units[crew].inside = a
        w.issue({1: [Order(a, "attack", w.contact_id(1, b))]})
        for _ in range(3):
            w.step()
        self.assertEqual([e["tick"] for e in w.events if e["event"] == "fire"], [3])
        w.issue({1: [Order(a, "unload", point=(10.0, 11.5))]})
        w.step()  # tick 4: disarmed -> aiming/windup cleared
        self.assertEqual((w.units[a].aiming, w.units[a].windup, w.units[a].ready), (0, 0, 5))
        w.issue({1: [Order(crew, "board", a)]})
        for _ in range(5):
            w.step()
        # Tick 5 crew boards (tower still unarmed during plan on tick 5, boarded by economy.plan);
        # tick 6 tower armed again -> starts windup (6 + 2 = 8) -> fires on tick 8.
        fires = [e["tick"] for e in w.events if e["event"] == "fire"]
        self.assertEqual(fires, [3, 8])

    def test_minimum_range_tolerance_covers_can_fire_guard_and_assault(self):
        spec = {"minimum": 1.0, "reach": 5.0, "speed": 1.0, "reload": 1.0, "projectile": 4.0}
        # Exact d == 1.0 underflow (0.9999999999999998) vs strictly inside (1.0 - 1e-6).
        for label, pos_a, pos_b, allow in (
            ("axis_underflow", (1.3, 10.0), (2.8, 10.0), True),
            ("diag_underflow", (10.0, 10.0), (10.9, 11.2), True),
            ("strictly_inside", (10.0, 10.0), (11.5 - 1e-6, 10.0), False),
        ):
            with self.subTest(case=label):
                w, a, b, fires_guard, _ = _run(spec, hz=4, pos_a=pos_a, pos_b=pos_b, steps=4, verb="guard")
                d = separation(w.units[a], w.units[b], w.spec(w.units[a]), w.spec(w.units[b]))
                self.assertEqual(can_fire(w.units[a], w.units[b], w.spec(w.units[a]), w.spec(w.units[b])), allow)
                if allow:
                    self.assertLess(d, 1.0)
                    self.assertEqual(fires_guard[:1], [(1, 1, 2)])
                else:
                    self.assertEqual(fires_guard, [])

                # Assault (auto-target + active pursuit/retreat) also honors the 1e-8 minimum tolerance.
                rules = Rules.from_dict({
                    "schema": "sim.rules.v1",
                    "label": "synthetic-assault-min",
                    "types": {
                        "attacker": dict(hp=100, sight=20.0, radius=0.25, attack=10,
                                         windup=0.0, accuracy=1.0, shots=1, **spec),
                        "target": dict(hp=1000, speed=0.0, sight=10.0, radius=0.25,
                                       attack=0, reach=0.0, reload=2.0),
                    },
                    "techs": {},
                })
                wa = World(Grid.plain(32, 24), [Slot(1), Slot(2)], rules=rules, hz=4, limit_s=30)
                ua = wa.spawn(1, "attacker", pos_a)
                wa.spawn(2, "target", pos_b)
                wa.issue({1: [Order(ua, "assault", point=(20.0, 10.0))]})
                for _ in range(3):
                    wa.step()
                fires_assault = [(e["tick"], e["flight_ticks"], e["impact"])
                                 for e in wa.events if e["event"] == "fire"]
                if allow:
                    self.assertEqual(fires_assault[:1], [(1, 1, 2)])
                    self.assertEqual(wa.units[ua].pos, pos_a)
                else:
                    self.assertNotEqual(wa.units[ua].pos, pos_a)
                    self.assertEqual(fires_assault[0][0], 2)


if __name__ == "__main__":
    unittest.main()
