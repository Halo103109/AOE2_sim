"""Civilization, age and elapsed time from announced facts, never hidden stocks."""
from dataclasses import replace
from unittest import TestCase

from sim import Grid, Rules, Slot, World
from sim.per.host_catalog import Catalog
from sim.match import Match, openings
from sim.per import Seat, host_restart
from sim.per.host_controller import HostController
from sim.per.host_match import ScriptMatch
from sim.per.language import ScriptError
from sim.tests.test_host_match import local, simple
from sim.tests.test_host_vm import script


TEST = """
(defrule (true) =>
  (up-get-player-fact 7 current-age 0 60)
  (up-get-player-fact 7 current-age-time 0 61)
  (up-get-player-fact 7 civilization 0 62)
  (set-strategic-number sn-focus-player-number 7)
  (up-get-focus-fact current-age 0 63)
  (set-strategic-number sn-target-player-number 7)
  (up-get-target-fact civilization 0 64))
(defrule (players-civ 7 frankish) (players-current-age 7 == 1)
  (players-current-age-time 7 >= 1) => (set-goal 65 1))
(defrule (players-civ any-enemy frankish)
  => (up-get-player-fact this-any-enemy current-age 0 66))
"""


def match(*, flag=True, source=TEST):
    cfg = Match(teams=(1, 2), civs=("britons", "franks"), ages=(1, 2))
    rules = Rules.from_dict({"schema": "sim.rules.v1", "label": "test", "extends": "reference",
                             "civilizations": {c: {"label": c} for c in cfg.civs}})
    return ScriptMatch(cfg, {1: local(source), 2: simple()}, numbers={4: 1, 7: 2}, catalog=Catalog(rules),
                       book=openings() | {"public_roster": flag})


class AnnouncedFactsTests(TestCase):
    def test_public_facts_without_vision_and_renumbered_seats(self):
        root = match()
        self.assertFalse(root.observe(1).visible)
        self.assertFalse(root.observe(1).memory)
        root.step()
        goals = tuple(range(60, 67))
        self.assertEqual(list(root.scan_summary(1, goals=goals)["goals"].values()), [1, 0, 2, 1, 2, -1, 1])
        hz = root.observe(1).hz
        root.run(hz*2+1)
        self.assertEqual(list(root.scan_summary(1, goals=goals)["goals"].values()), [1, 2, 2, 1, 2, 1, 1])
        self.assertFalse(root.approximation_counts(1))
        rebuilt = host_restart.loads(match(), host_restart.dumps(root))
        self.assertEqual(rebuilt.report(), root.report())

    def test_unannounced_age_and_foreign_stock_still_fail_closed(self):
        with self.assertRaisesRegex(ScriptError, "private:unknown:19"):
            match(flag=False).step()
        for fact, key in (("food-amount", 5), ("gold-amount", 8), ("allied-goal", 36)):
            with self.subTest(fact=fact), self.assertRaisesRegex(ScriptError, "private:unknown:"+str(key)):
                match(source=f"(defrule (true) => (up-get-player-fact 7 {fact} 0 68))").step()

    def test_skipped_scans_measure_since_the_announcement_not_since_observation(self):
        root = match()
        v = root.observe(1)
        rows = tuple((p, civ, 3, 1) if p == 2 else (p, civ, age, tick)
                     for p, civ, age, tick in v.public_roster)
        ai = root._policy(1).ai
        ai(replace(v, tick=v.hz*4, public_roster=rows))
        self.assertEqual((ai.goals[60], ai.goals[61], ai.goals[63]), (2, 3, 2))

    def test_empty_foreign_civ_is_not_filled_from_own_package(self):
        g = Grid.plain(40, 40)
        w = World(g, [Slot(1), Slot(2)], public_roster=True)
        ai = HostController(script("(defrule (true) => (up-get-player-fact 2 civilization 0 60))"),
                            Seat(1, g.rows, {1: (6, 6), 2: (34, 34)}, civ="britons"), rules=w.rules)
        with self.assertRaisesRegex(ScriptError, "civilization:unknown"):
            ai(w.observe(1))
