"""Immutable terrain and definitions may be shared, evolving state must not be."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from sim.map import Grid
from sim.match import Match
from sim.per.host_match import Schedule, ScriptMatch
from sim.rules import Rules
from sim.session import Session
from sim.tests.test_host_match import branching


class WorkingCopyTests(TestCase):
    def test_grid_fork_has_private_overlays_and_metadata(self):
        g = Grid(["....."]*5, [list(range(5)) for _ in range(5)])
        g.set_forest([(4, 3)])
        g.solid[(1, 1)] = 8
        g.walkable.add(8)
        g.annotations = {"check": [1]}
        child = deepcopy(g)
        self.assertIs(child.heights, g.heights)
        self.assertIs(child.rows, g.rows)
        self.assertIs(child.forest, g.forest)
        child.set_forest([])
        child.walkable.discard(8)
        child.solid.clear()
        child.annotations["check"].append(2)
        self.assertEqual((g.revision, g.forest, g.walkable, g.solid, g.annotations),
                         (1, {(4, 3)}, {8}, {(1, 1): 8}, {"check": [1]}))

    def test_profile_tables_and_callback_state_are_not_published_on_failure(self):
        game = Session.match(Match(), manual=(1, 2), rules=Rules.load())
        ref = game._world.players[1]
        snapshot = game.dumps()

        def invalid(world):
            player = world.players[1]
            self.assertIsNot(player.types, ref.types)
            self.assertIsNot(player.definitions, ref.definitions)
            self.assertIs(player.types["villager"], ref.types["villager"])
            player.types.clear()
            player.definitions.clear()
            world.grid.solid.clear()
            raise ValueError("after advance")

        with patch("sim.session.core.audit", side_effect=invalid):
            with self.assertRaisesRegex(ValueError, "after advance"):
                game.step({1: [], 2: []})
        self.assertIn("villager", ref.types)
        self.assertTrue(ref.definitions)
        self.assertEqual(game.dumps(), snapshot)
        game.step({1: [], 2: []})
        self.assertEqual(game.dumps(), Session.loads(game.dumps()).dumps())

    def test_seat_data_isolated_after_scan_and_fork(self):
        pkg = branching()
        game = ScriptMatch(Match(), {1: pkg, 2: pkg}, schedule=Schedule(allow_approximate=True))
        game.step()
        original = game._policy(1).ai
        other = deepcopy(original)
        self.assertIs(other.fired, original.fired)
        self.assertTrue(other.fired)
        for key in ("objects", "constants", "ids", "lines", "classes", "techs", "_class_ids", "base"):
            getattr(other.catalog, key).clear()
            self.assertTrue(getattr(original.catalog, key))
        other.goals.clear()
        other.fired = ()
        self.assertTrue(original.goals)
        self.assertTrue(original.fired)
        self.assertTrue(game._policy(2).ai.catalog.constants)
