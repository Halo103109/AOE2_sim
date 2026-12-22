"""Rectangular structures occupy the same cells for work, vision and passage."""
from copy import deepcopy
from unittest import TestCase

from sim import Grid, Order, Slot, World
from sim.combat import separation
from sim.economy import audit
from sim.rules import Rules


def rules(width=4, height=1):
    gate = dict(footprint=width, footprint_height=height, hp=250, sight=5, cost=[0, 25, 0, 0], seconds=6)
    return Rules.from_dict({"schema": "sim.rules.v1", "label": "gate-practice",
                            "extends": "reference", "types": {"gate": gate}})


def scene(width=4, height=1):
    w = World(Grid.plain(40, 36), [Slot(1, age=2, stock=(700, 600, 500, 400)), Slot(2)],
              rules=rules(width, height), hz=2, limit_s=150,
              systems={"relations": {}, "construction": {}, "arrival": {"building_edge": True}})
    w.spawn(1, "town_center", (7, 9))
    w.spawn(2, "town_center", (31, 29))
    return w


class StructureTests(TestCase):
    def test_definition_and_square_compatibility(self):
        old = Rules.load()
        self.assertTrue(all("footprint_height" not in row for row in old.export()["types"].values()))
        r = rules()
        self.assertNotEqual(old.fingerprint, r.fingerprint)
        self.assertEqual(r.fingerprint, Rules.from_dict(r.export()).fingerprint)
        self.assertEqual(r.types["gate"].dimensions, (4, 1))
        self.assertEqual(r.types["town_center"].dimensions, (4, 4))
        for x, y in ((0, 2), (2, -1), (1, True)):
            with self.assertRaises(ValueError):
                rules(x, y)
        with self.assertRaises(ValueError):
            Grid.footprint((10, 10), (4, 1))

    def test_each_orientation_payment_build_permissions_lock_and_removal(self):
        for width, height, pos, start, watch in (
                (4, 1, (15, 15.5), (15.5, 11.5), (15.5, 19.5)),
                (1, 4, (15.5, 15), (11.5, 15.5), (19.5, 15.5))):
            w = scene(width, height)
            v = w.spawn(1, "villager", start)
            scout = w.spawn(2, "villager", watch)
            cells = set(w.grid.footprint(pos, (width, height)))
            self.assertEqual(len(cells), 4)
            w.step({1: [Order(v, "build", point=pos, item="gate")]})
            gate, = [x for x in w.units.values() if x.kind == "gate"]
            self.assertGreater(gate.builders_needed, 0)
            w.observe(2)
            self.assertNotIn(gate.id, w.routes[1].walkable)
            for grid in (w.grid, w.routes[1], w.routes[2]):
                self.assertEqual({cell for cell, uid in grid.solid.items() if uid == gate.id}, cells)
            w.advance(until=70)
            self.assertEqual((w.players[1].stock[1], gate.builders_needed), (575, 0))
            self.assertIn(gate.id, w.routes[1].walkable)
            self.assertNotIn(gate.id, w.routes[2].walkable)
            enemy = w.units[scout]
            self.assertAlmostEqual(separation(enemy, gate, w.spec(enemy), w.spec(gate)), 3.5-w.spec(enemy).radius)
            branch = deepcopy(w)
            branch.step({1: [Order(gate.id, "gate_lock")]})
            branch.observe(1)
            self.assertNotIn(gate.id, branch.routes[1].walkable)
            self.assertIn(gate.id, w.routes[1].walkable)
            w.kill(gate, 0)
            w.step()
            w.observe(2)
            for grid in (w.grid, w.routes[1], w.routes[2]):
                self.assertTrue(cells.isdisjoint(grid.solid))
                self.assertNotIn(gate.id, grid.walkable)
            audit(w)
            audit(branch)

    def test_collision_checks_the_ends_and_leaves_adjacent_tiles_free(self):
        w = scene()
        w.spawn(1, "villager", (13.5, 15.5))
        with self.assertRaisesRegex(ValueError, "occupied"):
            w.spawn(1, "gate", (15, 15.5))
        w.spawn(1, "gate", (15, 14.5))
        w.spawn(1, "wall", (12.5, 14.5))
        w.spawn(1, "wall", (17.5, 14.5))
        self.assertTrue(w.grid.open(13, 15, "land"))
        audit(w)

    def test_public_footprint_disappears_only_when_sighted_again(self):
        w = scene()
        gate = w.spawn(1, "gate", (15, 15.5))
        observer = w.spawn(2, "villager", (15.5, 19.5))
        w.step()
        self.assertIn(gate, w.routes[2].solid.values())
        w.kill(w.units[observer], 0)
        w.step()
        w.kill(w.units[gate], 0)
        w.step()
        self.assertNotIn(gate, w.grid.solid.values())
        self.assertNotIn(gate, w.routes[1].solid.values())
        self.assertIn(gate, w.routes[2].solid.values())
        w.spawn(2, "villager", (15.5, 19.5))
        w.step()
        self.assertNotIn(gate, w.routes[2].solid.values())
        audit(w)
