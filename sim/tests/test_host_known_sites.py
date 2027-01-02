"""Known site occupancy for PER. Only fixture setup has access to the referee."""
from dataclasses import replace
from unittest import TestCase

from sim import Grid, Order, Slot, World
from sim.economy import audit
from sim.match import openings
from sim.model import Contact
from sim.per import Seat
from sim.per.host_controller import HostController
from sim.per.host_snapshot import named_content
from sim.tests.test_host_vm import script


LINE = """
(defrule (true) => (set-goal 42 13) (set-goal 43 13))
(defrule (up-can-build-line 0 42 c: house) => (set-goal 71 1))
(defrule (true) => (up-build-line 42 42 c: house))
"""
ZONE = """
(defrule (true) =>
  (set-strategic-number sn-placement-zone-size 0)
  (set-goal 42 13) (set-goal 43 13) (up-set-target-point 42)
  (up-build place-point 0 c: house))
"""


class KnownSites(TestCase):
    def scene(self, house=False):
        grid = Grid.plain(48, 32)
        w = World(grid, [Slot(1, stock=(200, 100, 0, 0)), Slot(2)], hz=2,
                  systems={"construction": {}}, limit_s=100)
        w.spawn(1, "town_center", (4, 5))
        w.spawn(2, "town_center", (39, 23))
        # The requested center is in range, the remembered center just beyond it.
        sight = w.players[1].types["villager"].sight
        uid = w.spawn(1, "villager", (13.25 - sight, 13.0))
        enemy = w.spawn(2, "house", (14, 14)) if house else None
        self.addCleanup(audit, w)
        return w, uid, enemy

    def agent(self, w, body=LINE, *, buildings=True, seconds=0):
        seat = Seat(1, w.grid.rows, {1: (4, 5), 2: (39, 23)})
        book = dict(openings(), siting={"remember_structures": buildings, "mobile_memory_s": seconds})
        return HostController(script(body), seat, rules=w.rules, book=book, allow_approximate=body == ZONE)

    def test_unknown_house_does_not_change_orders_or_availability(self):
        clear, worker, _ = self.scene()
        blocked, other, _ = self.scene(True)
        self.assertEqual(worker, other)
        self.assertEqual(clear.observe(1), blocked.observe(1))
        for w, reason in ((clear, ""), (blocked, "occupied")):
            ai = self.agent(w)
            orders = ai(w.observe(1))
            self.assertEqual(ai.goals[71], 1)
            self.assertEqual(orders, (Order(worker, "build", point=(13, 13), item="house"),))
            self.assertEqual(w.issue({1: orders})[0][2], reason)

    def test_one_overlapping_tile_remains_blocked_until_scouted_clear(self):
        w, _, enemy = self.scene(True)
        scout = w.spawn(1, "villager", (15.5, 12.5))
        self.assertEqual([c.kind for c in w.observe(1).visible], ["house"])
        w.units[scout].x = 4.5
        w.step()
        fog = w.observe(1)
        self.assertFalse(fog.visible)
        self.assertEqual([(c.kind, c.pos) for c in fog.memory], [("house", (14, 14))])
        self.assertEqual(set(w.grid.footprint((13, 13), 2)) & set(w.grid.footprint((14, 14), 2)),
                         {(13, 13)})
        ai = self.agent(w)
        self.assertFalse(ai(fog))
        self.assertEqual(ai.goals.get(71, 0), 0)
        self.assertEqual(ai.blocked, (("build", "house", "specified_site_unavailable"),))
        self.assertEqual(ai.state.memory["remaining"][1], 100)
        self.assertEqual(w.players[1].stock[1], 100)
        self.assertTrue(self.agent(w, buildings=False)(fog))
        self.assertFalse(self.agent(w, ZONE)(fog))

        # Even destruction cannot free a hidden site before this seat sees it again.
        w.kill(w.units[enemy], 0)
        w.step()
        self.assertEqual(w.observe(1).memory, fog.memory)
        self.assertFalse(self.agent(w)(w.observe(1)))
        w.units[scout].x = 15.5
        w.step()
        view = w.observe(1)
        self.assertFalse(view.memory)
        fresh = self.agent(w)
        orders = fresh(view)
        self.assertEqual(fresh.goals[71], 1)
        self.assertEqual(len(orders), 1)
        self.assertEqual(orders[0].point, (13, 13))
        self.assertEqual(w.issue({1: orders})[0][2], "")
        self.assertEqual(w.players[1].stock[1], 75)

    def test_structure_memory_never_blocks_merely_adjacent_or_mobile_contacts(self):
        w, worker, _ = self.scene()
        v = replace(w.observe(1), tick=100)
        order = (Order(worker, "build", point=(13, 13), item="house"),)
        for kind, pos in (("house", (15, 14)), ("villager", (13.5, 13.5))):
            with self.subTest(kind=kind):
                view = replace(v, memory=(Contact(1, 2, kind, pos, 20, 99, True),))
                self.assertEqual(self.agent(w)(view), order)
        foundation = Contact(1, 2, "house", (14, 14), 1, 96, False)
        self.assertFalse(self.agent(w)(replace(v, memory=(foundation,))))
        self.assertFalse(self.agent(w, buildings=False)(replace(v, visible=(foundation,))))

    def test_mobile_contact_expires_at_the_configured_cutoff(self):
        w, _, _ = self.scene()
        v = replace(w.observe(1), tick=100)
        moving = Contact(1, 2, "villager", (13.5, 13.5), 20, 90, True)
        self.assertFalse(self.agent(w, seconds=5)(replace(v, memory=(moving,))))
        self.assertTrue(self.agent(w, seconds=5)(replace(v, memory=(replace(moving, tick=89),))))

    def test_replay_binding_keeps_each_seats_siting_choices(self):
        w, _, _ = self.scene()
        a = named_content(self.agent(w))
        self.assertNotEqual(a, named_content(self.agent(w, buildings=False)))
        self.assertNotEqual(a, named_content(self.agent(w, seconds=5)))
        self.assertEqual(a, named_content(self.agent(w)))
