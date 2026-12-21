"""Unit tests for sim.weapon_timing offline cadence assessment and rational deadlines."""
from __future__ import annotations

import ast
from fractions import Fraction
from pathlib import Path
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.weapon_timing import assess, deadlines


class DeadlinesTests(unittest.TestCase):
    def test_1_8s_at_4hz_eliminates_cumulative_drift(self):
        # 1.8s * 4Hz = 7.2 ticks/shot; naive per-shot ceil(7.2)=8 drifts +4 ticks in 5 intervals.
        got = deadlines(0, 1.8, 4, 11)
        self.assertEqual(got, (0, 8, 15, 22, 29, 36, 44, 51, 58, 65, 72))
        intervals = tuple(b - a for a, b in zip(got, got[1:]))
        self.assertEqual(intervals, (8, 7, 7, 7, 7, 8, 7, 7, 7, 7))
        self.assertEqual(got[5] - got[0], 36)
        self.assertEqual(got[10] - got[0], 72)

        shifted = deadlines(3, 1.8, 4, 6)
        self.assertEqual(shifted, (3, 11, 18, 25, 32, 39))

    def test_different_hz_and_exact_rational_boundaries(self):
        self.assertEqual(deadlines(0, 1.8, 1, 6), (0, 2, 4, 6, 8, 9))
        self.assertEqual(deadlines(0, 1.8, 3, 6), (0, 6, 11, 17, 22, 27))
        self.assertEqual(deadlines(0, 1.8, 5, 5), (0, 9, 18, 27, 36))
        self.assertEqual(deadlines(1, 1.8, 10, 4), (1, 19, 37, 55))
        self.assertEqual(deadlines(0, 1.8, 60, 4), (0, 108, 216, 324))
        # Binary-float traps like 0.3 * 10 and 0.1 * 10 stay exact via decimal rationals.
        self.assertEqual(deadlines(0, 0.3, 10, 5), (0, 3, 6, 9, 12))
        self.assertEqual(deadlines(2, 0.1, 10, 5), (2, 3, 4, 5, 6))
        # Direct Fraction input is preserved exactly.
        self.assertEqual(deadlines(0, Fraction(1, 3), 4, 5), (0, 2, 3, 4, 6))

    def test_extreme_fast_and_slow_weapons(self):
        # Faster than 1 tick: capped at once per tick for the same unit.
        self.assertEqual(deadlines(5, 0.05, 4, 5), (5, 6, 7, 8, 9))
        self.assertEqual(deadlines(0, 1e-6, 4, 4), (0, 1, 2, 3))
        self.assertEqual(deadlines(0, 0.25, 4, 4), (0, 1, 2, 3))
        # Just above 1 tick per shot: first interval is 2, then 1 until fractional carry hits 1.
        self.assertEqual(deadlines(0, 0.2501, 4, 5), (0, 2, 3, 4, 5))
        # Very slow weapon.
        self.assertEqual(deadlines(5, 1000.5, 4, 4), (5, 4007, 8009, 12011))
        self.assertEqual(deadlines(0, 123456.789, 10, 3), (0, 1234568, 2469136))

    def test_degenerate_counts_and_determinism(self):
        self.assertEqual(deadlines(0, 1.8, 4, 0), ())
        self.assertEqual(deadlines(7, 1.8, 4, 1), (7,))
        first = deadlines(1, 1.8, 4, 25)
        second = deadlines(1, 1.8, 4, 25)
        self.assertEqual(first, second)

    def test_invalid_inputs_rejected(self):
        bad_cases = [
            (-1, 1.8, 4, 3),
            (True, 1.8, 4, 3),
            (1.0, 1.8, 4, 3),
            (0, 0, 4, 3),
            (0, 0.0, 4, 3),
            (0, -0.0, 4, 3),
            (0, -1.8, 4, 3),
            (0, float("nan"), 4, 3),
            (0, float("inf"), 4, 3),
            (0, float("-inf"), 4, 3),
            (0, True, 4, 3),
            (0, "1.8", 4, 3),
            (0, Fraction(0, 1), 4, 3),
            (0, Fraction(-1, 2), 4, 3),
            (0, 1.8, 0, 3),
            (0, 1.8, -4, 3),
            (0, 1.8, True, 3),
            (0, 1.8, 4.0, 3),
            (0, 1.8, 4, -1),
            (0, 1.8, 4, False),
            (0, 1.8, 4, 2.0),
        ]
        for args in bad_cases:
            with self.subTest(args=args):
                with self.assertRaises(ValueError):
                    deadlines(*args)


class AssessTests(unittest.TestCase):
    def test_module_has_no_sim_or_game_imports(self):
        source = Path(__file__).resolve().parents[1] / "weapon_timing.py"
        tree = ast.parse(source.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertFalse(alias.name.startswith("sim"), alias.name)
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0)
                if node.module:
                    self.assertFalse(node.module.startswith("sim"), node.module)

    def test_empty_and_non_fire_streams(self):
        empty = assess([], 4)
        self.assertEqual(empty, {"hz": 4, "fires": 0, "shots": 0, "flight_ticks": {}, "shooters": {}})

        non_fire = [
            {"tick": 0, "event": "spawn", "actor": 1},
            {"tick": 2, "event": "start", "actor": 1},
            {"event": "note", "text": "no-tick-non-fire"},
            {"tick": 5, "event": "damage", "actor": 1, "target": 2, "damage": 4},
        ]
        self.assertEqual(assess(iter(non_fire), 10), {
            "hz": 10, "fires": 0, "shots": 0, "flight_ticks": {}, "shooters": {},
        })

    def test_legacy_and_modern_fire_records_and_mixed_events(self):
        events = [
            {"tick": 0, "event": "spawn", "actor": 10},
            # Legacy v1 fire record: impact present, flight_ticks & aim absent.
            {"tick": 2, "event": "fire", "actor": 10, "target": 20, "shots": 1, "impact": 5},
            # Minimal legacy record: neither impact nor flight_ticks nor shots -> instant 1 shot.
            {"tick": 3, "event": "fire", "actor": "melee-1"},
            # Modern fire record with both impact and flight_ticks.
            {"tick": 10, "event": "fire", "actor": 10, "target": 20, "shots": 2, "impact": 12,
             "aim": (12.0, 5.0), "flight_ticks": 2},
            # Fire record with only flight_ticks (impact omitted).
            {"tick": 17, "event": "fire", "actor": 10, "flight_ticks": 3},
            {"tick": 20, "event": "miss", "actor": 10, "target": 20},
        ]
        report = assess(events, 4)
        self.assertEqual(report["hz"], 4)
        self.assertEqual(report["fires"], 4)
        self.assertEqual(report["shots"], 5)
        self.assertEqual(report["flight_ticks"], {0: 1, 2: 2, 3: 2})

        s10 = report["shooters"][10]
        self.assertEqual(s10, {
            "fires": 3,
            "shots": 4,
            "first_tick": 2,
            "first_s": 0.5,
            "fire_ticks": (2, 10, 17),
            "intervals": (8, 7),
            "intervals_s": (2.0, 1.75),
            "flight_ticks": {2: 2, 3: 2},
            "nominal_impacts": (5, 12, 20),
        })
        sm = report["shooters"]["melee-1"]
        self.assertEqual(sm, {
            "fires": 1,
            "shots": 1,
            "first_tick": 3,
            "first_s": 0.75,
            "fire_ticks": (3,),
            "intervals": (),
            "intervals_s": (),
            "flight_ticks": {0: 1},
            "nominal_impacts": (3,),
        })

    def test_simultaneous_multi_projectile_and_multi_seat_shooters(self):
        # Arbitrary 4 seats/factions plus actor 0, simultaneous multi-shot volleys, and same-tick fire events.
        s0 = 0
        s1 = (1 << 32) + 0
        s2 = (2 << 32) + 0
        s3 = (5 << 32) + 3
        s4 = (9 << 32) + 7
        events = [
            {"tick": 4, "event": "fire", "actor": s0, "shots": 1, "impact": 4, "flight_ticks": 0},
            {"tick": 4, "event": "fire", "actor": s1, "shots": 5, "impact": 6, "flight_ticks": 2},
            {"tick": 4, "event": "fire", "actor": s2, "shots": 1, "impact": 5, "flight_ticks": 1},
            {"tick": 4, "event": "fire", "actor": s2, "shots": 2, "impact": 7, "flight_ticks": 3},
            {"tick": 4, "event": "fire", "actor": s3, "shots": 1, "impact": 4, "flight_ticks": 0},
            {"tick": 11, "event": "fire", "actor": s2, "shots": 1, "impact": 13, "flight_ticks": 2},
            {"tick": 12, "event": "fire", "actor": s4, "shots": 3, "impact": 15, "flight_ticks": 3},
        ]
        snapshot = [dict(e) for e in events]
        report = assess(events, 5)
        self.assertEqual(events, snapshot)
        self.assertEqual(report, assess(events, 5))
        self.assertEqual(set(report["shooters"]), {s0, s1, s2, s3, s4})
        self.assertEqual(report["shooters"][s0]["nominal_impacts"], (4,))
        self.assertEqual(report["shooters"][s1]["shots"], 5)
        self.assertEqual(report["shooters"][s1]["fires"], 1)
        self.assertEqual(report["shooters"][s1]["flight_ticks"], {2: 5})
        self.assertEqual(report["shooters"][s2]["fire_ticks"], (4, 4, 11))
        self.assertEqual(report["shooters"][s2]["intervals"], (0, 7))
        self.assertEqual(report["shooters"][s2]["intervals_s"], (0.0, 1.4))
        self.assertEqual(report["shooters"][s2]["shots"], 4)
        self.assertEqual(report["shooters"][s2]["flight_ticks"], {1: 1, 2: 1, 3: 2})
        self.assertEqual(report["shooters"][s2]["nominal_impacts"], (5, 7, 13))
        self.assertEqual(report["shooters"][s3]["flight_ticks"], {0: 1})
        self.assertEqual(report["shooters"][s4]["nominal_impacts"], (15,))

    def test_predicted_expiry_is_not_treated_as_actual_hit(self):
        # Two identical fire events: one misses, one deals damage. Output must stay nominal-only.
        fire_only = [
            {"tick": 2, "event": "fire", "actor": 1, "target": 2, "shots": 1, "impact": 5, "flight_ticks": 3},
        ]
        with_miss = fire_only + [{"tick": 5, "event": "miss", "actor": 1, "target": 2}]
        with_damage = fire_only + [{"tick": 5, "event": "damage", "actor": 1, "target": 2, "damage": 4}]
        r0, r_miss, r_hit = assess(fire_only, 4), assess(with_miss, 4), assess(with_damage, 4)
        self.assertEqual(r0, r_miss)
        self.assertEqual(r0, r_hit)
        self.assertEqual(r0["shooters"][1]["nominal_impacts"], (5,))
        for forbidden in ("hits", "hit_ticks", "confirmed_hits", "actual_impacts", "damage_ticks"):
            self.assertNotIn(forbidden, r0)
            self.assertNotIn(forbidden, r0["shooters"][1])

    def test_rejects_negative_reversed_contradictory_and_malformed_inputs(self):
        bad_calls = [
            ([], 0),
            ([], -4),
            ([], True),
            ([], 4.0),
            (None, 4),
            ("fire", 4),
            ({"event": "fire"}, 4),
            ([123], 4),
            ([{"tick": -1, "event": "fire", "actor": 1, "impact": 0}], 4),
            ([{"tick": -1, "event": "spawn", "actor": 1}], 4),
            ([{"tick": 1.0, "event": "fire", "actor": 1}], 4),
            ([{"tick": True, "event": "fire", "actor": 1}], 4),
            ([{"event": "fire", "actor": 1}], 4),
            ([{"tick": 2, "event": "fire"}], 4),
            ([{"tick": 2, "event": "fire", "actor": None}], 4),
            ([{"tick": 2, "event": "fire", "actor": True}], 4),
            ([{"tick": 2, "event": "fire", "actor": 1.5}], 4),
            ([{"tick": 2, "event": "fire", "actor": ""}], 4),
            ([{"tick": 2, "event": "fire", "actor": (1, [2])}], 4),
            ([{"tick": 2, "event": "fire", "actor": 1, "shots": 0}], 4),
            ([{"tick": 2, "event": "fire", "actor": 1, "shots": -2}], 4),
            ([{"tick": 2, "event": "fire", "actor": 1, "shots": None}], 4),
            ([{"tick": 2, "event": "fire", "actor": 1, "shots": True}], 4),
            ([{"tick": 5, "event": "fire", "actor": 1, "flight_ticks": -1}], 4),
            ([{"tick": 5, "event": "fire", "actor": 1, "impact": 4}], 4),
            ([{"tick": 5, "event": "fire", "actor": 1, "impact": -1}], 4),
            ([{"tick": 5, "event": "fire", "actor": 1, "flight_ticks": 2, "impact": 8}], 4),
            ([{"tick": 5, "event": "fire", "actor": 1, "flight_ticks": 2, "impact": 6}], 4),
            ([{"tick": 5, "event": "fire", "actor": 1, "flight_ticks": 2.0}], 4),
            ([{"tick": 5, "event": "fire", "actor": 1, "impact": False}], 4),
            # Reversed tick order (same shooter, cross shooter, and mixed non-fire).
            ([{"tick": 5, "event": "fire", "actor": 1}, {"tick": 4, "event": "fire", "actor": 1}], 4),
            ([{"tick": 5, "event": "fire", "actor": 1}, {"tick": 4, "event": "fire", "actor": 2}], 4),
            ([{"tick": 5, "event": "damage", "actor": 1}, {"tick": 4, "event": "fire", "actor": 1}], 4),
        ]
        for evs, hz in bad_calls:
            with self.subTest(evs=evs, hz=hz):
                with self.assertRaises(ValueError):
                    assess(evs, hz)

    def test_real_world_events_compatibility_and_drift_vs_deadlines(self):
        # Run an actual World with 3 seats and 1.8s reload at 4Hz; verify assess reads live events
        # and reveals the 0.6.9 per-shot ceil drift against ideal rational deadlines.
        rules = Rules.from_dict({
            "schema": "sim.rules.v1",
            "label": "weapon-timing-check",
            "types": {
                "shooter": dict(hp=100, speed=0.0, sight=20.0, radius=0.25, attack=1,
                                reach=10.0, reload=1.8, windup=0.0, projectile=8.0, accuracy=1.0, shots=1),
                "runner": dict(hp=500, speed=1.5, sight=10.0, radius=0.25, attack=0, reach=0.0, reload=2.0),
                "dummy": dict(hp=500, speed=0.0, sight=10.0, radius=0.25, attack=0, reach=0.0, reload=2.0),
            },
            "techs": {},
        })
        w = World(Grid.plain(32, 24), [Slot(1), Slot(2), Slot(3)],
                  rules=rules, hz=4, limit_s=60)
        a = w.spawn(1, "shooter", (6.0, 10.0))
        b = w.spawn(2, "dummy", (10.5, 10.0))
        c = w.spawn(3, "runner", (10.5, 16.0))
        a2 = w.spawn(1, "shooter", (6.0, 16.0))
        w.issue({
            1: [Order(a, "attack", w.contact_id(1, b)), Order(a2, "attack", w.contact_id(1, c))],
            3: [Order(c, "move", point=(26.0, 16.0))],
        })
        for _ in range(42):
            w.step()

        report = assess(w.events, w.hz)
        self.assertEqual(report["hz"], 4)
        sa = report["shooters"][a]
        self.assertEqual(sa["first_tick"], 1)
        self.assertEqual(sa["fires"], 6)
        self.assertEqual(sa["intervals"], (8, 8, 8, 8, 8))
        self.assertEqual(sa["flight_ticks"], {2: 6})
        self.assertEqual(sa["nominal_impacts"], tuple(t + 2 for t in sa["fire_ticks"]))
        # Compare against ideal drift-free rational schedule for the same first_tick and count.
        ideal = deadlines(sa["first_tick"], 1.8, w.hz, sa["fires"])
        self.assertEqual(ideal, (1, 9, 16, 23, 30, 37))
        self.assertEqual(sa["fire_ticks"][-1] - ideal[-1], 4)

        # Runner dodged at least one shot, yet nominal_impacts still matches fire schedule only.
        misses = [e for e in w.events if e["event"] == "miss" and e["actor"] == a2]
        self.assertGreaterEqual(len(misses), 1)
        sa2 = report["shooters"][a2]
        self.assertEqual(len(sa2["nominal_impacts"]), sa2["fires"])


if __name__ == "__main__":
    unittest.main()
