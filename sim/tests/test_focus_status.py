"""Build 188329 paired focus probes. Never turn zero into an extra seat."""
from unittest import TestCase

from sim.match import Match, openings, setup
from sim.model import amended
from sim.native.ai import use_native_ai
from sim.per import host_snapshot
from sim.per.host_controller import for_match
from sim.per.host_match import Schedule, ScriptMatch
from sim.per.host_restart import machine_digest
from sim.session import ReplayError
from sim.tests.test_host_match import local
from sim.tests.test_host_vm import script
from sim.tests.test_native_ai import LIBRARY, needs_library


FLAG = "script_focus_zero_status"
LEGACY = "script_focus_zero_valid"
TAG = "player:focus-zero-status"


def probe(value, direct):
    # Save the two checks independently on the write scan and the next scan.
    write = (f"(set-strategic-number sn-focus-player-number {value})" if direct
             else f"(set-goal 93 {value}) (up-modify-sn sn-focus-player-number g:= 93)")
    def sample(phase, goal):
        return f"""
        (defrule (goal 90 {phase}) (up-compare-sn 251 c:== {value}) => (up-modify-goal {goal} c:+ 4))
        (defrule (goal 90 {phase}) (player-valid focus-player) => (up-modify-goal {goal} c:+ 2))
        (defrule (goal 90 {phase}) (player-in-game focus-player) => (up-modify-goal {goal} c:+ 1))
        """
    return f"""
      {sample(2, 92)}
      (defrule (goal 90 2) => (set-goal 90 3))
      (defrule (true) => (set-goal 91 0) (set-goal 92 0) {write} (set-goal 90 1) (disable-self))
      {sample(1, 91)}
      (defrule (goal 90 1) => (set-goal 90 2))
    """


class FocusStatus(TestCase):
    def setUp(self):
        self.cfg = Match(limit_s=60)
        self.world, _ = setup(self.cfg, seed=11)
        self.view = self.world.observe(2)

    def host(self, text, options, *, approximate=True, fast=True):
        return for_match(script(text), self.cfg, 2, humans=(1,), seed=11, book=openings() | options,
                         allow_approximate=approximate, batch_misses=fast)

    def read(self, value, direct, options, fast=True):
        c = self.host(probe(value, direct), options, fast=fast)
        for tick in (0, self.view.hz):
            self.assertEqual(c(amended(self.view, tick=tick)), ())
            c.acknowledge(tick, ())
            if not tick:
                self.assertEqual(c.goals[92], 0)
            self.assertEqual(c.approximation_counts.get(TAG, 0), 2 if not value and options.get(FLAG) else 0)
        return (c.goals[91], c.goals[92]), machine_digest(c)

    def test_both_writes_both_scans_and_historical_controls(self):
        for direct in (True, False):
            for value, expected in ((1, 7), (2, 7), (0, 7), (4, 4)):
                with self.subTest(value=value, direct=direct):
                    now = self.read(value, direct, {FLAG: True})
                    self.assertEqual(now[0], (expected, expected))
                    self.assertEqual(now, self.read(value, direct, {FLAG: True}, fast=False))
                    control = self.read(value, direct, {})
                    self.assertEqual(control, self.read(value, direct, {FLAG: False}))
                    old = self.read(value, direct, {LEGACY: True})
                    if value:
                        self.assertEqual(now, control)
                        self.assertEqual(now, old)
                    else:
                        self.assertEqual(control[0], (4, 4))
                        self.assertEqual(old[0], (6, 6))

    def test_never_implies_a_roster_entry_or_direct_zero(self):
        c = self.host("""
          (defrule (player-valid focus-player) => (set-goal 1 1))
          (defrule (player-in-game focus-player) => (set-goal 2 1))
          (defrule (true) => (set-strategic-number 249 0) (set-strategic-number 251 0))
          (defrule (player-valid 0) => (set-goal 3 1))
          (defrule (player-in-game 0) => (set-goal 4 1))
          (defrule (player-valid target-player) => (set-goal 5 1))
          (defrule (player-in-game target-player) => (set-goal 6 1))
          (defrule (player-resigned focus-player) => (set-goal 7 1))
          (defrule (player-computer focus-player) => (set-goal 8 1))
          (defrule (stance-toward focus-player enemy) => (set-goal 9 1))
          (defrule (player-valid -206) (player-in-game -206) =>
            (up-get-focus-fact 30 0 10) (up-full-reset-search)
            (up-find-remote c: 904 c: 8) (up-get-search-state 20))
          (defrule (true) => (set-strategic-number 251 -1))
          (defrule (player-valid focus-player) => (set-goal 11 1))
          (defrule (player-in-game focus-player) => (set-goal 12 1))
        """, {FLAG: True})
        self.assertFalse(c(self.view))
        self.assertTrue(all(k not in c.goals for k in (*range(1, 10), 11, 12)))
        self.assertEqual((c.goals[10], c.goals[22]), (-1, 0))
        self.assertEqual(c.approximation_counts[TAG], 2)
        self.assertEqual(self.world.observe(2), self.view)

    def test_strict_invalid_and_conflicting_switches(self):
        for val in (1, 0, "false", None, []):
            with self.subTest(val=val), self.assertRaisesRegex(ValueError, FLAG):
                self.host(probe(0, False), {FLAG: val})
        with self.assertRaisesRegex(ValueError, FLAG):
            self.host(probe(0, False), {FLAG: True}, approximate=False)
        with self.assertRaisesRegex(ValueError, FLAG):
            self.host(probe(0, False), {FLAG: True, LEGACY: True})

    def test_restore_between_the_two_scans_checks_policy_before_advance(self):
        def make(book):
            return ScriptMatch(self.cfg, {2: local(probe(0, False))}, idle=(1,), seed=11,
                               schedule=Schedule(every=2, allow_approximate=True), book=openings() | book)
        base = make({FLAG: True})
        base.run(1)
        self.assertEqual(base.scan_summary(2, goals=(91, 92))["goals"], {91: 7, 92: 0})
        raw = host_snapshot.dumps(base)
        for book in ({}, {LEGACY: True}):
            wrong = make(book)
            before = host_snapshot.dumps(wrong)
            with self.assertRaises(ReplayError):
                host_snapshot.loads(wrong, raw)
            self.assertEqual(host_snapshot.dumps(wrong), before)
        copy = host_snapshot.loads(make({FLAG: True}), raw)
        for game in (base, copy):
            game.run(4)
            self.assertEqual(game.scan_summary(2, goals=(91, 92))["goals"], {91: 7, 92: 7})
        self.assertEqual(host_snapshot.dumps(base), host_snapshot.dumps(copy))

    @needs_library
    def test_native_zero_falls_back_to_the_same_host(self):
        for direct in (True, False):
            expected = self.read(0, direct, {FLAG: True})
            with use_native_ai(LIBRARY, minimum=1):
                self.assertEqual(self.read(0, direct, {FLAG: True}), expected)
