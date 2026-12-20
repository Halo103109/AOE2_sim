"""Resource references are negative, local to one seat and stable across fog."""
import unittest
from sim import World, Slot, Grid, Order, reset
from sim.economy import audit


def layout(hidden):
    w = World(Grid.plain(48, 20), [Slot(1), Slot(7)])
    w.spawn(1, "town_center", (4, 10))
    worker = w.spawn(1, "villager", (9, 10))
    w.spawn(7, "villager", (40, 10))
    if hidden:
        w.resource("gold", (40, 9), 200)
    node = w.resource("wood", (9, 9), 300)
    field = w.spawn(1, "farm", (13, 10))
    return w, worker, node, field


class ObserverSites(unittest.TestCase):
    def test_hidden_prefix_does_not_change_wood_farm_or_order(self):
        a, u, wood, farm = layout(False)
        b, _, other, _ = layout(True)
        self.assertNotEqual(wood, other)
        self.assertEqual(a.observe(1), b.observe(1))
        self.assertNotEqual(a.observe(7), b.observe(7))
        for w, node in ((a, wood), (b, other)):
            self.assertEqual(w.resource_handle(1, node), -1)
            self.assertIsNone(w.resource_handle(7, node))
            field = next(o for o in w.observe(1).own if o.id == farm)
            self.assertEqual(field.resource_id, -2)
            self.assertEqual(w.observe(1).resources[1][0], -2)
            self.assertFalse(w.issue({1: [Order(u, "gather", -1)]})[0][2])
            self.assertEqual(w.units[u].order.target, node)
        for i in range(150):
            self.assertEqual(a.observe(1), b.observe(1))
            a.step()
            b.step()
        self.assertLess(a.nodes[wood].amount, 300)
        self.assertEqual(a.nodes[wood].amount, b.nodes[other].amount)
        self.assertEqual(next(o.order.target for o in a.observe(1).own if o.id == u), -1)
        audit(a)
        audit(b)

    def test_two_seats_resolve_the_same_handle_to_different_nodes(self):
        w, u, wood, _ = layout(True)
        other = w.observe(7).own[0].id
        self.assertEqual(w.observe(7).resources[0][0:2], (-1, "gold"))
        w.advance({1: [Order(u, "gather", -1)], 7: [Order(other, "gather", -1)]}, until=5)
        self.assertEqual(w.units[u].cargo_kind, "wood")
        self.assertEqual(w.units[other].cargo_kind, "gold")
        self.assertEqual(w.observe(7).own[0].order.target, -1)
        self.assertEqual(w.resource_handle(1, wood), -1)
        for key in (1, 0, -1.0, True, -3, -(2**64)):
            self.assertEqual(w.issue({7: [Order(other, "gather", key)]})[0][2], "unknown_resource")

    def test_first_contact_and_fork_keep_order_when_earlier_map_entry_appears(self):
        w, u, wood, _ = layout(True)
        self.assertIsNone(w.resource_handle(1, -1))
        copied = w.fork()
        copied.advance({1: [Order(u, "move", point=(40, 9))]}, until=44)
        self.assertEqual(copied.resource_handle(1, -1), -3)
        self.assertEqual(copied.resource_handle(1, wood), -1)
        self.assertIsNone(w.resource_handle(1, -1))
        copied.advance({1: [Order(u, "move", point=(8, 10))]}, until=90)
        self.assertEqual(copied.resource_handle(1, -1), -3)
        self.assertLess(copied.observe(1).resources[-1][-1], copied.tick)

    def test_scenario_labels_resolve_from_referee_to_observer(self):
        scenario = dict(schema="sim.scenario.v1", map=dict(width=48, height=20),
                        slots=[dict(id=4)], units=[dict(owner=4, kind="villager", label="a", pos=[4, 6])],
                        nodes=[dict(label="hidden", kind="gold", pos=[41, 7], amount=100),
                               dict(label="near", kind="wood", pos=[5, 6], amount=100)],
                        orders=[dict(owner=4, actor="a", verb="gather", target="near")])
        w = reset(scenario)
        w.advance(until=6)
        self.assertEqual(w.observe(4).own[0].order.target, -1)
        self.assertEqual(w.observe(4).own[0].cargo_kind, "wood")
        scenario["orders"][0]["target"] = "hidden"
        self.assertRaises(ValueError, reset, scenario)
