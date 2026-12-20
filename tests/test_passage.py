"""Integration of dynamic map obstacles, fog, gate permissions and controller resets."""
import unittest

from sim import Grid, Order, Slot, World
from sim.economy import audit
from sim.match import Match, openings, setup
from sim.run import run
from sim.session import Session


class PassageTests(unittest.TestCase):
    def test_same_tick_foundations_refresh_physics_without_refreshing_observation(self):
        from sim.native import NativeAPI
        api = NativeAPI("<mask-only>", None, dict.fromkeys(
            ("aoes_visible", "aoes_straight", "aoes_route", "aoes_advance")))
        for kind in ("house", "farm"):
            with self.subTest(kind=kind):
                w = World(Grid.plain(18, 8), [Slot(1, stock=(500,)*4), Slot(2)],
                          systems={"relations": {"gates": ["wall"]}}, hz=2)
                w.spawn(1, "wall", (2.5, 2.5))
                w.spawn(1, "mill", (4, 5))
                builder = w.spawn(1, "villager", (7.5, 3.5))
                scout = w.spawn(1, "scout", (8.95, 3.5))
                w.spawn(2, "scout", (15.5, 5.5))
                w.observe(1)
                old = w.travel_grid(1)
                before = api._mask(old, "land")[0]
                self.assertTrue(old.open(2, 2, "land"))
                self.assertFalse(w.travel_grid(2).open(2, 2, "land"))
                cell = 3*18+9
                self.assertTrue(before[cell])
                w.step({1: [Order(builder, "build", point=(10, 3), item=kind),
                            Order(scout, "move", point=(12.5, 3.5))]})
                self.assertEqual(w.counts["foundation"], 1)
                fresh = w.travel_grid(1)
                self.assertTrue(old.open(9, 3, "land"))
                self.assertIs(api._mask(old, "land")[0], before)
                self.assertIsNot(fresh, old)
                self.assertEqual(fresh.revision, w.grid.revision)
                self.assertEqual(fresh.open(9, 3, "land"), kind == "farm")
                self.assertEqual(api._mask(fresh, "land")[0][cell], kind == "farm")
                self.assertEqual(api._mask(fresh, "land")[0], fresh.navigation_mask("land"))
                self.assertNotIn((9, 3), w.routes[2].solid)
                self.assertEqual(w.units[scout].x > 9, kind == "farm")

    def test_tree_is_learned_and_forgotten_only_on_sight(self):
        w = World(Grid.plain(32, 6), [Slot(1), Slot(3), Slot(9)], hz=2)
        worker = w.spawn(1, "villager", (12.5, 3.5))
        scout = w.spawn(3, "scout", (17.5, 3.5))
        w.spawn(9, "villager", (30.5, 3.5))
        tree = w.resource("wood", (13.5, 3.5), 1, blocks=True)
        self.assertFalse(w.grid.open(13, 3, "land"))
        self.assertEqual(w.observe(9).resources, ())
        self.assertFalse(w.routes[3].open(13, 3, "land"))
        self.assertTrue(w.routes[9].open(13, 3, "land"))
        w.advance({3: [Order(scout, "move", point=(28.5, 3.5))]}, until=12)
        before = w.observe(3).resources
        old_revision = w.routes[3].revision
        self.assertEqual(before[0][3], 1)
        handle = w.resource_handle(1, tree)
        w.advance({1: [Order(worker, "gather", handle)]}, until=20)
        self.assertEqual(w.nodes[tree].amount, 0)
        self.assertEqual(w.counts["tree_cleared"], 1)
        self.assertTrue(w.grid.open(13, 3, "land"))
        self.assertEqual(w.observe(3).resources, before)
        self.assertEqual(w.routes[3].revision, old_revision)
        self.assertTrue(w.routes[1].open(13, 3, "land"))
        self.assertFalse(w.routes[3].open(13, 3, "land"))
        w.advance({3: [Order(scout, "move", point=(12.5, 2.5))]}, until=36)
        self.assertEqual(w.observe(3).resources[0][3], 0)
        self.assertGreater(w.routes[3].revision, old_revision)
        self.assertTrue(w.routes[3].open(13, 3, "land"))
        audit(w)

    def test_initial_forest_discovery_survives_harvesting_other_trees(self):
        grid = Grid.plain(30, 5)
        grid.set_forest([(8, 1), (25, 1)])
        w = World(grid, [Slot(2), Slot(8), Slot(5)], hz=2)
        worker = w.spawn(2, "villager", (6.5, 1.5))
        scout = w.spawn(5, "scout", (26.5, 1.5))
        tree = w.resource("wood", (7.5, 1.5), 1, blocks=True)
        w.observe(2)
        self.assertEqual(w.routes[8].forest, set())
        self.assertEqual(w.routes[2].forest, {(7, 1), (8, 1)})
        self.assertEqual(w.routes[5].forest, {(25, 1)})
        w.advance({2: [Order(worker, "gather", w.resource_handle(2, tree))],
                   5: [Order(scout, "move", point=(9.5, 2.5))]}, until=22)
        w.observe(5)
        self.assertEqual(w.grid.forest, grid.forest)
        self.assertEqual(w.routes[5].forest, grid.forest)
        self.assertEqual(w.routes[8].forest, set())
        self.assertEqual(w.routes[2].forest, {(8, 1)})
        audit(w)

    def test_last_tree_opens_a_blocked_route(self):
        w = World(Grid.plain(17, 1), [Slot(2)], hz=2)
        scout = w.spawn(2, "scout", (2.5, .5))
        worker = w.spawn(2, "villager", (8.5, .5))
        tree = w.resource("wood", (7.5, .5), 2, blocks=True)
        w.advance({2: [Order(scout, "move", point=(15.5, .5))]}, until=3)
        self.assertLess(w.units[scout].x, 7)
        self.assertGreater(w.counts["blocked"], 0)
        w.advance({2: [Order(worker, "gather", w.resource_handle(2, tree))]}, until=26)
        self.assertGreater(w.units[scout].x, 14)
        self.assertEqual(w.counts["tree_cleared"], 1)

    def test_illegal_tree_never_charges_or_mutates_the_map(self):
        w = World(Grid([".=~."]), [Slot(1)])
        w.spawn(1, "villager", (.5, .5))
        before = w.checksum()
        for x, name, blocks in ((.5, "wood", True), (1.5, "wood", True),
                                (3.5, "gold", True), (3.5, "wood", 1)):
            with self.assertRaises(ValueError):
                w.resource(name, (x, .5), 1, blocks=blocks)
            self.assertEqual(w.checksum(), before)

    def test_gate_access_is_per_seat_and_replans_when_permission_changes(self):
        w = World(Grid.plain(17, 1), [Slot(1, 4), Slot(5, 4), Slot(9, 7)],
                  systems={"relations": {"gates": ["wall"]}}, hz=2)
        gate = w.spawn(1, "wall", (8.5, .5))
        friend = w.spawn(5, "villager", (5.5, .5))
        rival = w.spawn(9, "villager", (12.5, .5))
        w.advance({5: [Order(friend, "move", point=(11.5, .5))],
                   9: [Order(rival, "move", point=(5.5, .5))]}, until=3)
        self.assertEqual(w.units[friend].x, 5.5)
        self.assertTrue(w.travel_grid(1).open(8, 0, "land"))
        self.assertFalse(w.travel_grid(5).open(8, 0, "land"))
        self.assertFalse(w.travel_grid(9).open(8, 0, "land"))
        receipt = w.issue({1: [Order(gate, "gate_allow", 5)]})
        self.assertFalse(receipt[0][2])
        self.assertFalse(w.travel_grid(5).open(8, 0, "land"))
        w.step()
        w.observe(5)
        self.assertTrue(w.travel_grid(5).open(8, 0, "land"))
        self.assertTrue(w.routes[5].open(8, 0, "land"))
        self.assertFalse(w.travel_grid(9).open(8, 0, "land"))
        self.assertFalse(w.routes[9].open(8, 0, "land"))
        closed = w.fork()
        closed.advance({1: [Order(gate, "gate_lock")]}, until=15)
        self.assertLess(closed.units[friend].x, 8)
        self.assertFalse(closed.travel_grid(1).open(8, 0, "land"))
        w.advance(until=15)
        self.assertGreater(w.units[friend].x, 9)
        self.assertGreater(w.units[rival].x, 9)
        w.advance({1: [Order(gate, "gate_revoke", 5)]}, until=17)
        self.assertFalse(w.travel_grid(5).open(8, 0, "land"))
        self.assertFalse(w.routes[5].open(8, 0, "land"))
        self.assertNotEqual(closed.checksum(), w.checksum())

    def test_map_and_resource_settings_survive_scenario_replay(self):
        cfg = dict(schema="sim.scenario.v1", slots=[dict(id=3)],
                   map=dict(rows=["....", "...."], heights=[[0, 0, 1, 1], [0, 0, 1, 1]]),
                   units=[dict(owner=3, label="v", kind="villager", pos=[1.5, .5])],
                   nodes=[dict(label="t", kind="wood", pos=[2.5, .5], amount=1, blocks=True)])
        game = Session.scenario(cfg)
        game.step({3: [Order(game.observe(3).own[0].id, "gather", -1)]}, ticks=24)
        self.assertEqual(game.observe(3).resources[0][3], 0)
        self.assertEqual(Session.loads(game.dumps()).checksum, game.checksum)
        flat = World(Grid.plain(2, 1), [Slot(1)])
        hill = World(Grid([".."], [[0, 1]]), [Slot(1)])
        self.assertNotEqual(flat.checksum(), hill.checksum())

    def test_generated_game_uses_real_terrain_and_resources_in_all_modes(self):
        book = openings()
        book["landscape"] = dict(hills={"count_per_seat": 1, "max_height": 3},
                                 river={"enabled": True}, minerals={"gold_per_seat": 1},
                                 forests={"groves_per_seat": 2, "wood_per_tree": 90})
        for terrain in ("open", "coast", "islands"):
            game = Match(teams=(7, 7, 4), terrain=terrain, limit_s=30)
            a, left = setup(game, seed=77, book=book)
            b, right = setup(game, seed=77, book=book, reverse=True)
            self.assertTrue(a.grid.forest)
            self.assertEqual({(a.grid.width - 1 - x, y) for x, y in a.grid.forest}, b.grid.forest)
            self.assertEqual(tuple(tuple(reversed(row)) for row in a.grid.heights), b.grid.heights)
            if terrain == "open":
                self.assertIn("=", "".join(a.grid.rows))
            for w, controllers in [(a, left), (b, right)]:
                run(w, controllers, interval=game.interval)
                self.assertIsNotNone(w.outcome)
                self.assertTrue(w.passage.trees)
                self.assertGreater(w.counts["accepted"], 0)
                audit(w)
