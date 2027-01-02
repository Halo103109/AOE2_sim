"""A default task on an owned depot is distinct from generic move and garrison."""
from dataclasses import replace
from unittest import TestCase

from sim import Grid, Order, Slot, World
from sim.economy import audit
from sim.match import openings
from sim.per import Seat
from sim.per.host_controller import HostController
from sim.per.host_snapshot import named_content
from sim.per.language import ScriptError
from sim.tests.test_host_default_repair import BODY
from sim.tests.test_host_vm import script


REASON = "order:default-local-deposit"


class DepotOrderTests(TestCase):
    def scene(self, *, cargo="food", hurt=False, pos=(12.5, 10.5), another=False):
        w = World(Grid.plain(46, 30), [Slot(1), Slot(2)], hz=2,
                  systems={"construction": {}}, trace=True)
        self.addCleanup(audit, w)
        building = w.rules.types["town_center"]
        tc = w.spawn(1, "town_center", (10, 10), hp=building.hp - (65 if hurt else 0))
        if another:
            w.spawn(1, "town_center", (15, 10))
        w.spawn(2, "town_center", (39, 18))
        uid = w.spawn(1, "villager", pos)
        if cargo:
            pick = (pos[0], pos[1] + 1)
            node = w.resource(cargo, pick, 40)
            handle = w.resource_handle(1, node)
            self.assertIsNotNone(handle)
            w.step({1: [Order(uid, "gather", handle)]})
            for _ in range(50):
                if w.units[uid].cargo:
                    break
                w.step()
            self.assertGreater(w.units[uid].cargo, 0)
        else:
            w.step()
        return w, tc, uid

    def host(self, w, *, enabled=True, body=BODY, strict=False, repair=False):
        book = dict(openings(), script_building_repair=repair)
        if enabled is not None:
            book["script_local_deposit"] = enabled
        seat = Seat(1, w.grid.rows, {1: (10, 10), 2: (39, 18)})
        return HostController(script(body), seat, rules=w.rules, book=book,
                              allow_approximate=not strict)

    def test_same_order_default_off_and_explicit_false(self):
        w, _, uid = self.scene()
        legacy = self.host(w, enabled=None)
        off = self.host(w, enabled=False)
        self.assertEqual(named_content(off), named_content(legacy))
        for ai in (legacy, off):
            self.assertEqual(ai(w.observe(1)), (Order(uid, "move", point=(10, 10)),))
            self.assertNotIn(REASON, ai.approximation_counts)

    def test_actual_load_is_credited_once_by_the_world_on_the_requested_depot(self):
        for kind, hurt in (("food", True), ("wood", False), ("stone", True), ("gold", False)):
            with self.subTest(kind=kind):
                w, tc, uid = self.scene(cargo=kind, hurt=hurt)
                u = w.units[uid]
                before = tuple(w.players[1].stock)
                units, assignment, hp = u.cargo, u.order, w.units[tc].hp
                ai = self.host(w, repair=True)
                orders = ai(w.observe(1))
                self.assertEqual(orders, (Order(uid, "drop"),))
                self.assertIn(REASON, ai.approximation_counts)
                self.assertNotIn(uid, ai.assisted)
                receipts = w.issue({1: orders})
                self.assertEqual(receipts, ((1, uid, ""),))
                ai.acknowledge(w.tick, receipts)
                self.assertEqual((tuple(w.players[1].stock), u.cargo), (before, units))
                w.step()
                self.assertEqual(u.order, assignment)
                self.assertEqual(u.cargo, 0)
                self.assertEqual(w.units[tc].hp, hp)
                deposits = [e for e in w.events if e["event"] == "delivery"]
                self.assertEqual([(e["actor"], e["target"], e["resource"], e["amount"])
                                  for e in deposits], [(uid, tc, kind, units)])
                self.assertEqual(sum(w.players[1].stock) - sum(before), units)
                self.assertFalse(any(o.verb == "drop" for o in ai(w.observe(1))))
                self.assertEqual(w.counts["delivery"], 1)

    def test_another_depot_outside_contact_does_not_interfere(self):
        w, _, uid = self.scene()
        w.spawn(1, "town_center", (23, 21))
        ai = self.host(w)
        self.assertEqual(ai(w.observe(1)), (Order(uid, "drop"),))

    def test_another_reachable_contact_or_distance_preserves_movement(self):
        for opts in (dict(pos=(16.5, 10.5)), dict(another=True)):
            with self.subTest(opts=opts):
                w, _, _ = self.scene(**opts)
                ai = self.host(w)
                orders = ai(w.observe(1))
                self.assertEqual([o.verb for o in orders], ["move"])
                self.assertNotIn(REASON, ai.approximation_counts)

    def test_earlier_move_and_explicit_board_keep_their_meaning(self):
        w, tc, uid = self.scene(hurt=True)
        earlier = BODY.replace("(up-target-objects 1 action-default",
                               "(up-target-objects 1 action-move -1 -1) (up-target-objects 1 action-default")
        for body, order in ((earlier, Order(uid, "move", point=(10, 10))),
                            (BODY.replace("action-default", "action-move"), Order(uid, "move", point=(10, 10))),
                            (BODY.replace("action-default", "action-garrison"), Order(uid, "board", tc))):
            ai = self.host(w, body=body)
            self.assertEqual(ai(w.observe(1)), (order,))
            self.assertNotIn(REASON, ai.approximation_counts)

    def test_empty_hands_and_unfinished_or_incompatible_targets(self):
        w, tc, uid = self.scene(hurt=True, cargo=None)
        self.assertEqual(self.host(w, repair=True)(w.observe(1)), (Order(uid, "repair", tc),))
        w, tc, uid = self.scene()
        v = w.observe(1)
        for actor, change in ((tc, dict(finished=False)), (uid, dict(inside=tc)),
                              (uid, dict(cargo_kind="fish"))):
            with self.subTest(change=change):
                view = replace(v, own=tuple(replace(u, **change) if u.id == actor else u for u in v.own))
                ai = self.host(w)
                self.assertEqual(ai(view), self.host(w, enabled=False)(view))
                self.assertNotIn(REASON, ai.approximation_counts)

    def test_one_task_per_actor_and_no_implicit_repair(self):
        w, tc, uid = self.scene(hurt=True)
        empty = w.spawn(1, "villager", (12.5, 9.5))
        ai = self.host(w, repair=True)
        self.assertCountEqual(ai(w.observe(1)), (Order(uid, "drop"), Order(empty, "repair", tc)))

    def test_visible_tree_on_one_side_of_a_corner_prevents_contact(self):
        w, _, uid = self.scene(pos=(12.5, 12.5))
        self.assertEqual(self.host(w)(w.observe(1)), (Order(uid, "drop"),))
        w.resource("wood", (12.5, 11.5), 80)
        ai = self.host(w)
        self.assertEqual(ai(w.observe(1)), (Order(uid, "move", point=(10, 10)),))
        self.assertNotIn(REASON, ai.approximation_counts)

    def test_do_not_silently_choose_a_different_nearby_town_center(self):
        w, _, uid = self.scene(pos=(17.5, 10.5))
        w.spawn(1, "town_center", (20, 10))
        # The search orders the first center, not the one beside the villager.
        ai = self.host(w)
        self.assertEqual(ai(w.observe(1)), (Order(uid, "move", point=(10, 10)),))
        self.assertNotIn(REASON, ai.approximation_counts)

    def test_same_scan_second_default_cannot_issue_or_charge_twice(self):
        w, tc, uid = self.scene()
        repeated = BODY.replace("(up-target-objects 1 action-default",
                                "(up-target-objects 1 action-default -1 -1) (up-target-objects 1 action-default")
        ai = self.host(w, body=repeated)
        orders = ai(w.observe(1))
        self.assertEqual(orders, (Order(uid, "drop"),))
        w.step({1: orders})
        self.assertEqual([e["target"] for e in w.events if e["event"] == "delivery"], [tc])

    def test_paid_repair_waits_for_a_second_default_order_after_delivery(self):
        w, tc, uid = self.scene(cargo="stone", hurt=True)
        start = w.units[tc].hp
        ai = self.host(w, repair=True)
        first = ai(w.observe(1))
        self.assertEqual(first, (Order(uid, "drop"),))
        receipts = w.issue({1: first})
        ai.acknowledge(w.tick, receipts)
        w.step()
        self.assertEqual(w.units[uid].cargo, 0)
        self.assertEqual(w.units[tc].hp, start)
        self.assertEqual(w.counts["delivery"], 1)
        self.assertEqual(ai(w.observe(1)), (Order(uid, "repair", tc),))
        self.assertEqual(w.counts["delivery"], 1)
        self.assertEqual(w.units[tc].hp, start)

    def test_option_binding_and_refusal(self):
        w, _, _ = self.scene()
        with self.assertRaisesRegex(ValueError, "script_local_deposit"):
            self.host(w, enabled=1)
        off = named_content(self.host(w, enabled=False))
        self.assertEqual(named_content(self.host(w)), (*off, "script_local_deposit"))
        ai = self.host(w, strict=True)
        with self.assertRaisesRegex(ScriptError, REASON):
            ai(w.observe(1))
        self.assertFalse(ai.goals)
