"""Resource-side selection uses the same worker visibility and purchase limits."""
from math import dist
from unittest import TestCase

from sim import Grid, Order, Slot, World
from sim.economy import audit
from sim.match import openings
from sim.per import Seat, host_snapshot
from sim.per.host_controller import HostController
from sim.per.host_restart import machine_digest
from sim.per.language import ScriptError
from sim.tests.test_host_vm import script

REASON = "placement:local-wood-builder"
CAMP = "(defrule (true) => (build lumber-camp) (disable-self))"


class LumberBuilders(TestCase):
    def scene(self, *, resource="wood", empty=True, close=False):
        w = World(Grid.plain(40, 25), [Slot(1, stock=(300, 350, 0, 0)), Slot(2)],
                  hz=2, systems={"construction": {}}, trace=True)
        w.spawn(1, "town_center", (6, 10))
        w.spawn(2, "town_center", (35, 13))
        node = w.resource(resource, (19.5, 10.5), 200)
        if resource != "wood":
            w.resource("wood", (20.5, 10.5), 200)
        worker = w.spawn(1, "villager", (18.5, 10.5))
        other = w.spawn(1, "villager", (17.5, 10.5) if close else (9.5, 8.5)) if empty else None
        w.step()
        w.step({1: [Order(worker, "gather", node)]})
        for _ in range(50):
            if w.units[worker].cargo >= 3:
                break
            w.step()
        self.assertEqual((w.units[worker].cargo_kind, w.units[worker].cargo), (resource, 3))
        self.addCleanup(audit, w)
        return w, worker, other

    def host(self, w, flag, *, program=CAMP, approx=True):
        seat = Seat(1, w.grid.rows, {1: (6, 10), 2: (35, 13)})
        settings = openings()
        if flag is not None:
            settings = dict(settings, script_lumber_builders=flag)
        return HostController(script(program), seat, book=settings, rules=w.rules, allow_approximate=approx)

    def test_worker_already_cutting_wood_can_build_near_it_without_losing_cargo(self):
        w, carrier, other = self.scene()
        view = w.observe(1)
        original, off, on = [self.host(w, option) for option in (None, False, True)]
        self.assertEqual(host_snapshot.named_content(original), host_snapshot.named_content(off))
        self.assertNotEqual(host_snapshot.named_content(on), host_snapshot.named_content(off))
        legacy, = original(view)
        self.assertEqual((legacy,), off(view))
        self.assertEqual(legacy.actor, other)
        self.assertGreater(dist(legacy.point, (19.5, 10.5)), 8)
        build, = on(view)
        self.assertEqual((build.verb, build.item, build.actor), ("build", "lumber_camp", carrier))
        self.assertLess(dist(build.point, (19.5, 10.5)), 2)
        self.assertEqual(on.approximation_counts, {REASON: 1})
        receipt = w.issue({1: [build]})
        self.assertEqual(receipt, ((1, carrier, ""),))
        on.acknowledge(w.tick, receipt)
        for _ in range(100):
            w.step()
            if w.counts["constructed"]:
                break
        self.assertEqual((w.counts["foundation"], w.counts["constructed"]), (1, 1))
        self.assertEqual(w.players[1].totals["spent"], [0, 100, 0, 0])
        self.assertEqual(w.players[1].stock, [300, 250, 0, 0])
        self.assertEqual(w.units[carrier].cargo, 3)

    def test_no_change_for_another_resource_or_an_eligible_empty_worker(self):
        for case in (dict(resource="food"), dict(close=True), dict(empty=False)):
            with self.subTest(case=case):
                w, carrier, other = self.scene(**case)
                on = self.host(w, True)
                order, = on(w.observe(1))
                self.assertEqual((order,), self.host(w, False)(w.observe(1)))
                self.assertEqual(order.actor, other or carrier)
                self.assertNotIn(REASON, on.approximation_counts)

    def test_no_replacement_of_explicit_orders_and_sites(self):
        w, carrier, other = self.scene()
        move = """(defrule (true) => (up-full-reset-search) (up-find-local c: villager c: 1)
                  (set-goal 30 17) (set-goal 31 9) (up-target-point 30 action-move -1 -1)
                  (build lumber-camp))"""
        line = """(defrule (true) => (set-goal 30 11) (set-goal 31 11)
                  (up-build-line 30 30 c: lumber-camp))"""
        for program in (move, line):
            ai = self.host(w, True, program=program)
            orders = ai(w.observe(1))
            self.assertEqual(orders, self.host(w, False, program=program)(w.observe(1)))
            self.assertEqual((orders[-1].verb, orders[-1].actor), ("build", other))
            self.assertNotIn(REASON, ai.approximation_counts)
            if program == move:
                self.assertEqual(orders[0], Order(carrier, "move", point=(17, 9)))
            else:
                self.assertEqual(orders[0].point, (11, 11))

    def test_invalid_setting_and_strict_rollback(self):
        w, _, _ = self.scene()
        with self.assertRaisesRegex(ValueError, "script_lumber_builders"):
            self.host(w, 1)
        ai = self.host(w, True, approx=False)
        before = (machine_digest(ai), w.checksum())
        with self.assertRaisesRegex(ScriptError, REASON):
            ai(w.observe(1))
        self.assertEqual(before, (machine_digest(ai), w.checksum()))
        self.assertIsNone(ai.last_view)
