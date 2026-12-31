"""Rally points affect production only through the public construction system."""
from unittest import TestCase

from sim import Grid, Order, Slot, World
from sim.economy import audit
from sim.match import openings
from sim.per import Seat
from sim.per.controller import Scan
from sim.per.host_controller import HostController
from sim.per.language import ScriptError
from sim.tests.test_host_vm import script


class RallyTests(TestCase):
    def scene(self, body, *, approx=False, system=True, parallel=False, assist=False):
        grid = Grid.plain(36, 27)
        systems = {"construction": {"independent_rally": True} if parallel else {}} if system else {}
        w = World(grid, [Slot(1, stock=(250, 150, 0, 0)), Slot(2)], hz=2,
                  systems=systems or None)
        seat = Seat(1, grid.rows, {1: (5, 7), 2: (30, 20)})
        tc = w.spawn(1, "town_center", (5, 7))
        w.spawn(2, "town_center", (30, 20))
        self.addCleanup(audit, w)
        p = script("(defrule (true) => (up-full-reset-search)"
                   " (up-find-local c: town-center c: 1) " + body + " (disable-self))")
        return w, tc, HostController(p, seat, rules=w.rules, allow_approximate=approx, auto_gather=assist,
                                     book=dict(openings(), systems=systems))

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

    def test_rally_and_one_selected_exit_both_survive_a_later_reset(self):
        w, tc, ai = self.scene("""
            (up-set-target-object 1 c: 0) (up-get-object-data 0 12)
            (set-goal 20 23) (set-goal 21 11)
            (up-target-point 20 action-gather -1 -1)
            (up-full-reset-search) (fe-filter-garrisoned c: 2)
            (up-find-local c: villager c: 1)
            (up-target-point 0 action-ungarrison -1 -1)
            (up-full-reset-search) (up-add-object-by-id 1 g: 12)
            (set-goal 20 -1) (set-goal 21 -1)
            (up-target-point 20 action-gather -1 -1)""", approx=True, parallel=True)
        people = [w.spawn(1, "villager", (8.5, y)) for y in (6.5, 8.5)]
        w.step({1: [Order(i, "board", tc) for i in people]})
        w.advance(until=14)
        self.assertEqual(w.units[tc].capacity_used, 2)
        orders = ai(w.observe(1))
        self.assertEqual([o.verb for o in orders], ["unload", "move", "rally"])
        self.assertEqual(orders[1], Order(orders[0].target, "move", point=(23, 11)))
        self.assertEqual(orders[2], Order(tc, "rally"))
        self.assertIn(orders[0].target, people)
        self.assertFalse(ai.blocked)
        self.assertEqual(w.issue({1: orders}), ((1, tc, ""), (1, orders[0].target, ""), (1, tc, "")))
        self.assertEqual(w.units[tc].capacity_used, 1)
        self.assertFalse(w.units[orders[0].target].inside)
        self.assertNotIn(tc, w.systems.construction._rally)

    def test_rally_does_not_block_training_and_duplicate_settings_still_conflict(self):
        w, tc, ai = self.scene("""
            (set-goal 11 23) (set-goal 12 11)
            (up-target-point 11 action-gather -1 -1)
            (up-target-point 0 action-train c: villager)""", parallel=True)
        orders = ai(w.observe(1))
        self.assertEqual(orders, (Order(tc, "train", item="villager"),
                                  Order(tc, "rally", point=(23, 11))))
        self.assertEqual(w.issue({1: orders}), ((1, tc, ""), (1, tc, "")))
        w.step()
        duplicates = w.issue({1: [Order(tc, "rally"), Order(tc, "rally"), Order(tc, "idle"),
                                  Order(tc, "train", item="villager")]})
        self.assertEqual([reason for _, _, reason in duplicates], ["conflict"]*4)
        w.advance(until=27*w.hz)
        v = next(u for u in w.observe(1).own if u.kind == "villager")
        self.assertEqual(v.order.point, (23., 11.))

    def test_rejected_rally_does_not_block_an_independent_building_order(self):
        w, tc, _ = self.scene("(do-nothing)", parallel=True)
        result = w.issue({1: [Order(tc, "rally", point=(88, 88)), Order(tc, "train", item="villager")]})
        self.assertEqual(result, ((1, tc, "invalid_destination"), (1, tc, "")))
        self.assertEqual(len(w.units[tc].queue), 1)
        self.assertNotIn(tc, w.systems.construction._rally)
        w2, other, _ = self.scene("(do-nothing)", system=False)
        result = w2.issue({1: [Order(other, "rally"), Order(other, "train", item="villager")]})
        self.assertEqual([reason for _, _, reason in result], ["conflict"]*2)

    def test_repeated_passenger_id_cannot_release_a_neighbor(self):
        w, tc, ai = self.scene("""
            (up-full-reset-search) (fe-filter-garrisoned c: 2)
            (up-find-local c: villager c: 1)
            (up-set-target-object 1 c: 0) (up-get-object-data 0 51)
            (up-add-object-by-id 1 g: 51)
            (up-target-point 0 action-ungarrison -1 -1)""", parallel=True)
        people = [w.spawn(1, "villager", (8.5, y)) for y in (6.5, 8.5)]
        w.step({1: [Order(i, "board", tc) for i in people]})
        w.advance(until=14)
        orders = ai(w.observe(1))
        self.assertEqual(len(orders), 1)
        self.assertIn(orders[0].target, people)
        self.assertEqual(w.issue({1: orders}), ((1, tc, ""),))
        self.assertEqual(w.units[tc].capacity_used, 1)

    def test_temporary_wood_rally_works_only_after_a_successful_exit(self):
        for block in (False, True):
            w, tc, ai = self.scene("""
                (up-find-resource c: wood c: 1)
                (up-target-objects 0 action-gather -1 -1)
                (up-full-reset-search) (fe-filter-garrisoned c: 2)
                (up-find-local c: villager c: 1)
                (up-target-point 0 action-ungarrison -1 -1)
                (up-full-reset-search) (up-find-local c: town-center c: 1)
                (set-goal 20 -1) (set-goal 21 -1)
                (up-target-point 20 action-gather -1 -1)""", approx=True, parallel=True)
            w.resource("wood", (10.5, 9.5), 140)
            ids = [w.spawn(1, "villager", (8.5, y)) for y in (6.5, 8.5)]
            w.step({1: [Order(i, "board", tc) for i in ids]})
            w.advance(until=14)
            orders = ai(w.observe(1))
            self.assertEqual([o.verb for o in orders], ["unload", "gather", "rally"])
            self.assertIn("order:passenger-rally-task", ai.state.approximations)
            uid = orders[0].target
            self.assertIn(uid, ids)
            self.assertEqual(orders[1], Order(uid, "gather", -1))
            self.assertFalse(ai.assisted)
            self.assertEqual(orders[2], Order(tc, "rally"))
            if block:
                orders += (Order(tc, "idle"),)
            why = [reason for _, _, reason in w.issue({1: orders})]
            self.assertEqual(why, ["conflict", "unavailable", "", "conflict"] if block else [""]*3)
            self.assertEqual(w.units[tc].capacity_used, 2 if block else 1)
            w.advance(until=180)
            self.assertEqual(bool(w.players[1].totals.get("delivered", [0, 0])[1]), not block)
            self.assertNotIn(tc, w.systems.construction._rally)

    def field_scene(self, *, split=True, passengers=1, second=False):
        w, tc, ai = self.scene("""
            (set-strategic-number sn-food-gatherer-percentage 100)
            (set-strategic-number sn-focus-player-number my-player-number)
            (up-find-remote c: farm c: 1)
            (up-target-objects 0 action-gather -1 -1)
            (up-full-reset-search) (fe-filter-garrisoned c: 2)
            (up-find-local c: villager c: 1)
            (up-target-point 0 action-ungarrison -1 -1)""", approx=True, parallel=split, assist=True)
        farm = w.spawn(1, "farm", (11, 7))
        if second:
            w.spawn(1, "farm", (11, 12))
        inside = [w.spawn(1, "villager", (8.5, 6.5 + i * 2)) for i in range(passengers)]
        other = w.spawn(1, "villager", (9.5, 8.5))
        w.step({1: [Order(i, "board", tc) for i in inside]})
        w.advance(until=14)
        self.assertEqual(w.units[tc].capacity_used, passengers)
        view = w.observe(1)
        supply = next(u.resource_id for u in view.own if u.id == farm)
        self.assertNotEqual(supply, w.units[farm].resource_id)
        return w, tc, ai, inside, other, supply

    def test_pending_exit_reserves_a_single_worker_field_before_helper_allocation(self):
        for count in (1, 2):
            for second in (False, True):
                with self.subTest(passengers=count, second=second):
                    w, tc, ai, inside, other, supply = self.field_scene(passengers=count, second=second)
                    orders = ai(w.observe(1))
                    passenger = orders[1].actor
                    self.assertIn(passenger, inside)
                    self.assertEqual(orders[0], Order(tc, "unload", passenger if count > 1 else 0))
                    self.assertEqual(orders[1], Order(passenger, "gather", supply))
                    self.assertEqual(orders[-1], Order(tc, "rally", point=(11, 7)))
                    claims = [o for o in orders if o.verb == "gather"]
                    self.assertEqual(len(claims), 1 + int(second))
                    self.assertEqual(len(set(o.target for o in claims)), len(claims))
                    self.assertEqual(set(ai.assisted), {other} if second else set())
                    rows = w.issue({1: orders})
                    self.assertEqual([r[2] for r in rows], [""] * len(orders))
                    ai.acknowledge(w.tick, rows)
                    self.assertFalse(w.units[passenger].inside)
                    self.assertEqual(w.units[tc].capacity_used, count - 1)
                    self.assertEqual(w.units[other].order.verb, "gather" if second else "idle")
                    w.advance(until=130)
                    credited = {e["actor"] for e in w.events if e["event"] == "delivery"
                                and e["resource"] == "food" and e["amount"] > 0}
                    self.assertEqual(credited, {passenger, other} if second else {passenger})
                    self.assertEqual(w.counts["rejected"], 0)

    def test_unsplit_rally_and_failed_exit_leave_no_phantom_claim(self):
        w, tc, ai, inside, other, supply = self.field_scene(split=False)
        orders = ai(w.observe(1))
        self.assertEqual(orders, (Order(tc, "rally", point=(11, 7)), Order(other, "gather", supply)))
        self.assertTrue(all(not r[2] for r in w.issue({1: orders})))
        self.assertEqual(w.units[inside[0]].inside, tc)

        w, tc, ai, inside, other, supply = self.field_scene()
        orders = ai(w.observe(1))
        # A conflicting order prevents the release. The world still reports
        # both failures. A fresh scan can assign the field to the outside worker.
        rows = w.issue({1: orders + (Order(tc, "idle"),)})
        self.assertEqual([r[2] for r in rows], ["conflict", "unavailable", "", "conflict"])
        self.assertEqual(w.units[inside[0]].inside, tc)
        ai.acknowledge(w.tick, rows[:len(orders)])
        w.step()
        self.assertEqual(ai(w.observe(1)), (Order(other, "gather", supply),))

    def test_a_field_claim_from_inside_requires_a_prior_matching_unload(self):
        w, tc, ai, inside, other, supply = self.field_scene(passengers=2)
        x, y = inside
        claim = Order(x, "gather", supply)
        release = Order(tc, "unload", x)
        for planned in ((claim,), (claim, release), (Order(tc, "unload", y), claim),
                        (Order(tc, "rally", point=(11, 7)), claim)):
            with self.subTest(planned=planned):
                bank = Scan(ai, w.observe(1)).frame
                bank.sn["sn-food-gatherer-percentage"] = 100
                bank.sent.update((o.actor, o) for o in planned)
                bank.gather_unassigned()
                self.assertEqual(bank.sent[other], Order(other, "gather", supply))
                self.assertEqual(bank.slots[supply], 1)

    def test_split_setting_is_explicit_and_has_stable_default_state(self):
        from sim.construction import Construction

        with self.assertRaisesRegex(ValueError, "independent_rally"):
            Construction({"independent_rally": 1})
        self.assertEqual(Construction({}).state(), Construction({"independent_rally": False}).state())
        self.assertNotEqual(Construction({}).state(), Construction({"independent_rally": True}).state())
        w, tc, ai = self.scene("""
            (set-goal 11 23) (set-goal 12 11)
            (up-target-point 11 action-gather -1 -1)
            (up-target-point 0 action-train c: villager)""")
        self.assertEqual(ai(w.observe(1)), (Order(tc, "rally", point=(23, 11)),))
        self.assertTrue(ai.blocked)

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
