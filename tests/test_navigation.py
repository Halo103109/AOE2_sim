"""Regression cases found by running entire settlements rather than isolated fights."""
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.economy import audit
from sim.run import report


class NavigationTests(unittest.TestCase):
    def test_build_diagonal_past_town_center(self):
        # Normalizing a 45° displacement used to let a proposed path clip a corner
        # while its fractional first step was rejected, indefinitely.
        w = World(Grid.plain(64, 36), [Slot(2, stock=(0, 25, 0, 0))], hz=2)
        w.spawn(2, "town_center", (52, 15))
        builder = w.spawn(2, "villager", (50.5, 17.5))
        self.assertFalse(w.grid.straight((50.5, 17.5), (49.41421356237309, 16.414213562373096), "land"))
        self.assertFalse(w.issue({2: [Order(builder, "build", point=(48,15), item="house")]})[0][2])
        w.advance(until=40)
        self.assertEqual(w.constructed[2,"house"], 1)
        self.assertEqual(w.players[2].limit, 10)
        w.kill(next(u for u in w.units.values() if u.kind == "house"), 0)
        row = report(w)["players"]["2"]
        self.assertEqual((row["built"]["house"], row["lost"]["house"], row["housing"]), (1,1,5))
        audit(w)

    def test_assault_rally_later_occupied_still_makes_contact(self):
        w = World(Grid.plain(36, 20), [Slot(1), Slot(2)])
        a = w.spawn(1, "knight", (4, 10))
        b = w.spawn(2, "house", (25, 10))
        w.advance({1: [Order(a, "assault", point=(25, 10))]}, until=35)
        self.assertLess(w.units[b].hp, w.rules.types["house"].hp)
        self.assertFalse(w.counts["blocked"])

    def test_block_retried_on_static_change(self):
        w = World(Grid.plain(16, 3), [Slot(1)])
        a = w.spawn(1, "villager", (1, 1))
        wall = [w.spawn(1, "wall", (7.5, y+.5)) for y in range(3)]
        w.advance({1: [Order(a,"move",point=(13,1))]}, until=10)
        self.assertEqual(w.counts["blocked"],1)
        w.kill(w.units[wall[1]], 0)
        w.advance(until=32)
        self.assertEqual(w.units[a].pos, (13,1))
        audit(w)

    def test_custom_yield_and_private_resource_ids(self):
        data = Rules.load().export()
        data["types"]["orchard"] = dict(data["types"]["farm"], requires=[], seconds=2)
        data["supplies"] = {"orchard":["wood",3]}
        w = World(Grid.plain(80,30), [Slot(k, stock=(0,120,0,0)) for k in (1,5)],
                  rules=Rules.from_dict(data))
        for k,x in ((1,10),(5,68)):
            w.spawn(k, "town_center", (x,10))
            w.spawn(k, "villager", (x+2.5,10.5))
        alternate = w.fork()
        alternate.advance({5:[Order((5<<32)+2,"build",point=(73,10),item="orchard")]},until=12)
        w.advance(until=12)
        for state in (alternate, w):
            state.advance({1:[Order((1<<32)+2,"build",point=(15,10),item="orchard")]},until=55)
            self.assertEqual(state.players[1].stock[1],63)
            self.assertEqual(state.players[1].totals["collected"][1],3)
            audit(state)
        self.assertEqual(w.observe(1),alternate.observe(1))

    def test_rules_reject_unsupported_inputs(self):
        raw = Rules.load().export()
        with self.assertRaises(ValueError):
            Rules.from_dict(dict(raw, supplies={"villager":["food",1]}))
        with self.assertRaises(ValueError):
            Rules.from_dict(dict(raw, turn_speed=5))
        with self.assertRaises(ValueError):
            Rules.from_dict(dict(raw, rates={"gold":0}))
        raw["types"]["scout"]["attacks"] = [(3,1),(3,9)]
        with self.assertRaises(ValueError):
            Rules.from_dict(raw)
