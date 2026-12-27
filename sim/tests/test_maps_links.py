"""Cross-check opening access against Grid.route after each possible small clearing."""
from copy import deepcopy
from itertools import combinations
from types import SimpleNamespace
import unittest

from sim.map import Grid
from sim.maps.access import opening_access


def actor(owner, pos):
    return SimpleNamespace(owner=owner, pos=pos, kind="worker", inside=0, builders_needed=0)


class LandLinks(unittest.TestCase):
    starts = {"1": (2.5, 2.5), "2": (13.5, 2.5)}

    def evaluate(self, grid, workers, starts=None):
        starts = starts or self.starts
        world = SimpleNamespace(grid=grid, units=dict(enumerate(workers)))
        examples = {}
        before = deepcopy(vars(grid))
        info = opening_access(world, starts, [], "worker", examples=examples)
        self.assertEqual(vars(grid), before)
        self.assertEqual(info, opening_access(world, starts, [], "worker"))
        self.assertNotIn("clearingExamples", info)
        return info["landLinks"], examples

    @staticmethod
    def brute(grid, origins, goal):
        items = sorted(grid.forest)
        for size in range(len(items)+1):
            for picked in combinations(items, size):
                trial = deepcopy(grid)
                trial.set_forest(grid.forest - set(picked))
                if any(trial.route(p, goal, "land", 3) for p in origins):
                    return size
        return None

    def test_cost_and_illustration_match_every_small_clearing(self):
        # Two ways around solid rock. One endpoint itself must be cleared.
        for cells in (((7, 1), (8, 1), (7, 3)), ((10, 1), (10, 3)),
                      ((7, 1), (7, 3), (8, 3), (10, 1), (10, 3))):
            grid = Grid(["#"*16, "."*11+"#"*5, "."*4+"#"*12, "."*11+"#"*5, "#"*16])
            grid.set_forest(set(cells))
            homes = {**self.starts, "2": (13.25, 2.5)}
            a, b = homes.values()
            villagers = [actor(1, (1.5, 2.5))]
            links, examples = self.evaluate(grid, villagers, homes)
            link, other = links
            exits = grid.around(a, 4, "land")
            self.assertGreater(link["exits"], 0)
            self.assertEqual(link["openExits"], 0)
            self.assertEqual(link["exitTrees"], self.brute(grid, exits, b))
            self.assertEqual(link["workerTrees"], self.brute(grid, [villagers[0].pos], b))
            removed = set(map(tuple, examples["1-2"]))
            self.assertLessEqual(removed, grid.forest)
            self.assertEqual(len(removed), link["exitTrees"])
            after = deepcopy(grid)
            after.set_forest(grid.forest - removed)
            self.assertTrue(any(after.route(p, b, "land", 3) for p in exits))
            self.assertEqual(other["workers"], 0)
            self.assertIsNone(other["workerTrees"])

    def test_worker_on_far_side_cannot_be_counted_as_an_exit(self):
        grid = Grid(["."*16]*5)
        grid.set_forest({(7, y) for y in range(5)})
        links, examples = self.evaluate(grid, [actor(1, (1.5, 2.5)), actor(1, (11.5, 1.5))])
        self.assertEqual([line["exitTrees"] for line in links], [1, 1])
        self.assertEqual(links[0]["openWorkers"], 1)
        self.assertEqual(links[0]["workerTrees"], 0)
        self.assertEqual(set(examples), {"1-2", "2-1"})

    def test_water_and_buildings_are_not_removable_and_fords_are_open(self):
        grid = Grid([".......~........"]*5)
        grid.set_forest({(8, 2)})
        links, examples = self.evaluate(grid, [])
        self.assertTrue(all(p["exits"] and p["exitTrees"] is None for p in links))
        self.assertEqual(examples, {})
        grid = Grid([".......~........"]*2+[".......=........"]+[".......~........"]*2)
        grid.set_forest({(9, 3)})
        for wall, expected in ((False, 0), (True, None)):
            if wall:
                grid.solid[7, 2] = 123
            links, examples = self.evaluate(grid, [])
            self.assertEqual([p["exitTrees"] for p in links], [expected, expected])
            self.assertEqual(examples, {})

    def test_checking_every_exit_can_change_the_answer(self):
        grid = Grid(["...#............"]*5)
        links, examples = self.evaluate(grid, [actor(1, (2.5, 1.5))])
        a, b = self.starts.values()
        self.assertFalse(grid.route(grid.around(a, 4, "land")[0], b, "land", 3))
        self.assertGreater(links[0]["openExits"], 0)
        self.assertLess(links[0]["openExits"], links[0]["exits"])
        self.assertEqual(links[0]["exitTrees"], 0)
        self.assertIsNone(links[0]["workerTrees"])
        self.assertIsNone(links[1]["workerTrees"])
        self.assertEqual(examples, {})

    def test_no_exits_and_no_workers_are_distinct_from_open_land(self):
        grid = Grid(["#"*16]*5)
        links, examples = self.evaluate(grid, [])
        self.assertEqual(len(links), 2)
        for link in links:
            self.assertEqual([link[k] for k in ("exits", "openExits", "workers", "openWorkers")], [0]*4)
            self.assertIsNone(link["exitTrees"])
            self.assertIsNone(link["workerTrees"])
        self.assertEqual(examples, {})
