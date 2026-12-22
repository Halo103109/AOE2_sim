"""Exercise real issuer, costs, queue, delivery and worker conservation for PER actions."""
from unittest import TestCase

from sim import Grid, Order, Slot, World
from sim.economy import audit
from sim.per import Seat
from sim.per.host_controller import HostController
from sim.per.language import ScriptError
from sim.tests.test_host_vm import script


class CommandTests(TestCase):
    def fixture(self, body, *, fish=False, modules=True):
        grid = Grid(["."*40]*13 + ["~"*40]*10)
        systems = {"construction": {}, "harvest": {}, "endgame": {}} if modules else None
        w = World(grid, [Slot(1, stock=(200, 300, 200, 150), age=2), Slot(2)],
                  systems=systems, hz=2, victory="conquest")
        seat = Seat(1, grid.rows, {1: (5, 7), 2: (32, 7)})
        w.spawn(1, "town_center", (5, 7))
        w.spawn(2, "town_center", (32, 7))
        if fish:
            w.spawn(1, "dock", (5.5, 14.5))
            actor = w.spawn(1, "fishing_ship", (12.5, 16.5))
        else:
            actor = w.spawn(1, "villager", (11.5, 7.5))
        self.addCleanup(audit, w)
        return w, HostController(script(body), seat, rules=w.rules), actor

    def issue(self, w, orders):
        result = w.issue({1: orders})
        self.assertEqual(len(result), len(orders))
        self.assertFalse(any(r[-1] for r in result), result)

    def test_drop_threshold_trip_resume_and_accounting(self):
        for fish, resource, tile, medium, source, where in (
            (False, 907, (12.5, 7.5), "land", "berry", 68),
            (True, 933, (13.5, 16.5), "water", "deep_fish", 45),
        ):
            with self.subTest(fish=fish):
                body = f"""
                (defrule (true) => (up-full-reset-search)
                    (up-find-local c: {"fishing-ship" if fish else "villager"} c: 1)
                    (up-set-target-object 1 c: 0)
                    (up-get-object-data object-data-dropsite 110)
                    (up-get-object-data object-data-resource 111)
                    (up-get-object-data object-data-gather-type 112)
                    (up-drop-resources {resource} c: 2))"""
                w, ai, actor = self.fixture(body, fish=fish)
                w.resource("food", tile, 100, medium=medium, source=source)
                initial = w.observe(1).stock[0]
                self.issue(w, [Order(actor, "gather", -1)])
                u = w.units[actor]
                for i in range(100):
                    w.step()
                    orders = ai(w.observe(1))
                    if u.cargo < 2:
                        self.assertFalse(orders)
                    else:
                        break
                self.assertEqual((ai.goals[110], ai.goals[111], ai.goals[112]), (where, -1, 0))
                self.assertEqual(orders, (Order(actor, "drop"),))
                amount = u.cargo
                self.issue(w, orders)
                self.assertEqual(w.observe(1).stock[0], initial)
                w.step()
                self.assertEqual(w.observe(1).stock[0], initial)
                for i in range(80):
                    if not u.cargo:
                        break
                    self.issue(w, ai(w.observe(1)))
                    w.step()
                self.assertEqual(w.observe(1).stock[0], initial+amount)
                self.assertEqual(u.order.verb, "gather")
                self.assertFalse(u.returning)
                self.assertEqual(w.counts["delivery"], 1)
                for i in range(80):
                    w.step()
                    if u.cargo:
                        break
                self.assertGreater(u.cargo, 0)

    def test_empty_load_wrong_resource_and_idle_with_cargo(self):
        w, ai, worker = self.fixture("""(defrule (true) => (up-drop-resources wood c: 1))""")
        w.resource("gold", (12.5, 7.5), 50, source="gold_vein")
        initial = w.observe(1).stock
        self.assertEqual(w.issue({1: [Order(worker, "drop")]})[0][-1], "empty_load")
        self.issue(w, [Order(worker, "gather", -1)])
        while not w.units[worker].cargo and w.tick < 60:
            w.step()
        self.assertFalse(ai(w.observe(1)))
        self.issue(w, [Order(worker, "idle")])
        self.issue(w, [Order(worker, "drop")])
        w.advance(until=45)
        self.assertEqual(w.units[worker].order.verb, "idle")
        self.assertEqual(w.observe(1).stock[2], initial[2]+1)

    def test_duc_cancels_foundation_once_and_frees_builder(self):
        w, ai, worker = self.fixture("""
          (defrule (true) => (up-full-reset-search)
            (up-filter-status c: status-pending c: list-active)
            (up-find-status-local c: house c: 8)
            (up-target-point 0 action-delete -1 -1))""")
        before = w.observe(1).stock
        self.issue(w, [Order(worker, "build", point=(13, 8), item="house")])
        foundation = w.units[worker].order.target
        paid = w.observe(1).stock
        self.assertLess(paid[1], before[1])
        for _ in range(4):
            w.step()
        orders = ai(w.observe(1))
        self.assertEqual(orders, (Order(foundation, "cancel_build"),))
        self.issue(w, orders)
        self.assertNotIn(foundation, w.units)
        self.assertEqual(w.units[worker].order.verb, "idle")
        refund = w.observe(1).stock
        self.assertLess(refund[1], before[1])
        self.assertGreater(refund[1], paid[1])
        self.assertEqual(w.issue({1: orders})[0][-1], "unavailable")
        self.assertEqual(w.observe(1).stock, refund)
        self.assertFalse(w.counts["death"])

    def test_remove_only_own_finished_objects_and_reconcile_queue(self):
        w, ai, worker = self.fixture("""
          (defrule (true) => (up-delete-objects c: villager c: 25) (delete-building archery-range))""")
        bow = w.spawn(1, "range", (8.5, 9.5))
        low = w.spawn(1, "villager", (12.5, 6.5), hp=15)
        enemy = w.spawn(2, "villager", (11.5, 6.5), hp=12)
        self.issue(w, [Order(bow, "train", item="archer")])
        paid = w.observe(1).stock
        orders = ai(w.observe(1))
        self.assertCountEqual(orders, [Order(bow, "retire"), Order(low, "retire")])
        self.assertEqual(w.issue({1: [Order(enemy, "retire")]})[0][-1], "unavailable")
        self.issue(w, orders)
        self.assertIn(worker, w.units)
        self.assertIn(enemy, w.units)
        self.assertNotIn(low, w.units)
        self.assertNotIn(bow, w.units)
        self.assertEqual(w.observe(1).stock, paid)
        self.assertEqual(w.players[1].reserved, 0)
        self.assertEqual(w.counts["interrupted"], 1)
        self.assertTrue(all(e["reason"] == "retired" for e in w.events if e["event"] == "death"))

    def test_resignation_requires_world_support_and_affects_only_issuing_seat(self):
        text = "(defrule (true) => (resign))"
        w, ai, _ = self.fixture(text, modules=False)
        with self.assertRaisesRegex(ScriptError, "endgame"):
            ai(w.observe(1))
        w, ai, _ = self.fixture(text)
        self.issue(w, ai(w.observe(1)))
        self.assertTrue(w.observe(1).resign_pending)
        self.assertFalse(w.observe(2).resign_pending)
        w.step()
        self.assertTrue(w.players[1].defeated)
        self.assertFalse(w.players[2].defeated)
