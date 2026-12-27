"""Siting using a seat's map memory. No adjudicator objects in the controller."""
from dataclasses import replace
from math import dist
import os
import unittest

from sim.maps.fog import empty, refresh
from sim.settlement import Decisions
from sim.tests.test_exits import survey


class ImportedSiting(unittest.TestCase):
    def test_first_order_cannot_depend_on_the_unexplored_corner(self):
        worlds = [survey(hidden=h, enabled=False) for h in (False, True)]
        for w, bot in worlds:
            bot.grid = empty(w)
            refresh(w, {1: bot})
            self.assertEqual(bot.grid.explored[15][16], "0")
        self.assertEqual(worlds[0][0].observe(1), worlds[1][0].observe(1))
        first = [bot(w.observe(1)) for w, bot in worlds]
        self.assertEqual(first[0], first[1])
        self.assertEqual(first[0][0].verb, "move")
        sites = []
        for (w, bot), actions in zip(worlds, first, strict=True):
            stock = tuple(w.players[1].stock)
            w.advance({1: actions}, until=3)
            self.assertEqual(tuple(w.players[1].stock), stock)
            refresh(w, {1: bot})
            self.assertEqual(bot.grid.explored[15][16], "1")
            order, = bot(w.observe(1))
            self.assertEqual(order.verb, "build")
            sites.append(order.point)
            w.step({1: [order]})
            self.assertEqual(w.counts["foundation"], 1)
            self.assertEqual(w.counts["rejected"], 0)
        self.assertNotEqual(*sites)

    def test_partial_survey_improves_visibility_without_spending(self):
        w, bot = survey(hidden=False, enabled=False)
        bot.grid = g = empty(w)
        # Exercise the first decision with an empty mask. At sight 4 an
        # outside position cannot observe the entire 4 x 4 lot at once.
        d = Decisions(bot, w.observe(1))
        worker, = d.workers
        d.types = {**d.types, worker.kind: replace(d.types[worker.kind], sight=4)}
        building = d.types[bot.book["base"]]
        point = (14, 16)
        occupied = set()
        budget = tuple(d.budget)
        self.assertEqual(d.start(worker, building, point, occupied), "move")
        self.assertEqual(tuple(d.budget), budget)
        self.assertEqual(occupied, set(g.footprint(point, building.dimensions)))
        reach = d.types[worker.kind].sight
        options = g.around(point, reach, "land", occupied, bot.facing)

        def visible(p):
            return sum(dist(p, (x+.5, y+.5)) <= reach for x, y in occupied)

        best = max(map(visible, options))
        self.assertLess(best, len(occupied))
        self.assertGreater(best, 0)
        q = d.sent[worker.id].point
        self.assertEqual(visible(q), best)
        self.assertEqual(dist(q, worker.pos), min(dist(t, worker.pos) for t in options if visible(t) == best))
        types = d.types
        d = Decisions(bot, w.observe(1))
        d.types = types
        self.assertFalse(d.start(worker, building, point, {(int(x), int(y)) for x, y in options}))
        self.assertFalse(d.sent)

    def test_memory_and_explicit_live_survey_keep_distinct_contracts(self):
        for enabled, expected in ((False, "build"), (True, "move")):
            w, bot = survey(hidden=False, enabled=enabled)
            bot.grid = empty(w)
            bot.grid.explored = ("1"*w.grid.width,) * w.grid.height
            self.assertEqual(bot(w.observe(1))[0].verb, expected)
        w, bot = survey(hidden=True, enabled=False)
        self.assertFalse(hasattr(bot.grid, "explored"))
        w.step({1: bot(w.observe(1))})
        self.assertEqual(w.counts["rejected"], 1)


@unittest.skipUnless(os.getenv("AOE2_MAP_EDITOR") and os.getenv("AOE2_TEST_PROFILES"),
                     "needs the public Black Sea editor layout and live-v1")
class BlackSeaMarket(unittest.TestCase):
    def test_survey_before_committing_the_markets_hidden_corner(self):
        """Real map, DAT and builder position, isolated from other units."""
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from sim import converted, scenario
        from sim.maps.fog import _observe
        from sim.maps.library import Library
        from sim.progression import prepare
        from sim.settlement import Governor

        profile = converted.load("match", Path(os.environ["AOE2_TEST_PROFILES"]))
        library = Library(profile, Path(self.enterContext(TemporaryDirectory())))
        path = Path(os.environ["AOE2_MAP_EDITOR"])
        card = library.add(path.name, path.read_bytes(), base_terrain=True)
        self.assertEqual(card["source"]["sha256"],
                         "83f94bb1c76a300f7ea4bd74e8a29bfee2d5501d10cfddd240dd2756724c796b")
        base = library.get(card["id"])["scenario"]
        site, prey = (123., 39.), (121.5, 37.5)
        # One of the original 100-food nodes no longer occupied this
        # lot in either match by tick 3444. Apply that change to both arms.
        gone = (124.5, 40.5)
        self.assertEqual([(n["kind"], n["amount"]) for n in base["nodes"] if tuple(n["pos"]) == gone],
                         [("food", 100)])
        intents = []
        for present in (True, False):
            nodes = [n for n in base["nodes"] if tuple(n["pos"]) != gone
                     and (present or tuple(n["pos"]) != prey)]
            self.assertEqual(len(nodes), 6952-int(not present))
            cfg = dict(schema="sim.scenario.v1", map=base["map"], nodes=nodes, hz=2,
                       systems={"construction": {}, "harvest": {}},
                       units=[dict(label="builder", kind="villager", owner=1, pos=(126.5, 38.5))],
                       slots=[dict(id=1, civ="teutons", age=2, stock=(2492, 212, 530, 0)), dict(id=2)])
            w = scenario.reset(cfg, rules=profile.rules)
            grid = empty(w)
            book = prepare(w.rules, dict(profile.options, terrain_kind="open"), "teutons")
            bot = Governor(grid.rows, w.rules, book, "balanced", site, [(120, 120)], 200)
            bot.grid = grid
            # Reproduce the measured fifteen explored footprint cells
            # with one earlier observation and the current worker's sight.
            _observe(grid, w.grid, [(122.5, 41.5, 4)])
            refresh(w, {1: bot})
            d = Decisions(bot, w.observe(1))
            u, = d.workers
            item = d.types["market"]
            self.assertEqual((d.types[u.kind].sight, item.dimensions), (4, (4, 4)))
            self.assertFalse(bot.survey_building)
            point, occupied = d.site("market", site)
            self.assertEqual(point, site)
            self.assertEqual([(x, y) for x, y in grid.footprint(site, item.dimensions)
                              if grid.explored[y][x] == "0"], [(121, 37)])
            self.assertNotIn((121, 37), occupied)
            self.assertEqual(d.start(u, item, point, occupied), "move")
            order = d.sent[u.id]
            intents.append(order)
            self.assertLessEqual(dist(order.point, prey), d.types[u.kind].sight)
            w.advance({1: [order]}, until=3)
            self.assertEqual(w.observe(1).stock[1], 212)
            refresh(w, {1: bot})
            self.assertEqual(grid.explored[37][121], "1")
            self.assertEqual([n[3] for n in w.observe(1).resources if n[2] == prey], [340] if present else [])
            _, occupied = Decisions(bot, w.observe(1)).site("market", site)
            self.assertEqual((121, 37) in occupied, present)
            self.assertEqual(w.counts["rejected"], 0)
        self.assertEqual(*intents)
