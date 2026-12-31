"""Public probes for the optional enemy count approximation."""
from unittest import TestCase

from sim import Grid, Slot, World
from sim.match import Match, openings
from sim.model import Contact, amended
from sim.per import Seat, host_snapshot
from sim.per.host_controller import HostController
from sim.per.host_match import Schedule, ScriptMatch
from sim.per.host_restart import machine_digest
from sim.session.codec import ReplayError
from sim.tests.test_host_match import local
from sim.tests.test_host_vm import script


FLAG = "script_explored_counts"


def source():
    return """
      (defrule (players-building-count 2 == 2) => (set-goal 10 1))
      (defrule (players-building-type-count 2 house == 2) => (set-goal 11 1))
      (defrule (players-unit-count 2 == 1) => (set-goal 12 1))
      (defrule (players-unit-type-count 2 militia == 1) => (set-goal 13 1))
      (defrule (true) => (set-strategic-number sn-focus-player 2)
                         (up-get-focus-fact 25 74 14)
                         (up-get-player-fact 2 27 0 15))
      (defrule (cc-players-unit-type-count 2 militia == 0) => (set-goal 16 1))
      (defrule (building-count == 1) => (set-goal 17 1))
    """


class ExploredCounts(TestCase):
    def setUp(self):
        self.w = World(Grid.plain(44, 24), [Slot(1), Slot(2)], hz=2)
        self.w.spawn(1, "town_center", (5, 10))
        self.w.spawn(2, "town_center", (38, 10))
        self.seat = Seat(1, self.w.grid.rows, {1: (5, 10), 2: (38, 10)})
        self.home = self.w.observe(1)

    def host(self, text=None, *, flag=True, fast=True, approximate=True):
        book = openings()
        if flag is not None:
            book = dict(book, script_explored_counts=flag)
        return HostController(script(text or source()), self.seat, rules=self.w.rules,
                              book=book, allow_approximate=approximate, batch_misses=fast)

    def sample(self, tick=100):
        return amended(self.home, tick=tick, memory=(
            Contact(1, 2, "house", (31, 9), 100, 92, True),
            Contact(2, 2, "house", (34, 9), 1, 97, False),
            Contact(3, 2, "militia", (30.5, 9.5), 33, 99, True)))

    def test_typed_total_and_focus_include_spotted_foundations(self):
        v = self.sample()
        checks = []
        for fast in (True, False):
            c = self.host(fast=fast)
            self.assertEqual(c(v), ())
            self.assertEqual(c.goals, {i: 2 if i == 15 else 1 for i in range(10, 18)})
            self.assertEqual(c.approximation_counts["count:explored-contacts"], 6)
            self.assertIn("count:visible-only", c.approximation_counts)
            checks.append(machine_digest(c))
        self.assertEqual(*checks)

    def test_legacy_and_explicit_false(self):
        results = []
        for setting in (None, False):
            c = self.host(flag=setting)
            c(self.sample())
            self.assertEqual(c.goals, {14: 0, 15: 0, 16: 1, 17: 1})
            self.assertNotIn("count:explored-contacts", c.approximation_counts)
            results.append(machine_digest(c))
        self.assertEqual(*results)

    def test_fog_expiry_reobservation_and_duplicate_handles(self):
        seen = self.sample()
        c = self.host()
        c(amended(seen, tick=599))
        self.assertEqual((c.goals[14], c.goals[15]), (1, 2))
        c(amended(seen, tick=600))
        self.assertEqual((c.goals[14], c.goals[15]), (0, 0))
        c(amended(seen, tick=602, visible=(Contact(1, 2, "house", (31, 9), 5, 602, False),)))
        self.assertEqual(c.goals[15], 1)
        c(amended(seen, tick=604, visible=(Contact(1, 2, "house", (31, 9), 8, 604, False),),
                  memory=(Contact(1, 2, "house", (31, 9), 6, 603, False),)))
        self.assertEqual(c.goals[15], 1)
        c(amended(self.home, tick=606))
        self.assertEqual(c.goals[15], 0)

    def test_hidden_removal_and_new_building_do_not_cross_fog(self):
        self.w.spawn(1, "scout", (28.5, 9.5))
        home = self.w.spawn(2, "house", (30, 10))
        known = self.w.observe(1)
        self.assertTrue(any(x.kind == "house" for x in known.visible))
        scout = next(u for u in self.w.units.values() if u.kind == "scout")
        self.w.kill(scout, 0)
        self.w.step()
        other = self.w.fork()
        other.kill(other.units[home], 0)
        other.spawn(2, "house", (36, 18))
        self.w.step()
        other.step()
        views = self.w.observe(1), other.observe(1)
        self.assertEqual(*views)
        self.assertFalse(views[0].visible)
        self.assertEqual([c.kind for c in views[0].memory], ["house"])
        machines = []
        for v in views:
            c = self.host()
            c(v)
            self.assertEqual(c.goals[15], 1)
            machines.append(machine_digest(c))
        self.assertEqual(*machines)

    def test_a_fogged_line_count_can_drive_a_real_paid_order(self):
        # This probe deliberately asks for *positive* evidence of two types.
        w = World(Grid.plain(44, 24), [Slot(1, stock=(100, 100, 100, 100), age=2), Slot(2)], hz=2)
        w.spawn(1, "town_center", (5, 10))
        w.spawn(2, "town_center", (38, 10))
        w.spawn(1, "barracks", (9.5, 7.5))
        scout = w.spawn(1, "scout", (28.5, 9.5))
        w.spawn(2, "house", (30, 10))
        w.spawn(2, "militia", (30.5, 8.5))
        self.assertEqual({u.kind for u in w.observe(1).visible}, {"house", "militia"})
        w.kill(w.units[scout], 0)
        w.step()
        self.assertFalse(w.observe(1).visible)
        probe = """
          (defrule (true) => (set-strategic-number sn-focus-player 2)
                             (up-get-focus-fact 25 -296 7))
          (defrule (goal 7 1) (players-building-count 2 > 0) (can-train spearman)
                   => (train spearman))
        """
        for enabled in (False, True):
            game = w.fork()
            host = self.host(probe, flag=enabled)
            commands = host(game.observe(1))
            self.assertEqual(host.goals[7], int(enabled))
            self.assertEqual([(o.verb, o.item) for o in commands],
                             [("train", "spearman")] if enabled else [])
            self.assertEqual([r[2] for r in game.issue({1: commands})], [""] if enabled else [])
            self.assertEqual(game.observe(1).stock, (65, 75, 100, 100) if enabled else (100,) * 4)
            for _ in range(60):
                game.step()
            self.assertEqual(sum(u.kind == "spearman" for u in game.observe(1).own), int(enabled))

    def test_memory_does_not_become_a_command_target(self):
        c = self.host("""
          (defrule (players-unit-count 2 == 1) => (set-goal 1 1))
          (defrule (enemy-units-in-town) => (set-goal 2 1))
        """)
        v = amended(self.home, tick=6, memory=(Contact(10, 2, "militia", (5, 9), 30, 5, True),))
        self.assertFalse(v.visible)
        self.assertEqual(c(v), ())
        self.assertEqual(c.goals, {1: 1})

    def test_invalid_setting_and_strict_host_fail_closed(self):
        with self.assertRaisesRegex(ValueError, FLAG):
            self.host(flag=1)
        with self.assertRaisesRegex(ValueError, FLAG):
            self.host(approximate=False)

    def test_full_restart_keeps_configuration_and_cannot_cross(self):
        def match(setting):
            return ScriptMatch(Match(spacing=35, limit_s=80), {1: local(source())}, idle=(2,),
                               book=dict(openings(), script_explored_counts=setting),
                               schedule=Schedule(every=2, allow_approximate=True))
        source_match = match(True)
        source_match.run(8)
        raw = host_snapshot.dumps(source_match)
        other = match(False)
        with self.assertRaises(ReplayError):
            host_snapshot.loads(other, raw)
        self.assertEqual(other.turn.tick, 0)
        copy = host_snapshot.loads(match(True), raw)
        for game in (copy, source_match):
            game.run(14)
        self.assertEqual(host_snapshot.dumps(copy), host_snapshot.dumps(source_match))
