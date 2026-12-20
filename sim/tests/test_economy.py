import unittest

from sim import World, Slot, Rules, Order
from sim.economy import audit
from sim.map import Grid


class EconomyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = Rules.load()

    def setUp(self):
        self.w = World(Grid.plain(32, 24, water_y=16), [
            Slot(1, stock=(4000, 2500, 1800, 2000), age=3), Slot(5)
        ], rules=self.rules, limit_s=500)
        self.p = self.w.players[1]
        self.hall = self.w.spawn(1, "town_center", (6, 8))
        self.worker = self.w.spawn(1, "villager", (11.5, 8.5))

    def tearDown(self):
        audit(self.w)

    def intent(self, *orders):
        replies = self.w.issue({1: orders})
        self.assertFalse(any(r[2] for r in replies), replies)

    def test_collection_is_not_income_and_interruption_preserves_cargo(self):
        node = self.w.resource("wood", (12.5, 8.5), 13)
        self.intent(Order(self.worker, "gather", node))
        self.w.advance(until=15)
        self.assertEqual(self.p.stock[1], 2500)
        self.assertGreater(self.w.units[self.worker].cargo, 0)
        self.intent(Order(self.worker, "idle"))
        self.w.advance(until=19)
        self.assertEqual(self.p.stock[1], 2500)
        self.intent(Order(self.worker, "gather", node))
        self.w.advance(until=80)
        self.assertEqual(self.p.stock[1], 2513)
        self.assertEqual(self.w.nodes[node].amount, 0)
        self.assertEqual(self.w.counts["delivery"], 2)
        self.assertEqual(self.w.units[self.worker].order.verb, "idle")

    def test_death_loses_undelivered_cargo_and_pending_order(self):
        node = self.w.resource("gold", (12.5, 8.5), 35)
        self.intent(Order(self.worker, "gather", node), Order(self.hall, "train", item="villager"))
        self.w.advance(until=15)
        self.w.kill(self.w.units[self.worker], 0)
        self.w.kill(self.w.units[self.hall], 0)
        self.w.advance(until=35)
        self.assertGreater(self.p.totals["lost"][2], 0)
        self.assertEqual(self.p.stock[2], 1800)
        self.assertEqual(self.p.stock[0], 3950)
        self.assertEqual(self.p.reserved, 0)
        self.assertEqual(self.w.counts["interrupted"], 1)

    def test_dock_fishing_carry_and_deposit(self):
        self.w.spawn(1, "dock", (10.5, 17.5))
        ship = self.w.spawn(1, "fishing_ship", (14, 19))
        fish = self.w.resource("food", (17, 19), 16, medium="water")
        self.intent(Order(ship, "gather", fish))
        self.w.advance(until=100)
        self.assertEqual(self.p.stock[0], 4016)

    def test_queue_timings_cancel_block_and_resume_under_cap(self):
        job = Order(self.hall, "train", item="villager")
        for _ in range(4):
            self.intent(job)
        self.assertEqual(self.w.issue({1: [job]})[0][2], "population")
        self.intent(Order(self.hall, "cancel"))
        self.assertEqual(self.p.stock[0], 3850)
        self.w.advance(until=24.75)
        self.assertEqual(self.p.pop, 1)
        self.w.advance(until=25)
        self.assertEqual(self.p.pop, 2)
        self.w.advance(until=75)
        self.assertEqual(self.p.pop, 4)
        self.assertEqual(self.p.reserved, 0)
        self.assertEqual(self.p.stock[0], 3850)

    def test_foundation_construction_and_interrupted_workers(self):
        self.intent(Order(self.worker, "build", point=(14, 9), item="house"))
        site = max(self.w.units)
        self.assertEqual(self.p.limit, 5)
        self.w.advance(until=8)
        self.intent(Order(self.worker, "idle"))
        remaining = self.w.units[site].builders_needed
        self.w.advance(until=38)
        self.assertEqual(self.w.units[site].builders_needed, remaining)
        self.intent(Order(self.worker, "finish", site))
        self.w.advance(until=65)
        self.assertEqual(self.p.limit, 10)
        self.assertEqual(self.p.stock[1], 2475)

    def test_research_line_existing_queued_future_and_opponent(self):
        a = self.w.spawn(1, "barracks", (12.5, 4.5))
        b = self.w.spawn(1, "barracks", (16.5, 4.5))
        own = self.w.spawn(1, "spearman", (6, 2))
        enemy = self.w.spawn(5, "spearman", (17, 8))
        self.intent(Order(a, "research", item="pikes"))
        self.assertTrue(self.w.issue({1: [Order(b, "research", item="pikes")]})[0][2])
        self.w.advance(until=20)
        self.intent(Order(b, "train", item="spearman"))
        self.w.advance(until=35)
        self.assertEqual(self.w.units[own].kind, "pikeman")
        self.assertEqual(self.w.units[enemy].kind, "spearman")
        self.w.advance(until=42)
        self.assertEqual(self.w.produced[1, "pikeman"], 1)
        self.assertEqual(self.p.stock, [3805, 2475, 1710, 2000])
        self.assertTrue(self.w.issue({1: [Order(a, "train", item="spearman")]})[0][2])

    def test_transport_and_landing(self):
        carrier = self.w.spawn(1, "transport", (12, 16.5))
        self.intent(Order(self.worker, "board", carrier))
        self.w.advance(until=12)
        self.assertEqual(self.w.units[self.worker].inside, carrier)
        self.assertTrue(self.w.issue({1: [Order(self.worker, "move", point=(15, 15))]})[0][2])
        self.intent(Order(carrier, "move", point=(25, 16.5)))
        self.w.advance(until=25)
        self.intent(Order(carrier, "unload", point=(25, 15.5)))
        self.assertGreater(self.w.units[self.worker].x, 23)
        self.assertEqual(self.w.units[self.worker].inside, 0)

    def test_ship_sinking_loses_passengers(self):
        carrier = self.w.spawn(1, "transport", (12, 16.5))
        self.intent(Order(self.worker, "board", carrier))
        self.w.advance(until=12)
        self.w.kill(self.w.units[carrier], 0)
        self.assertNotIn(self.worker, self.w.units)
        self.assertEqual(self.p.pop, 0)

    def test_coast_and_no_corner_cutting(self):
        maze = Grid([".#..", "#...", "...~"])
        self.assertFalse(maze.straight((.5, .5), (1.5, 1.5), "land"))
        self.assertEqual(maze.route((.5, .5), (1.5, 1.5), "land", 0), [])
        self.intent(Order(self.worker, "move", point=(12, 19)))
        self.w.advance(until=10)
        self.assertLess(self.w.units[self.worker].y, 16)
        self.assertTrue(self.w.counts["blocked"])

    def test_route_around_real_obstacles(self):
        self.w.spawn(5, "wall", (13.5, 8.5))
        self.intent(Order(self.worker, "move", point=(18.5, 8.5)))
        self.w.advance(until=20)
        self.assertEqual(self.w.units[self.worker].pos, (18.5, 8.5))
