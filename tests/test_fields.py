from collections import Counter
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.economy import audit
from sim.run import report


class FieldTests(unittest.TestCase):
    def new(self, *, wood=60, amount=4):
        data = Rules.load().export()
        data["supplies"]["farm"] = ["food", amount]
        w = World(
            Grid.plain(36, 18),
            [Slot(1, stock=(0, wood, 0, 0)), Slot(2)],
            rules=Rules.from_dict(data),
            hz=4,
            limit_s=500,
        )
        w.spawn(1, "town_center", (4, 8))
        w.spawn(1, "mill", (10, 9))
        field = w.spawn(1, "farm", (13, 9), hp=111)
        a = w.spawn(1, "villager", (13, 9))
        b = w.spawn(1, "villager", (14, 10))
        res = next(u.resource_id for u in w.observe(1).own if u.id == field)
        return w, field, res, a, b

    def test_only_one_worker_and_delivered_before_renewal(self):
        w, field, res, a, b = self.new()
        self.assertTrue(res)
        orders = [Order(k, "gather", res) for k in (a, b)]
        self.assertEqual([why for k, t, why in w.issue({1: orders})], ["", "field_busy"])
        self.assertEqual(w.issue({1: [Order(b, "renew", field)]})[0][2], "not_spent_site")
        w.advance(until=12.5)
        self.assertEqual(w.nodes[w.units[field].resource_id].amount, 0)
        self.assertEqual(w.units[a].cargo, 4)
        self.assertEqual(w.issue({1: [Order(b, "renew", field)]})[0][2], "field_busy")
        w.advance(until=23)
        self.assertEqual(w.units[a].cargo, 0)
        self.assertEqual(w.units[a].order.verb, "idle")
        self.assertEqual(w.issue({1: [Order(b, "gather", res)]})[0][2], "spent_site")
        self.assertFalse(w.issue({1: [Order(b, "renew", field)]})[0][2])
        self.assertEqual(w.units[b].order.verb, "finish")
        self.assertEqual(w.players[1].stock, [4, 0, 0, 0])
        self.assertTrue(w.issue({1: [Order(a, "renew", field)]})[0][2])
        w.advance(until=37.75)
        self.assertEqual(w.nodes[w.units[field].resource_id].amount, 0)
        self.assertEqual(w.units[field].hp, 111)
        w.advance(until=38)
        self.assertEqual(w.nodes[w.units[field].resource_id].amount, 4)
        self.assertEqual(w.units[field].hp, 111)
        self.assertEqual(w.units[b].order, Order(b, "gather", w.units[field].resource_id))
        w.advance(until=60)
        self.assertEqual(w.players[1].stock, [8, 0, 0, 0])
        self.assertEqual(report(w)["players"]["1"]["renewed"], {"farm": 1})
        self.assertEqual(w.counts["constructed"], 0)
        audit(w)

    def test_passable_but_not_a_free_building_site(self):
        w, field, res, a, b = self.new()
        self.assertTrue(w.grid.straight((11.5, 9), (16, 9), "land"))
        self.assertRaises(ValueError, w.spawn, 1, "house", (13, 9))
        self.assertEqual(w.issue({1: [Order(a, "build", point=(13, 9), item="house")]})[0][2], "occupied")
        audit(w)

    def test_interrupted_renewal_and_enemy_denial(self):
        w, field, res, a, b = self.new()
        w.advance({1: [Order(a, "gather", res)]}, until=24)
        enemy = w.spawn(2, "villager", (15, 9))
        self.assertTrue(w.issue({2: [Order(enemy, "renew", field)]})[0][2])
        w.advance({1: [Order(a, "renew", field)]}, until=29)
        clone = w.fork()
        w.advance({1: [Order(a, "idle")]}, until=49)
        self.assertFalse(w.nodes[w.units[field].resource_id].amount)
        self.assertTrue(w.units[field].renewing)
        w.advance({1: [Order(b, "finish", field)]}, until=59)
        self.assertEqual(w.nodes[w.units[field].resource_id].amount, 4)
        clone.kill(clone.units[field], enemy)
        clone.advance(until=59)
        self.assertEqual(clone.nodes[w.units[field].resource_id].amount, 0)
        self.assertEqual(clone.players[1].stock[1], 0)
        self.assertNotIn(field, clone.grid.walkable)
        audit(w)
        audit(clone)

    def test_lost_isolated_field_cannot_attract_fresh_workers(self):
        w = World(Grid.plain(40, 20), [Slot(1), Slot(2)])
        field = w.spawn(1, "farm", (30, 10))
        worker = w.spawn(1, "villager", (5, 5))
        enemy = w.spawn(2, "knight", (31, 9))
        res = w.resource_handle(1, w.units[field].resource_id)
        self.assertGreater(w.observe(1).resources[0][3], 0)
        self.assertFalse(w.observe(2).resources)
        w.issue({1: [Order(worker, "gather", res)]})
        w.kill(w.units[field], enemy)
        w.step()
        self.assertEqual(w.observe(1).resources[0][3], 0)
        self.assertEqual(w.units[worker].order.verb, "idle")
        self.assertEqual(w.units[worker].pos, (5, 5))
        self.assertEqual(w.issue({1: [Order(worker, "gather", res)]})[0][2], "spent_site")
        self.assertFalse(w.observe(2).resources)
        audit(w)

    def test_cannot_renew_without_wood(self):
        w, field, res, a, b = self.new(wood=59)
        w.advance({1: [Order(a, "gather", res)]}, until=24)
        self.assertEqual(w.issue({1: [Order(a, "renew", field)]})[0][2], "resources")
        self.assertEqual(w.players[1].stock[1], 59)
        self.assertFalse(w.units[field].renewing)

    def test_last_carriers_do_not_go_idle_with_partial_loads(self):
        w = World(Grid.plain(24, 20), [Slot(1)], hz=4)
        w.spawn(1, "town_center", (5, 10))
        n = w.resource("wood", (9, 10), 70)
        workers = [w.spawn(1, "villager", (9, 10)) for _ in range(6)]
        w.advance({1: [Order(k, "gather", n) for k in workers]}, until=125)
        self.assertEqual(w.nodes[n].amount, 0)
        self.assertEqual(w.players[1].stock, [0, 70, 0, 0])
        self.assertEqual(Counter(w.units[k].cargo for k in workers), {0: 6})
        audit(w)
