"""Keep direct garrison requests ahead of the labor helper after a spent move."""
from dataclasses import replace
from unittest import TestCase

from sim import Grid, Slot, World, Order
from sim.match import openings
from sim.per import Seat
from sim.per.host_controller import HostController
from sim.per.host_snapshot import named_content
from sim.tests.test_host_vm import script


TAG = "order:board-after-arrival"
SELECT = """
(defrule (true) =>
  (up-full-reset-search) (up-find-local c: town-center c: 1)
  (up-set-target-object search-local c: 0) (up-get-object-data 0 31)
  (up-full-reset-search) (up-find-local c: villager c: 10)
  (set-strategic-number 292 5)
  (set-goal 51 13) (set-goal 52 9))
"""
MOVE = "(defrule (true) => (up-target-point 51 action-move -1 -1))"
BOARD = """
(defrule (up-set-target-by-id g: 31) =>
  (up-target-objects 1 action-garrison -1 -1))
"""


class BoardAfterArrival(TestCase):
    def scene(self, body=MOVE + BOARD, *, enabled=True, permitted=True,
              gather=False, workers=1, x=13.5):
        w = World(Grid.plain(46, 30), [Slot(1), Slot(2)], hz=2, trace=True)
        starts = {1: (10, 10), 2: (39, 18)}
        tc = w.spawn(1, "town_center", starts[1])
        w.spawn(2, "town_center", starts[2])
        ids = [w.spawn(1, "villager", (x, 9.5 + i)) for i in range(workers)]
        w.resource("wood", (15.5, 9.5), 50, blocks=True)
        w.step()
        book = openings()
        if enabled is not None:
            book["script_board_after_arrival"] = enabled
        ai = HostController(script(SELECT + body), Seat(1, w.grid.rows, starts),
                            rules=w.rules, book=book, allow_approximate=permitted,
                            auto_gather=gather)
        return w, ai, tc, ids

    def test_explicit_order_wins_before_assistance_and_still_needs_admission(self):
        for helper in (False, True):
            with self.subTest(helper=helper):
                w, ai, tc, (uid,) = self.scene(gather=helper)
                orders = ai(w.observe(1))
                self.assertEqual(orders, (Order(uid, "board", tc),))
                self.assertEqual(ai.approximation_counts.get(TAG), 1)
                self.assertFalse(ai.blocked)
                self.assertNotIn(uid, ai.assisted)
                self.assertFalse(w.units[uid].inside)
                receipts = w.issue({1: orders})
                self.assertEqual(len(receipts), 1)
                self.assertFalse(receipts[0][2])
                if ai.awaiting is not None:
                    ai.acknowledge(w.tick, receipts)
                for _ in range(20):
                    w.step()
                    if w.units[uid].inside:
                        break
                self.assertEqual(w.units[uid].inside, tc)
                self.assertEqual(sum(e["event"] == "boarded" for e in w.events), 1)

    def test_real_move_and_unproven_small_distance_are_preserved_per_worker(self):
        for x in (13.5, 13.526):
            with self.subTest(x=x):
                w, ai, tc, (a, b) = self.scene(workers=2, x=x)
                orders = {o.actor: o for o in ai(w.observe(1))}
                self.assertEqual(orders[b], Order(b, "move", point=(13.5, 9.5)))
                expected = Order(a, "board", tc) if x == 13.5 else Order(a, "move", point=(13.5, 9.5))
                self.assertEqual(orders[a], expected)
                self.assertEqual(len(ai.blocked), 1 if x == 13.5 else 2)

    def test_no_replacement_of_board_or_unchanged_stop(self):
        for body, verb in ((BOARD + MOVE, "board"), (MOVE.replace("action-move", "action-stop") + BOARD, None)):
            with self.subTest(verb=verb):
                w, ai, tc, (uid,) = self.scene(body)
                self.assertEqual(ai(w.observe(1)), (Order(uid, verb, tc),) if verb else ())
                self.assertNotIn(TAG, ai.approximation_counts)
                self.assertEqual(len(ai.blocked), 1)

    def test_cannot_displace_manual_work_or_use_a_full_or_incomplete_tc(self):
        for condition in ("manual", "full", "foundation"):
            with self.subTest(condition=condition):
                w, ai, tc, (uid,) = self.scene()
                v = w.observe(1)
                def changed(unit):
                    if condition == "manual" and unit.id == uid:
                        return replace(unit, order=Order(uid, "move", point=(16.5, 9.5)))
                    if condition == "full" and unit.id == tc:
                        return replace(unit, capacity_used=w.spec(w.units[tc]).garrison)
                    if condition == "foundation" and unit.id == tc:
                        return replace(unit, finished=False)
                    return unit
                v = replace(v, own=tuple(map(changed, v.own)))
                self.assertEqual(ai(v), (Order(uid, "move", point=(13.5, 9.5)),))
                self.assertNotIn(TAG, ai.approximation_counts)

    def test_legacy_and_strict_preserve_their_order_and_binding(self):
        bindings = []
        for enabled, permitted in ((None, True), (False, True), (True, False)):
            w, ai, _, (uid,) = self.scene(enabled=enabled, permitted=permitted)
            bindings.append(named_content(ai))
            self.assertEqual(ai(w.observe(1)), (Order(uid, "move", point=(13.5, 9.5)),))
            self.assertEqual(len(ai.blocked), 1)
            self.assertNotIn(TAG, ai.approximation_counts)
        self.assertEqual(bindings[0], bindings[1])
        self.assertEqual((*bindings[0], "script_board_after_arrival"), bindings[2])
        for bad in (1, "true", {}):
            with self.assertRaisesRegex(ValueError, "script_board_after_arrival"):
                self.scene(enabled=bad)
