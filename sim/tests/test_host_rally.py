"""Rally points affect production only through the public construction system."""
from unittest import TestCase

from sim import Grid, Order, Slot, World
from sim.economy import audit
from sim.per import Seat
from sim.per.host_controller import HostController
from sim.per.language import ScriptError
from sim.tests.test_host_vm import script


class RallyTests(TestCase):
    def scene(self, body, *, approx=False, system=True):
        grid = Grid.plain(36, 27)
        w = World(grid, [Slot(1, stock=(250, 150, 0, 0)), Slot(2)], hz=2,
                  systems={"construction": {}} if system else None)
        seat = Seat(1, grid.rows, {1: (5, 7), 2: (30, 20)})
        tc = w.spawn(1, "town_center", (5, 7))
        w.spawn(2, "town_center", (30, 20))
        self.addCleanup(audit, w)
        p = script("(defrule (true) => (up-full-reset-search)"
                   " (up-find-local c: town-center c: 1) " + body + " (disable-self))")
        return w, tc, HostController(p, seat, rules=w.rules, allow_approximate=approx)

    def test_new_villager_moves_only_when_rally_still_active(self):
        for reset in (False, True):
            w, tc, ai = self.scene("(set-goal 11 23) (set-goal 12 11)"
                                   "(up-target-point 11 action-gather -1 -1)")
            orders = ai(w.observe(1))
            self.assertEqual(orders, (Order(tc, "rally", point=(23, 11)),))
            w.step({1: orders})
            if reset:
                _, _, clear = self.scene("(set-goal 11 -1) (set-goal 12 -1)"
                                         "(up-target-point 11 action-gather -1 -1)")
                orders = clear(w.observe(1))
                self.assertEqual(orders, (Order(tc, "rally"),))
                w.step({1: orders})
            w.step({1: [Order(tc, "train", item="villager")]})
            w.advance(until=27*w.hz)
            v = next(u for u in w.observe(1).own if u.kind == "villager")
            self.assertEqual(v.order.verb, "idle" if reset else "move")
            self.assertEqual(v.order.point, None if reset else (23., 11.))

    def test_select_one_garrisoned_villager_does_not_unload_its_neighbor(self):
        w, tc, _ = self.scene("(do-nothing)")
        actors = [w.spawn(1, "villager", (8.5, y)) for y in (6.5, 8.5)]
        w.step({1: [Order(i, "board", tc) for i in actors]})
        w.advance(until=14)
        self.assertEqual(w.units[tc].capacity_used, 2)
        _, _, select = self.scene("(up-full-reset-search) (fe-filter-garrisoned c: 2)"
                                  "(up-find-local c: villager c: 1)"
                                  "(up-target-point 0 action-ungarrison -1 -1)")
        orders = select(w.observe(1))
        self.assertEqual(len(orders), 1)
        self.assertEqual((orders[0].actor, orders[0].verb), (tc, "unload"))
        self.assertIn(orders[0].target, actors)
        self.assertEqual(w.issue({1: orders}), ((1, tc, ""),))
        self.assertFalse(w.units[orders[0].target].inside)
        self.assertEqual(w.units[tc].capacity_used, 1)
        self.assertEqual(w.issue({1: orders}), ((1, tc, "passenger_unavailable"),))
        self.assertEqual(sum(w.units[i].inside == tc for i in actors), 1)

    def test_filter_modes_distinguish_inside_outside_and_both_lists(self):
        w, tc, _ = self.scene("(do-nothing)")
        outside = w.spawn(1, "villager", (12.5, 5.5))
        passenger = w.spawn(1, "villager", (8.5, 8.5))
        w.step({1: [Order(passenger, "board", tc)]})
        w.advance(until=14)
        self.assertEqual(w.units[passenger].inside, tc)
        for mode, count in ((0, 1), (1, 2), (2, 1)):
            _, _, ai = self.scene(f"""
                (set-strategic-number sn-focus-player-number my-player-number)
                (up-full-reset-search) (fe-filter-garrisoned c: {mode})
                (up-find-local c: villager c: 5) (up-find-remote c: villager c: 5)
                (up-get-search-state 20) (up-set-target-object 1 c: 0)
                (up-get-object-data 17 34)
                (up-reset-search 1 1 1 1) (up-reset-filters)
                (up-find-local c: villager c: 5) (up-get-search-state 40)
                (up-set-target-object 1 c: 0) (up-get-object-data 17 44)
                (fe-filter-garrisoned c: 2) (up-full-reset-search)
                (up-find-local c: villager c: 5) (up-get-search-state 50)
                (up-set-target-object 1 c: 0) (up-get-object-data 17 54)
            """)
            self.assertFalse(ai(w.observe(1)))
            with self.subTest(mode=mode):
                self.assertEqual((ai.goals[20], ai.goals[22]), (count, count))
                if mode != 1:
                    self.assertEqual(ai.goals[34], int(mode == 2))
                self.assertEqual((ai.goals[40], ai.goals[44], ai.goals[50], ai.goals[54]), (1, 0, 1, 0))
        self.assertFalse(w.units[outside].inside)

    def test_invalid_garrison_filter_does_not_broaden_selection(self):
        w, _, ai = self.scene("(fe-filter-garrisoned c: 3)")
        with self.assertRaisesRegex(ScriptError, "garrison filter"):
            ai(w.observe(1))
        self.assertEqual(ai.state.passes, 0)

    def test_own_carrier_and_directional_unload_are_isolated(self):
        w, tc, ai = self.scene("""
            (up-set-target-object 1 c: 0)
            (up-get-object-data 0 80)
            (up-full-reset-search)
            (fe-filter-garrisoned c: 2)
            (up-find-local c: villager c: 1)
            (up-set-target-object 1 c: 0)
            (up-get-object-data object-data-garrison-id 81)
            (up-full-reset-search)
            (fe-filter-garrisoned c: 0)
            (up-find-local c: town-center c: 1)
            (set-goal 11 26) (set-goal 12 7)
            (up-target-point 11 action-unload -1 -1)""", approx=True)
        actor = w.spawn(1, "villager", (8.5, 7.5))
        w.step({1: [Order(actor, "board", tc)]})
        w.advance(until=14)
        self.assertEqual(w.units[actor].inside, tc)
        orders = ai(w.observe(1))
        self.assertGreater(ai.goals[80], 0)
        self.assertEqual(ai.goals[81], ai.goals[80])
        self.assertNotEqual(ai.goals[81], tc)
        self.assertEqual(orders, (Order(tc, "unload", point=(6.75, 7.)),))
        self.assertEqual(w.issue({1: orders}), ((1, tc, ""),))
        self.assertFalse(w.units[actor].inside)
        self.assertLess(w.units[actor].x, 11)
        self.assertIn("object:own-carrier-handle", ai.state.approximations)
        self.assertIn("order:building-unload-direction", ai.state.approximations)

    def test_empty_remote_list_uses_selected_object_in_option_one(self):
        w, tc, ai = self.scene("""
           (up-set-target-object 1 c: 0)
           (up-target-objects 1 action-gather -1 -1)""", approx=True)
        self.assertEqual(ai(w.observe(1)), (Order(tc, "rally", point=(5, 7)),))
        self.assertFalse(ai.blocked)
        self.assertIn("order:rally-object-position", ai.state.approximations)

    def test_negative_index_is_limited_to_approximate_rally_clear(self):
        for allow in (True, False):
            w, tc, ai = self.scene("(up-target-point -1 11 -1 -1)", approx=allow)
            if allow:
                self.assertEqual(ai(w.observe(1)), (Order(tc, "rally"),))
                self.assertIn("order:rally-negative-index", ai.state.approximations)
            else:
                with self.assertRaisesRegex(ScriptError, "rally-negative-index"):
                    ai(w.observe(1))
        w, tc, ai = self.scene("(up-target-point -1 action-move -1 -1)", approx=True)
        with self.assertRaisesRegex(ScriptError, "register"):
            ai(w.observe(1))

    def test_missing_system_and_wrong_adjustment_do_not_claim_a_reset(self):
        w, _, ai = self.scene("(up-target-point 0 action-gather -1 -1)", system=False, approx=True)
        self.assertFalse(ai(w.observe(1)))
        self.assertIn("manager:rally-unavailable", ai.state.approximations)
        w, _, ai = self.scene("(set-strategic-number 292 5) (set-goal 11 -1) (set-goal 12 -1)"
                              "(up-target-point 11 action-gather -1 -1)")
        self.assertFalse(ai(w.observe(1)))
        self.assertTrue(ai.blocked)
