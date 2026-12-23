"""Committed scan diagnostics. Never a policy input or a persisted side channel."""
import json
from unittest import TestCase

from sim.match import Match
from sim.per import host_restart
from sim.per.host_benchmark import measure
from sim.per.host_match import ScriptMatch, Schedule
from sim.per.language import ScriptError
from sim.tests.test_host_match import local, simple


PREFIX = "number:numeric-prefix"
ZERO = "math:zero-divisor-preserve"
PROG = """
(defrule (true) => (set-goal 1 5-units) (set-goal 2 3-units))
(defrule (game-time >= 1) => (up-modify-goal 1 c:z/ 0))
"""


def make():
    return ScriptMatch(Match(), {1: local(PROG), 2: simple()},
                       schedules={1: Schedule(every=2, allow_approximate=True,
                                             auto_gather=True, between_scans=True)})


class MatchTraceTests(TestCase):
    def test_only_committed_per_calls_are_seen(self):
        host = make()
        for k in (True, 3, 1.0, None):
            with self.assertRaises(ValueError):
                host.approximation_counts(k)
        self.assertEqual(host.approximation_counts(1), {})
        host.preview_scan(1)
        self.assertEqual(host.approximation_counts(1), {})
        host.step()
        first = host.approximation_counts(1)
        self.assertEqual(first, {PREFIX: dict(calls=2, scans=1, first_tick=0, first_rule=0)})
        host.step()
        self.assertEqual(host.approximation_counts(1), first)
        first[PREFIX]["calls"] = 1000
        host.run(7)
        result = host.approximation_counts(1)
        self.assertEqual(result[PREFIX], dict(calls=8, scans=4, first_tick=0, first_rule=0))
        hz = host.observe(1).hz
        later = [tick for tick in range(0, 7, 2) if tick >= hz]
        self.assertEqual(result[ZERO], dict(calls=len(later), scans=len(later),
                                           first_tick=later[0], first_rule=1))
        self.assertEqual(host.approximation_counts(2), {})
        self.assertEqual(json.loads(json.dumps(result)), result)
        self.assertNotIn("first_rule", json.dumps(host.report()))

    def test_replay_rebuilds_without_recording_probes(self):
        host = make()
        host.run(5)
        clone = host.fork()
        raw = host_restart.dumps(host)
        self.assertNotIn(b"numeric-prefix", raw)
        restored = host_restart.loads(make(), raw)
        split = host.approximation_counts(1)
        host.run(10)
        self.assertNotEqual(host.approximation_counts(1), split)
        for peer in (clone, restored):
            self.assertEqual(peer.approximation_counts(1), split)
            peer.run(10)
            self.assertEqual(peer.approximation_counts(1), host.approximation_counts(1))
            self.assertEqual(peer.report(), host.report())
        self.assertTrue(measure(make, split_tick=5, end_tick=10)["consistent"])

    def test_failed_later_seat_does_not_publish_counts(self):
        host = ScriptMatch(Match(), {1: local(PROG), 2: local(PROG)},
                           schedules={1: Schedule(allow_approximate=True)})
        with self.assertRaises(ScriptError):
            host.step()
        self.assertEqual(host.turn.tick, 0)
        self.assertEqual(host.approximation_counts(1), {})
        self.assertEqual(host.approximation_counts(2), {})
