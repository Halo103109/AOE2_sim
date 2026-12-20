"""Archipelago smoke tests using only the standalone simulation."""
from copy import deepcopy
from dataclasses import replace
from itertools import combinations
import unittest

from sim import Rules
from sim.islands import Crossing, Voyage, component
from sim.match import Match, openings, setup
from sim.model import Own, Order
from sim.run import run


class IslandsTests(unittest.TestCase):
    def test_land_components_and_multiplayer_spawns(self):
        for players in ((None, None), (3, 3, 2), (None,) * 4, (None,) * 9):
            config = Match(terrain="islands", teams=players, rotation=2, spacing=37, limit_s=6)
            w, controllers = setup(config, seed=100)
            reversed_world, other = setup(config, reverse=True, seed=100)
            islands = []
            for seat, bot in controllers.items():
                land = component(w.grid, bot.home)
                self.assertEqual(land, bot.islands[bot.home])
                self.assertEqual(len(land), 22 * 18)
                self.assertEqual(w.grid.width, bot.home[0] + other[seat].home[0])
                self.assertEqual(len(bot.opponents), len(players) - len(w.observe(seat).allies))
                self.assertFalse(hasattr(bot, "world"))
                islands.append(land)
                for own in w.observe(seat).own:
                    self.assertIn(tuple(map(int, own.pos)), land)
            self.assertTrue(all(a.isdisjoint(b) for a, b in combinations(islands, 2)))
            self.assertEqual(w.grid.rows, tuple(row[::-1] for row in reversed_world.grid.rows))
            self.assertEqual(run(w, controllers, interval=config.interval)["status"], "timeout")
            self.assertRaises(ValueError, component, w.grid, (0.5, 0.5))

    def test_dimensions_and_carrier_are_data(self):
        r = Rules.load()
        book = openings()
        book["islands"] = dict(half_width=15, north_water=4, depth=26, south_water=12, edge_water=3)
        book["crossing"] = dict(party=4, wait_s=15, min_age=2, escort=0)
        w, bots = setup(Match(terrain="islands", spacing=33), rules=r, book=book)
        self.assertEqual((w.grid.width, w.grid.height), (69, 42))
        self.assertEqual((bots[1].party, bots[1].escort, bots[1].shore), (4, 0, 30))
        self.assertRaises(ValueError, setup, Match(terrain="islands", spacing=30), book=book)
        for bad in (
            dict(enabled=0),
            dict(carrier="knight"),
            dict(carrier="galley"),
            dict(party=0),
            dict(party=r.types["transport"].transport + 1),
            dict(wait_s=0),
            dict(unknown=2),
        ):
            self.assertRaises(ValueError, setup, Match(terrain="islands"), book=dict(book, crossing=bad))
        self.assertRaises(
            ValueError, setup, Match(terrain="islands"), book=dict(book, islands={"height": 0})
        )

    def test_inland_start_anchors_fish_to_shore_and_workers_to_base(self):
        cfg = Match(terrain="islands", spacing=52)

        def opening(distance):
            geometry = dict(half_width=20, depth=40, shore_distance=distance)
            return setup(cfg, seed=14, book=dict(openings(), islands=geometry))

        coast, c = opening(5)
        inland, d = opening(20)
        self.assertEqual(coast.grid.rows, inland.grid.rows)
        for seat in c:
            self.assertEqual(d[seat].shore, c[seat].shore)
            self.assertEqual(c[seat].home[1] - d[seat].home[1], 15)
        for i, item in coast.nodes.items():
            alt = inland.nodes[i]
            self.assertEqual(
                (item.amount, item.kind, item.medium, item.pos[0]),
                (alt.amount, alt.kind, alt.medium, alt.pos[0]),
            )
            self.assertEqual(item.pos[1] - alt.pos[1], 0 if item.medium == "water" else 15)
        for invalid in (False, 2.9, 2, 33, 60):
            self.assertRaises(ValueError, opening, invalid)

    def test_knowledge_updates_retarget_a_blocked_beach(self):
        from sim.model import Contact

        w, c = setup(Match(terrain="islands"))
        bot = c[1]
        view = w.observe(1)
        landing = bot.opponents[0]
        boat = Own(100, "transport", (59.5, 20.5), 100, Order(100, "guard"), 0, 0, 3, True, (), 0, "")
        view = replace(view, own=(*view.own, boat))
        site = Crossing(bot, view, []).beach(landing, 0, True)
        boat = replace(boat, pos=(site[0], site[1] + 1))
        bot.voyage = Voyage(boat.id, 0, destination=landing, landing=site, last_load=3)
        plan = Crossing(bot, view, [])
        plan.deliver(boat)
        self.assertEqual(plan.orders_by_actor[boat.id].verb, "unload")
        for obstacle in (
            Contact(300, 2, "house", (int(site[0]) + 1, 19), 500, 0, True),
            Contact(300, 2, "pikeman", site, 55, 0, True),
        ):
            fresh = deepcopy(c[1])
            fresh.voyage = Voyage(boat.id, 0, destination=landing, landing=site, last_load=3)
            diverted = Crossing(fresh, replace(view, visible=(obstacle,)), [])
            diverted.deliver(boat)
            self.assertNotEqual(fresh.voyage.landing, site)
            self.assertEqual(diverted.orders_by_actor[boat.id].verb, "move")

    def test_hidden_change_does_not_steer_our_policy(self):
        config = Match(terrain="islands", limit_s=12)
        w, agents = setup(config, seed=159)
        rival, other = deepcopy((w, agents))
        rival.spawn(2, "knight", (54.5, 5.5))
        while not w.outcome:
            self.assertEqual(w.observe(1), rival.observe(1))
            ours = agents[1](w.observe(1))
            self.assertEqual(ours, other[1](rival.observe(1)))
            for world, bots in ((w, agents), (rival, other)):
                world.advance(
                    {1: ours, 2: bots[2](world.observe(2))}, until=world.time + config.interval
                )

    def test_carrier_must_be_paid_and_uses_the_rules_price(self):
        w, c = setup(
            Match(terrain="islands"), book=dict(openings(), crossing=dict(party=1, escort=0, min_age=1))
        )
        w.spawn(1, "dock", (15.5, 21.5))
        v = w.observe(1)
        spec = w.rules.types["transport"]
        for extra in (0, -1):
            food, wood, gold, stone = spec.cost
            plan = Crossing(
                c[1], replace(v, stock=(food, wood + extra, gold, stone), limit=100, age=4), []
            )
            plan.train(plan.land)
            self.assertEqual(
                [o.item for o in plan.orders_by_actor.values()], [] if extra else ["transport"]
            )
        c[1].enabled = False
        plan = Crossing(c[1], replace(v, stock=spec.cost, limit=100, age=4), [])
        self.assertFalse(any(o.item == "transport" for o in plan.orders()))

    def test_loaded_ferry_preserves_decisions_on_fork(self):
        w, c = setup(Match(terrain="islands", limit_s=80), seed=38)
        boat = w.spawn(1, "transport", (20.5, 20.5))
        for i in range(c[1].party):
            w.spawn(1, "spearman", (20.5 + i * 0.1, 19.5))
        run(w, c, interval=1, until=7)
        self.assertTrue(w.units[boat].capacity_used)
        snapshot, officers = deepcopy((w, c))
        self.assertIsNot(officers[1].voyage, c[1].voyage)
        self.assertEqual(run(w, c), run(snapshot, officers))
        self.assertEqual(snapshot.checksum(), w.checksum())
        self.assertGreaterEqual(w.counts["unloaded"], 3)
        self.assertGreater(c[1].trips, 0)
