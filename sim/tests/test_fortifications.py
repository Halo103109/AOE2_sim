"""Building a gate over walls is a single validated upgrade transaction."""
from copy import deepcopy
from unittest import TestCase

from sim import Grid, Order, Slot, World
from sim.economy import audit
from sim.tests.test_structure_extent import rules


def fenced(*, wood=300, stone=300):
    cfg = {"fortifications": {"segments": ["wall"]}, "relations": {}, "construction": {}}
    w = World(Grid.plain(50, 36), [Slot(1, stock=(0, wood, 0, stone), age=2),
                                    Slot(2, stock=(0, 300, 0, 300), age=2)],
              hz=1, systems=cfg, rules=rules(), limit_s=200)
    w.spawn(1, "town_center", (8, 8))
    w.spawn(2, "town_center", (43, 29))
    return w


def line(w, *, foreign=False, initial=False):
    people = []
    orders = {1: [], 2: []}
    for x in range(13, 17):
        owner = 2 if foreign and x == 16 else 1
        uid = w.spawn(owner, "villager", (x+.5, 14.5))
        people.append(uid)
        if initial:
            w.spawn(owner, "wall", (x+.5, 15.5))
        else:
            orders[owner].append(Order(uid, "build", point=(x+.5, 15.5), item="wall"))
    w.step(orders)
    return people


def door(uid):
    return Order(uid, "build", point=(15, 15.5), item="gate")


class GateTests(TestCase):
    def test_paid_segments_converted_once_without_refund_or_casualties(self):
        w = fenced()
        a, b, *_ = line(w)
        old = set(w.systems.fortifications.paid)
        self.assertEqual(len(old), 4)
        self.assertEqual(w.issue({1: [door(a)]})[0][-1], "occupied")
        w.advance(until=20)
        statuses = [r for _, _, r in w.issue({1: [door(a), door(b)]})]
        self.assertEqual(statuses, ["", "occupied"])
        self.assertTrue(old.isdisjoint(w.units))
        self.assertFalse(w.systems.fortifications.paid)
        self.assertEqual(tuple(w.players[1].stock), (0, 275, 0, 280))
        self.assertEqual(w.counts["replaced_wall"], 4)
        self.assertFalse(w.counts["death"] or w.counts["build_cancelled"])
        gate, = [u for u in w.units.values() if u.kind == "gate"]
        self.assertTrue(gate.builders_needed)
        w.advance(until=40)
        w.observe(1)
        self.assertIn(gate.id, w.routes[1].walkable)
        self.assertEqual(w.counts["constructed"], 5)
        audit(w)

    def test_cannot_remove_starting_foreign_missing_or_unpaid_segments(self):
        for args in (dict(initial=True), dict(foreign=True), dict(wood=0), dict(gap=True)):
            w = fenced(wood=args.get("wood", 300))
            a, *_ = line(w, foreign=args.get("foreign", False), initial=args.get("initial", False))
            w.advance(until=20)
            if args.get("gap"):
                w.kill(w.units[max(w.systems.fortifications.paid)], 0)
                self.assertEqual(len(w.systems.fortifications.paid), 3)
            old = deepcopy(w)
            reason = w.issue({1: [door(a)]})[0][-1]
            self.assertEqual(reason, "resources" if "wood" in args else "occupied")
            self.assertEqual((w.units, w.grid.solid, w.players[1].stock),
                             (old.units, old.grid.solid, old.players[1].stock))
            self.assertEqual(w.systems.fortifications.paid, old.systems.fortifications.paid)
            audit(w)
