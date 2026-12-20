"""Paired secret-state tests. The referee can see what an agent cannot."""
import unittest

from sim import Grid, Order, Rules, Slot, World, reset
from sim.combat import can_fire
from sim.economy import audit


class InformationTests(unittest.TestCase):
    def test_unseen_structure_cannot_change_motion_or_route(self):
        a = World(Grid.plain(48, 24), [Slot(1), Slot(2)])
        k = a.spawn(1, "knight", (5, 9))
        b = a.fork()
        b.spawn(2, "house", (36, 10))
        order = {1: [Order(k, "move", point=(36, 10))]}
        for state in (a, b):
            state.issue(order)
        for _ in range(48):
            self.assertEqual(a.observe(1), b.observe(1))
            a.step()
            b.step()
            self.assertEqual(a.units[k].pos, b.units[k].pos)
        self.assertGreater(a.units[k].x, 15)
        for state in (a, b):
            state.advance(until=31)
        self.assertEqual(a.units[k].pos, (36, 10))
        self.assertLess(b.units[k].x, 35)
        self.assertEqual(b.observe(1).visible[0].kind, "house")

    def test_enemy_production_and_own_orders_never_expose_global_ids(self):
        a = World(Grid.plain(48, 24), [Slot(1), Slot(2)])
        mine = a.spawn(1, "knight", (5, 9))
        b = a.fork()
        b.spawn(2, "archer", (36, 9))
        for state in (a, b):
            actual = state.spawn(2, "archer", (9, 9))
            handle = state.observe(1).visible[0].id
            self.assertNotEqual(actual, handle)
            self.assertEqual(state.contact_id(1, actual), handle)
            self.assertFalse(state.issue({1: [Order(mine, "attack", handle)]})[0][2])
            self.assertEqual(state.observe(1).own[0].order.target, handle)
            self.assertEqual(state.units[mine].order.target, actual)
        self.assertEqual(a.observe(1), b.observe(1))
        self.assertNotEqual(a.observe(2), b.observe(2))

    def test_memory_cannot_target_a_new_occupant(self):
        w = World(Grid.plain(32, 16), [Slot(1), Slot(2)])
        u = w.spawn(1, "scout", (8, 8))
        victim = w.spawn(2, "militia", (12, 8))
        first = w.observe(1).visible[0]
        w.kill(w.units[victim], 0)
        w.spawn(2, "militia", (12, 8))
        second = w.observe(1).visible[0]
        self.assertNotEqual(first.id, second.id)
        self.assertEqual(w.issue({1: [Order(u, "attack", first.id)]})[0][2], "no_visible_enemy")
        self.assertFalse(w.issue({1: [Order(u, "attack", second.id)]})[0][2])

    def test_destroying_last_seen_building_preserves_unknown_route(self):
        a = World(Grid.plain(40, 18), [Slot(1), Slot(2)])
        k = a.spawn(1, "scout", (21, 9))
        hut = a.spawn(2, "house", (26, 10))
        a.advance({1: [Order(k, "move", point=(2, 9))]}, until=20)
        self.assertTrue(a.observe(1).memory)
        b = a.fork()
        b.kill(b.units[hut], 0)
        for state in (a, b):
            state.advance({1: [Order(k, "move", point=(34, 10))]}, until=26)
        self.assertEqual(a.observe(1), b.observe(1))
        for state in (a, b):
            state.advance(until=40)
        self.assertFalse(b.observe(1).memory)
        self.assertFalse(b.routes[1].solid)

    def test_foreign_field_does_not_reveal_raw_building_id(self):
        w = World(Grid.plain(32, 20), [Slot(1), Slot(2)])
        u = w.spawn(1, "villager", (8, 8))
        field = w.spawn(2, "farm", (11, 8))
        node = w.resource("food", (11, 8), 175, farm=field)
        self.assertTrue(w.observe(1).visible)
        self.assertFalse(w.observe(1).resources)
        self.assertEqual(w.issue({1: [Order(u, "gather", node)]})[0][2], "unknown_resource")

    def test_depletion_outside_sight_cannot_change_first_step(self):
        a = World(Grid.plain(48, 24), [Slot(1), Slot(2)])
        a.spawn(1, "town_center", (4, 12))
        u = a.spawn(1, "villager", (24, 12))
        node = a.resource("wood", (24, 12), 65)
        a.advance({1: [Order(u, "gather", node)]}, until=8)
        a.advance({1: [Order(u, "move", point=(10, 12))]}, until=28)
        self.assertGreater(a.units[u].cargo, 0)
        b = a.fork()
        b.nodes[node].amount = 0
        for state in (a, b):
            state.advance({1: [Order(u, "gather", node)]}, until=33)
            audit(state)
        self.assertEqual(a.observe(1), b.observe(1))

    def test_sealed_coast_and_explicit_melee(self):
        w = World(Grid.plain(48, 24, water_y=12), [Slot(1), Slot(2)])
        k = w.spawn(1, "knight", (10.5, 11.5))
        ship = w.spawn(1, "transport", (10.5, 12.5))
        opp = w.spawn(2, "galley", (11, 12.5))
        self.assertFalse(can_fire(w.units[k], w.units[opp], w.spec(w.units[k]), w.spec(w.units[opp])))
        self.assertEqual(w.issue({1: [Order(k, "attack", opp)]})[0][2], "incompatible_target")
        w.advance({1: [Order(k, "board", ship)]}, until=1)
        self.assertEqual(w.units[k].inside, ship)
        walls = [w.spawn(2, "wall", (x + 0.5, 11.5)) for x in range(48)]
        land = {1: [Order(ship, "unload", point=(10.5, 10.5))]}
        self.assertEqual(w.issue(land)[0][2], "no_landing")
        self.assertEqual(w.units[k].inside, ship)
        w.kill(w.units[walls[10]], 0)
        self.assertFalse(w.issue(land)[0][2])
        self.assertFalse(w.units[k].inside)
        audit(w)

    def test_reject_structure_overlap_and_bad_input_at_source(self):
        w = World(Grid.plain(22, 20), [Slot(2)])
        w.spawn(2, "villager", (9.5, 9.5))
        with self.assertRaises(ValueError):
            w.spawn(2, "house", (10, 10))
        self.assertFalse(w.grid.solid)
        with self.assertRaises(ValueError):
            reset([])
        with self.assertRaises(ValueError):
            Rules.from_dict(dict(schema="sim.rules.v1", label="x", types=[]))
        for key in (4.9, False, "4.5"):
            obj = Rules.load().export()
            obj["types"]["galley"]["attacks"] = [(key, 7)]
            with self.assertRaises(ValueError):
                Rules.from_dict(obj)
