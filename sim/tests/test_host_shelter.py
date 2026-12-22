"""Hold, release and resume pass through ordinary PER and world receipts."""
from unittest import TestCase

from sim import Grid, Order, Slot, World
from sim.economy import audit
from sim.per import Seat
from sim.per.host_controller import HostController
from sim.per.language import ScriptError
from sim.tests.test_host_vm import script


class HostShelterTests(TestCase):
    def setUp(self):
        g = Grid.plain(54, 36)
        starts = {1: (8, 10), 2: (44, 10)}
        self.seat = Seat(1, g.rows, starts)
        self.w = w = World(g, [Slot(1, stock=(500, 0, 0, 0)), Slot(2)],
                           hz=1, limit_s=120, systems={"shelter": {}})
        self.tc, self.enemy = [w.spawn(k, "town_center", pos) for k, pos in starts.items()]
        self.addCleanup(audit, w)

    def ai(self, commands, **settings):
        p = script("(defrule (true) => " + commands + " (disable-self))")
        return HostController(p, self.seat, rules=self.w.rules, **settings)

    def test_only_existing_own_candidates_and_last_setting_does_not_cancel_train(self):
        w, tc = self.w, self.tc
        w.spawn(1, "town_center", (17, 24), foundation=True)
        ai = self.ai("""(up-gather-inside c: town-center c: -1)
                      (train villager)
                      (up-gather-inside c: town-center c: 1)""")
        orders = ai(w.observe(1))
        self.assertEqual(orders, (Order(tc, "train", item="villager"), Order(tc, "hold_inside", 1)))
        self.assertEqual(w.issue({1: orders}), ((1, tc, ""), (1, tc, "")))
        second = w.spawn(1, "town_center", (25, 8))
        self.assertEqual(w.issue({1: [Order(second, "train", item="villager")]}), ((1, second, ""),))
        w.advance(until=25)
        self.assertEqual(w.systems.shelter.modes, {tc: 1})
        self.assertEqual([w.units[k].capacity_used for k in (tc, second, self.enemy)], [1, 0, 0])
        self.assertEqual(sum(u.kind == "villager" for u in w.observe(1).own), 2)
        self.assertFalse(any(u.kind == "villager" for u in w.observe(2).visible))
        release = self.ai("(up-gather-inside c: town-center c: 0)")
        w.step({1: release(w.observe(1))})
        self.assertFalse(w.systems.shelter.modes or w.systems.shelter.recruits)
        self.assertEqual(w.units[tc].capacity_used, 0)

    def test_selected_building_returns_a_worker_to_previous_resource(self):
        w, tc = self.w, self.tc
        v = w.spawn(1, "villager", (10.5, 10.5))
        node = w.resource("wood", (13.5, 11.5), 40)
        w.observe(1)
        w.issue({1: [Order(v, "gather", w.resource_handle(1, node))]})
        w.step({1: [Order(v, "board", tc)]})
        self.assertEqual(w.units[v].inside, tc)
        ai = self.ai("""(up-full-reset-search)
           (up-find-local c: town-center c: 1)
           (up-target-point 0 13 -1 -1)""")
        orders = ai(w.observe(1))
        self.assertEqual(orders, (Order(tc, "return_work"),))
        w.step({1: orders})
        self.assertEqual(w.units[v].order, Order(v, "gather", node))
        self.assertFalse(w.units[v].inside)

    def test_unrecognized_policy_never_silently_releases(self):
        cmd = "(up-gather-inside c: town-center c: 15)"
        with self.assertRaisesRegex(ScriptError, "garrison-policy"):
            self.ai(cmd)(self.w.observe(1))
        self.assertEqual(self.ai(cmd, allow_approximate=True)(self.w.observe(1)), ())
