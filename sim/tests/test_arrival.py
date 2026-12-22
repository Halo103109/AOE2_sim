"""Traffic relief is optional, owner-local, and never changes combat range."""
from copy import deepcopy
from unittest import TestCase

from sim import Grid, Order, Slot, World
from sim.economy import audit


class ArrivalTests(TestCase):
    def scene(self, config=None, *, owner=1, other_pos=(11.5, 12.5)):
        g = Grid.plain(40, 27)
        w = World(g, [Slot(1), Slot(2)], hz=2,
                  systems=None if config is None else {"arrival": config})
        w.spawn(1, "town_center", (6, 12))
        w.spawn(2, "town_center", (33, 20))
        actor = w.spawn(1, "villager", (12.0, 12.5))
        peer = w.spawn(owner, "villager", other_pos)
        self.addCleanup(audit, w)
        return w, actor, peer

    def test_stop_short_only_at_allied_crowding(self):
        for cfg, owner, pos, done in (
            (None, 1, (11.5, 12.5), False), ({}, 1, (11.5, 12.5), False),
            ({"crowding_radii": 3}, 1, (11.5, 12.5), True),
            ({"crowding_radii": 3}, 2, (11.5, 12.5), False),
            ({"crowding_radii": 3}, 1, (10.5, 12.5), False),
        ):
            with self.subTest(cfg=cfg, owner=owner, pos=pos):
                w, actor, _ = self.scene(cfg, owner=owner, other_pos=pos)
                w.step({1: [Order(actor, "move", point=(11.5, 12.5))]})
                self.assertEqual(w.units[actor].order.verb, "idle" if done else "move")
                if cfg is not None:
                    self.assertEqual(w.systems.arrival.crowded, int(done))
                    if done:
                        self.assertEqual(w.units[actor].pos, (12., 12.5))

    def test_only_own_building_has_reachable_perimeter_and_restart_stable(self):
        for cfg in (None, {"building_edge": True}):
            w, actor, _ = self.scene(cfg, other_pos=(16.5, 14.5))
            w.step({1: [Order(actor, "move", point=(6.5, 12.5))]})
            twin = deepcopy(w)
            for copy in (w, twin):
                copy.advance(until=30)
            self.assertEqual(w.checksum(), twin.checksum())
            u = w.units[actor]
            if cfg:
                self.assertEqual(u.order.verb, "idle")
                self.assertTrue(w.grid.allows(u.pos, "land"))
                self.assertEqual(max(abs(u.x-6), abs(u.y-12)), 2.5)
                self.assertEqual(w.systems.arrival.state(), {"crowded": 0, "perimeter": 1})
            else:
                self.assertEqual(u.order.verb, "move")

    def test_impenetrable_enemy_structure_is_not_home(self):
        w, actor, _ = self.scene({"building_edge": True})
        w.spawn(2, "house", (15, 13))
        self.assertTrue(w.observe(1).visible)
        w.step({1: [Order(actor, "move", point=(15.5, 13.5))]})
        w.advance(until=20)
        self.assertEqual(w.systems.arrival.perimeter, 0)
        self.assertEqual(w.units[actor].order.verb, "move")

    def test_bad_settings(self):
        for cfg in ({"crowding_radii": True}, {"crowding_radii": 5}, {"building_edge": 1},
                    {"crowding_radii": -1}, {"anything": True}):
            with self.assertRaises(ValueError):
                self.scene(cfg)
