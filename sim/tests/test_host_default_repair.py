"""Explicit default tasks on a damaged own building must respect ownership and cost."""
from dataclasses import replace
from math import ceil
from unittest import TestCase

from sim import Grid, Order, Slot, World
from sim.economy import audit
from sim.match import openings
from sim.per import Seat
from sim.per.host_controller import HostController
from sim.per.host_snapshot import named_content
from sim.per.language import ScriptError
from sim.tests.test_host_vm import script


REASON = "order:default-building-repair"
BODY = """
(defrule (true) =>
  (up-full-reset-search) (up-find-local c: town-center c: 1)
  (up-set-target-object search-local c: 0) (up-get-object-data 0 31)
  (up-full-reset-search) (up-find-local c: villager c: 10))
(defrule (up-set-target-by-id g: 31) =>
  (up-target-objects 1 action-default -1 -1))
"""


class RepairOrders(TestCase):
    def scene(self, *, missing=120, stock=(100, 500, 0, 500), two=False, construction=True):
        systems = {"construction": {}} if construction else {}
        w = World(Grid.plain(46, 30), [Slot(1, stock=stock), Slot(2)], hz=2, systems=systems)
        spec = w.rules.types["town_center"]
        tc = w.spawn(1, "town_center", (10, 10), hp=spec.hp-missing)
        w.spawn(2, "town_center", (39, 18))
        people = [w.spawn(1, "villager", (12.5, 10.5))]
        if two:
            people.append(w.spawn(1, "villager", (12.5, 9.5)))
        w.step()
        self.addCleanup(audit, w)
        return w, tc, people

    def host(self, w, enabled=True, *, body=BODY, strict=False):
        book = openings()
        if enabled is not None:
            book = dict(book, script_building_repair=enabled)
        seat = Seat(1, w.grid.rows, {1: (10, 10), 2: (39, 18)})
        return HostController(script(body), seat, rules=w.rules, book=book, allow_approximate=not strict)

    def test_default_still_moves_without_explicit_opt_in(self):
        w, _, people = self.scene()
        for flag in (None, False):
            ai = self.host(w, flag)
            self.assertEqual(ai(w.observe(1)), (Order(people[0], "move", point=(10, 10)),))
            self.assertNotIn(REASON, ai.approximation_counts)

    def test_two_workers_repair_and_pay_ceiling_on_the_actual_target(self):
        w, tc, people = self.scene(two=True)
        ai = self.host(w)
        orders = ai(w.observe(1))
        self.assertEqual(orders, tuple(Order(i, "repair", tc) for i in people))
        self.assertIn(REASON, ai.approximation_counts)
        stock = tuple(w.players[1].stock)
        spec = w.rules.types["town_center"]
        receipts = w.issue({1: orders})
        self.assertEqual(receipts, tuple((1, i, "") for i in people))
        ai.acknowledge(w.tick, receipts)
        self.assertEqual(stock, tuple(w.players[1].stock))
        w.step()
        self.assertFalse(ai(w.observe(1)))  # Never reset identical repairs.
        for _ in range(80):
            if w.units[tc].hp == spec.hp:
                break
            w.step()
        self.assertEqual(w.units[tc].hp, spec.hp)
        self.assertTrue(all(w.units[i].order.verb == "idle" for i in people))
        self.assertEqual(w.counts["repaired"], 1)
        paid = [x-y for x, y in zip(stock, w.players[1].stock)]
        self.assertEqual(paid, [ceil(v*120/(2*spec.hp)) for v in spec.cost])
        self.assertGreater(sum(paid), 0)

    def test_accepted_repair_is_visible_to_the_next_rules_as_work_on_that_building(self):
        w, tc, _ = self.scene(two=True)
        director = self.host(w)
        w.step({1: director(w.observe(1))})
        observer = self.host(w, body="""
        (defrule (true) =>
          (up-full-reset-search) (up-find-local c: town-center c: 1)
          (up-set-target-object search-local c: 0)
          (up-get-object-data 0 30) (up-get-object-data 32 31)
          (up-full-reset-search) (up-find-local c: villager c: 1)
          (up-set-target-object search-local c: 0)
          (up-get-object-data 5 32) (up-get-object-data 6 33)
          (up-get-object-data 23 34) (up-get-object-data 72 35)
          (up-get-object-target-data 0 36))
        """, strict=True)
        self.assertFalse(observer(w.observe(1)))
        self.assertEqual([observer.goals[k] for k in (31, 32, 33, 35)], [2, 618, 718, 5127])
        self.assertEqual(observer.goals[34], observer.goals[30])
        self.assertEqual(observer.goals[36], observer.goals[30])
        self.assertLess(w.units[tc].hp, w.rules.types["town_center"].hp)

    def test_repair_cannot_start_inside_a_building(self):
        w, tc, (uid,) = self.scene()
        w.step({1: [Order(uid, "board", tc)]})
        for _ in range(6):
            w.step()
        self.assertEqual(w.units[uid].inside, tc)
        body = BODY.replace("(up-find-local c: villager", "(fe-filter-garrisoned c: 2) (up-find-local c: villager")
        ai = self.host(w, body=body)
        self.assertEqual(ai(w.observe(1)), self.host(w, False, body=body)(w.observe(1)))
        self.assertNotIn(REASON, ai.approximation_counts)

    def test_lack_of_stone_cannot_spend_wood_or_heal(self):
        w, tc, (uid,) = self.scene(stock=(0, 500, 0, 0))
        before = w.units[tc].hp
        orders = self.host(w)(w.observe(1))
        self.assertEqual(orders, (Order(uid, "repair", tc),))
        w.step({1: orders})
        self.assertEqual(w.units[tc].hp, before)
        self.assertEqual(w.players[1].stock, [0, 500, 0, 0])
        self.assertEqual(w.counts["repair_halted"], 1)
        self.assertEqual(w.units[uid].order.verb, "idle")

    def test_full_no_module_and_cargo_preserve_previous_resolution(self):
        for case in ("full", "off", "carrying", "unfinished"):
            with self.subTest(case=case):
                w, tc, (uid,) = self.scene(missing=0 if case == "full" else 120,
                                           construction=case != "off")
                view = w.observe(1)
                if case == "carrying":
                    view = replace(view, own=tuple(replace(u, cargo=5, cargo_kind="wood")
                                                   if u.id == uid else u for u in view.own))
                if case == "unfinished":
                    view = replace(view, own=tuple(replace(u, finished=False)
                                                   if u.id == tc else u for u in view.own))
                ai = self.host(w)
                self.assertEqual(ai(view), self.host(w, False)(view))
                self.assertNotIn(REASON, ai.approximation_counts)

    def test_explicit_orders_and_one_command_per_worker(self):
        w, tc, (uid,) = self.scene()
        for name, expected in [("action-move", Order(uid, "move", point=(10, 10))),
                               ("action-garrison", Order(uid, "board", tc))]:
            with self.subTest(name=name):
                ai = self.host(w, body=BODY.replace("action-default", name))
                self.assertEqual(ai(w.observe(1)), (expected,))
                self.assertNotIn(REASON, ai.approximation_counts)
        busy = BODY.replace("(up-target-objects 1 action-default",
                            "(up-target-objects 1 action-move -1 -1) (up-target-objects 1 action-default")
        ai = self.host(w, body=busy)
        self.assertEqual(ai(w.observe(1)), (Order(uid, "move", point=(10, 10)),))
        self.assertNotIn(REASON, ai.approximation_counts)

    def test_binding_explicit_bool_and_strict_refusal(self):
        w, *_ = self.scene()
        with self.assertRaisesRegex(ValueError, "script_building_repair"):
            self.host(w, 1)
        legacy = named_content(self.host(w, None))
        self.assertEqual(legacy, named_content(self.host(w, False)))
        self.assertNotEqual(legacy, named_content(self.host(w)))
        ai = self.host(w, strict=True)
        with self.assertRaisesRegex(ScriptError, REASON):
            ai(w.observe(1))
        self.assertFalse(ai.goals)

    def test_explicit_board_cannot_be_replaced_by_a_later_default_repair(self):
        w, tc, (uid,) = self.scene()
        body = BODY.replace("(up-target-objects 1 action-default",
                            "(up-target-objects 1 action-garrison -1 -1) (up-target-objects 1 action-default")
        ai = self.host(w, body=body)
        self.assertEqual(ai(w.observe(1)), (Order(uid, "board", tc),))
        self.assertNotIn(REASON, ai.approximation_counts)

    def test_repeated_default_task_waits_for_work_without_charging_again(self):
        w, tc, (uid,) = self.scene(missing=240)
        ai = self.host(w)
        initial = tuple(w.players[1].stock)
        spec = w.spec(w.units[tc])
        sent = []
        for _ in range(100):
            if w.units[tc].hp == spec.hp:
                break
            orders = ai(w.observe(1))
            if orders:
                sent.extend(orders)
                receipts = w.issue({1: orders})
                self.assertEqual(receipts, ((1, uid, ""),))
                ai.acknowledge(w.tick, receipts)
            w.step()
        self.assertEqual(sent, [Order(uid, "repair", tc)])
        self.assertEqual(w.units[tc].hp, spec.hp)
        self.assertEqual(w.counts["repaired"], 1)
        self.assertEqual([a-b for a, b in zip(initial, w.players[1].stock)],
                         [ceil(c * 240 / (2 * spec.hp)) for c in spec.cost])
