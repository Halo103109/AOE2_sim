import copy
import json
from fractions import Fraction
from math import ceil
from types import SimpleNamespace as NS
import unittest

from sim.attack_clock import AttackClock


def run(clock, u, spec, ticks, hz=4, blocked=()):
    """Fire whenever allowed, as combat.plan would; returns firing ticks."""
    w, shots = NS(hz=hz, tick=0), []
    for t in range(ticks):
        w.tick = t
        if t not in blocked and t >= max(u.ready, u.windup):
            shots.append(t)
            clock.fired(w, u, spec)
    return shots


class AttackClockTests(unittest.TestCase):
    def unit(self, uid=1):
        return NS(id=uid, ready=0, windup=0, aiming=7, hp=5)

    def test_fractional_reload_does_not_drift(self):
        u = self.unit()
        shots = run(AttackClock({}), u, NS(reload=2.03, windup=0.5), 400)
        self.assertEqual(shots, [ceil(Fraction("8.12")*i) for i in range(len(shots))])
        self.assertEqual(len(shots), 50)  # per-shot ceiling (9 ticks) would give 45

    def test_first_shot_and_fields(self):
        clock, u = AttackClock({}), self.unit()
        clock.fired(NS(hz=4, tick=10), u, NS(reload=0.3, windup=0.7))
        self.assertEqual((u.ready, u.windup, u.aiming, u.hp), (12, 13, 7, 5))
        self.assertEqual(clock.state(), [[1, "10", "14/5", 13, 4]])
        self.assertEqual(json.loads(json.dumps(clock.state())), clock.state())

    def test_windup_longer_than_reload_sets_period(self):
        shots = run(AttackClock({}), self.unit(), NS(reload=0.5, windup=1.1), 60, hz=3)
        self.assertEqual(shots, [ceil(Fraction("3.3")*i) for i in range(len(shots))])

    def test_saturation_is_one_shot_per_tick_without_debt(self):
        for spec in (NS(reload=0.3, windup=0), NS(reload=0, windup=0)):
            clock, u = AttackClock({}), self.unit()
            self.assertEqual(run(clock, u, spec, 10, hz=1), list(range(10)))
            self.assertGreater(Fraction(clock.state()[0][1]), 8)  # lag stays < 1 tick
        clock, u = AttackClock({}), self.unit()
        run(clock, u, NS(reload=0.3, windup=0), 10, hz=1)
        w = NS(hz=1, tick=10)
        clock.fired(w, u, NS(reload=5, windup=0))
        self.assertEqual(u.ready, 15)  # slow reload after saturation: no banked time

    def test_rate_change_affects_only_later_intervals(self):
        clock, u, w = AttackClock({}), self.unit(), NS(hz=4, tick=0)
        clock.fired(w, u, NS(reload=1.3, windup=0))
        self.assertEqual(u.ready, 6)
        w.tick = 6
        clock.fired(w, u, NS(reload=1, windup=0))  # ideal 5.2 kept, new period 4
        self.assertEqual((u.ready, clock.state()[0][1:3]), (10, ["26/5", "4"]))

    def test_late_shot_restarts_without_catch_up(self):
        clock, u = AttackClock({}), self.unit()
        shots = run(clock, u, NS(reload=1.3, windup=0), 50, blocked=range(10, 25))
        self.assertEqual(shots, [0, 6] + [25+ceil(Fraction("5.2")*i) for i in range(5)])

    def test_unexpected_tick_or_hz_change_restarts(self):
        clock, u = AttackClock({}), self.unit()
        clock.fired(NS(hz=4, tick=0), u, NS(reload=1.3, windup=0))
        clock.fired(NS(hz=4, tick=3), u, NS(reload=1.3, windup=0))  # early
        self.assertEqual((u.ready, clock.state()[0][1]), (9, "3"))
        clock.fired(NS(hz=8, tick=9), u, NS(reload=1.3, windup=0))
        self.assertEqual((u.ready, clock.state()[0][1:]), (20, ["9", "52/5", 20, 8]))

    def test_independent_units_remove_and_deepcopy(self):
        clock, a, b = AttackClock({}), self.unit(1), self.unit(2)
        clock.fired(NS(hz=4, tick=0), a, NS(reload=1.3, windup=0))
        clock.fired(NS(hz=4, tick=2), b, NS(reload=2, windup=0))
        snap = copy.deepcopy(clock)
        clock.fired(NS(hz=4, tick=6), a, NS(reload=1.3, windup=0))
        self.assertEqual(snap.state(), [[1, "0", "26/5", 6, 4], [2, "2", "8", 10, 4]])
        self.assertEqual(clock.state()[0][1], "26/5")
        clock.remove(1)
        clock.remove(99)
        self.assertEqual([r[0] for r in clock.state()], [2])
        replay = AttackClock({})
        replay.fired(NS(hz=4, tick=0), self.unit(1), NS(reload=1.3, windup=0))
        replay.fired(NS(hz=4, tick=2), self.unit(2), NS(reload=2, windup=0))
        self.assertEqual(replay.state(), snap.state())

    def test_rejects_bad_settings_and_inputs(self):
        for bad in (None, [], {"x": 1}, {"enabled": True}):
            with self.assertRaises((TypeError, ValueError)):
                AttackClock(bad)
        clock, u = AttackClock({}), self.unit()
        bad_inputs = [(NS(hz=4, tick=0), NS(reload=-1, windup=0)),
                      (NS(hz=4, tick=0), NS(reload=float("nan"), windup=0)),
                      (NS(hz=4, tick=0), NS(reload=1, windup=float("inf"))),
                      (NS(hz=4, tick=0), NS(reload=True, windup=0)),
                      (NS(hz=4, tick=0), NS(reload="1", windup=0)),
                      (NS(hz=0, tick=0), NS(reload=1, windup=0)),
                      (NS(hz=4.0, tick=0), NS(reload=1, windup=0)),
                      (NS(hz=4, tick=-1), NS(reload=1, windup=0))]
        for w, spec in bad_inputs:
            with self.assertRaises((TypeError, ValueError)):
                clock.fired(w, u, spec)
        self.assertEqual((clock.state(), u.ready, u.windup), ([], 0, 0))


if __name__ == "__main__":
    unittest.main()
