"""Optional, individually addressed building exits preserve targeting and receipts."""
import os
from unittest import TestCase, skipUnless

from sim import Grid, Order, Slot, World
from sim.economy import audit
from sim.match import openings
from sim.native.command import use_commands
from sim.per import Seat
from sim.per.host_controller import HostController
from sim.per.language import ScriptError
from sim.tests.test_host_vm import script

FIND = "(up-full-reset-search) (fe-filter-garrisoned c: 2) (up-find-local c: villager c: 2)"
EXIT = "(up-target-point 0 action-ungarrison -1 -1)"
LIB = os.environ.get("SIM_NATIVE_TEST_LIBRARY")


class BuildingExitTests(TestCase):
    def scene(self, body=FIND + EXIT, *, enabled=True, approx=True, rally=False):
        grid = Grid.plain(36, 27)
        systems = {"construction": {"independent_rally": rally, "passenger_exits": enabled}}
        w = World(grid, [Slot(1, stock=(250, 150, 0, 0)), Slot(2)], hz=2, systems=systems)
        tc = w.spawn(1, "town_center", (5, 7))
        w.spawn(2, "town_center", (30, 20))
        self.addCleanup(audit, w)
        ids = [w.spawn(1, "villager", (8.5, y)) for y in (6.5, 7.5, 8.5)]
        w.step({1: [Order(i, "board", tc) for i in ids]})
        w.advance(until=16)
        self.assertEqual(w.units[tc].capacity_used, 3)
        seat = Seat(1, grid.rows, {1: (5, 7), 2: (30, 20)})
        p = script("(defrule (true) => " + body + " (disable-self))")
        ai = HostController(p, seat, rules=w.rules, allow_approximate=approx,
                            book=dict(openings(), systems=systems))
        return w, tc, ids, ai

    def test_partial_selection_uses_named_exits_without_touching_a_neighbor(self):
        w, tc, ids, ai = self.scene()
        orders = ai(w.observe(1))
        selected = {o.target for o in orders}
        self.assertEqual(len(orders), 2)
        self.assertEqual(len(selected), 2)
        self.assertTrue(selected < set(ids))
        self.assertTrue(all(o == Order(tc, "unload", o.target) for o in orders))
        self.assertIn("order:multiple-passenger-exits", ai.state.approximations)
        self.assertEqual(w.issue({1: orders}), ((1, tc, ""),) * 2)
        self.assertEqual(w.commanded[tc], (2, w.tick))
        self.assertEqual({i for i in ids if not w.units[i].inside}, selected)
        self.assertEqual(w.issue({1: orders}), ((1, tc, "passenger_unavailable"),) * 2)
        self.assertEqual(w.units[tc].capacity_used, 1)

    def test_distinct_commands_in_one_scan_and_repeated_selection(self):
        w, tc, ids, ai = self.scene(FIND + """
            (up-set-target-object 1 c: 0) (up-get-object-data 0 10)
            (up-set-target-object 1 c: 1) (up-get-object-data 0 11)
            (up-full-reset-search) (up-add-object-by-id 1 g: 10)""" + EXIT + EXIT +
            "(up-full-reset-search) (up-add-object-by-id 1 g: 11)" + EXIT)
        orders = ai(w.observe(1))
        self.assertEqual(len(orders), 2)
        self.assertEqual(len({o.target for o in orders}), 2)
        self.assertIn("carrier_already_reserved", str(ai.blocked))
        self.assertEqual(w.issue({1: orders}), ((1, tc, ""),) * 2)
        self.assertEqual(sum(w.units[i].inside == tc for i in ids), 1)

    def test_disabled_keeps_legacy_limit_and_strict_rejects_approximation(self):
        w, tc, ids, ai = self.scene(enabled=False)
        orders = ai(w.observe(1))
        self.assertEqual(len(orders), 1)
        self.assertIn("order:one-passenger-per-carrier", ai.state.approximations)
        self.assertIn("partial_unload_selection", str(ai.blocked))
        self.assertEqual(w.issue({1: orders}), ((1, tc, ""),))
        self.assertEqual(w.units[tc].capacity_used, 2)
        w, tc, ids, ai = self.scene(approx=False)
        with self.assertRaisesRegex(ScriptError, "multiple-passenger-exits"):
            ai(w.observe(1))
        self.assertEqual(w.units[tc].capacity_used, 3)
        self.assertEqual(ai.orders, ())

    def test_full_selection_remains_one_command(self):
        w, tc, ids, ai = self.scene(FIND.replace("villager c: 2", "villager c: 3")
                                    + EXIT, approx=False)
        self.assertEqual(ai(w.observe(1)), (Order(tc, "unload"),))

    def test_unload_all_and_competing_actions_do_not_share_a_channel(self):
        for kind in ("unload", "idle", "train"):
            with self.subTest(kind):
                w, tc, ids, _ = self.scene()
                both = [Order(tc, "unload", i) for i in ids[:2]]
                self.assertEqual(w.issue({1: [*both, Order(tc, kind)]}), ((1, tc, "conflict"),) * 3)
                self.assertEqual(w.units[tc].capacity_used, 3)
        w, tc, ids, _ = self.scene(enabled=False)
        self.assertEqual(w.issue({1: [Order(tc, "unload", i) for i in ids[:2]]}),
                         ((1, tc, "conflict"),) * 2)

    def test_duplicate_and_unavailable_targets_cannot_eject_others(self):
        w, tc, (a, b, c), _ = self.scene()
        orders = [Order(tc, "unload", uid) for uid in (a, b, a, 999)]
        self.assertEqual([r for _, _, r in w.issue({1: orders})],
                         ["conflict", "", "conflict", "passenger_unavailable"])
        self.assertEqual([w.units[i].inside for i in (a, b, c)], [tc, 0, tc])

    def test_two_followups_keep_their_own_actor_and_run_after_exits(self):
        w, tc, ids, ai = self.scene("""
            (up-full-reset-search) (up-find-local c: town-center c: 1)
            (set-goal 20 23) (set-goal 21 11)
            (up-target-point 20 action-gather -1 -1)""" + FIND + EXIT, rally=True)
        orders = ai(w.observe(1))
        self.assertEqual([o.verb for o in orders], ["unload", "unload", "move", "move", "rally"])
        self.assertEqual([o.target for o in orders[:2]], [o.actor for o in orders[2:4]])
        self.assertFalse(any(error for _, _, error in w.issue({1: orders})))
        self.assertEqual(w.units[tc].capacity_used, 1)

    def test_switch_is_boolean(self):
        with self.assertRaisesRegex(ValueError, "passenger_exits"):
            self.scene(enabled=1)

    @skipUnless(LIB, "native command library required")
    def test_abi_v1_falls_back_for_the_whole_batch(self):
        w, tc, ids, _ = self.scene()
        with use_commands(LIB) as api:
            result = w.issue({1: [Order(tc, "unload", i) for i in ids[:2]]})
        self.assertEqual(result, ((1, tc, ""),) * 2)
        self.assertEqual(w.units[ids[2]].inside, tc)
        self.assertEqual(api.report()["python"]["passenger-exits"]["unload"]["accepted"], 2)
