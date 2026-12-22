"""Separate economic eligibility, survey, construction, and payment."""
from copy import deepcopy
from math import dist
from unittest import TestCase

from sim import Grid, Slot, Order, World
from sim.economy import audit
from sim.per import Seat
from sim.per.host_controller import HostController
from sim.per.language import ScriptError
from sim.tests.test_host_vm import script


VISIT = """
(defrule (true) =>
  (set-goal 43 22) (set-goal 44 14)
  (up-build-line 43 43 c: house)
  (disable-self))
(defrule (up-pending-objects c: house == 1) => (set-goal 70 1))
"""


class PlacementTests(TestCase):
    def start(self, body, *, worker=True, approximate=False, stock=(200, 100, 0, 0)):
        g = Grid.plain(49, 35)
        w = World(g, [Slot(1, stock=stock), Slot(2)], hz=2,
                  systems={"construction": {}}, limit_s=100)
        seat = Seat(1, g.rows, {1: (6, 9), 2: (40, 23)})
        w.spawn(1, "town_center", (6, 9))
        w.spawn(2, "town_center", (40, 23))
        uid = w.spawn(1, "villager", (10.5, 9.5)) if worker else None
        ai = HostController(script(body), seat, rules=w.rules, auto_gather=True,
                            allow_approximate=approximate)
        self.addCleanup(audit, w)
        return w, ai, uid

    def test_control_and_point_are_different_references(self):
        for mode in ("place-control", "place-point"):
            w, ai, uid = self.start("""
              (defrule (true) =>
                (set-strategic-number sn-placement-zone-size 0)
                (set-goal 42 12) (set-goal 43 12) (up-set-target-point 42)
                (set-goal 14 5)
                (up-set-placement-data my-player-number -1 g: 14)
                (set-goal 14 0)
                (up-build """+mode+""" 0 c: house) (disable-self))
            """, approximate=True)
            orders = ai(w.observe(1))
            self.assertEqual(len(orders), 1)
            point = (10, 11) if mode == "place-control" else (12, 12)
            self.assertEqual(orders[0], Order(uid, "build", point=point, item="house"))
            self.assertEqual(w.issue({1: orders}), ((1, uid, ""),))
            self.assertEqual(w.observe(1).stock[1], 75)

    def test_control_uses_focus_building_or_town_fallback(self):
        for camp in (False, True):
            w, ai, uid = self.start("""
              (defrule (true) =>
                (set-strategic-number sn-placement-zone-size 7)
                (up-set-placement-data my-player-number 562 c: 2)
                (up-build place-control 0 c: house) (disable-self))
            """, approximate=True)
            if camp:
                w.spawn(1, "lumber_camp", (13, 12))
            orders = ai(w.observe(1))
            self.assertEqual(len(orders), 1)
            self.assertEqual(orders[0].actor, uid)
            if camp:
                self.assertEqual(orders[0].verb, "move")
                self.assertEqual(w.issue({1: orders}), ((1, uid, ""),))
                w.advance(until=w.hz)
                self.assertEqual(w.observe(1).stock[1], 100)
                orders = ai(w.observe(1))
            self.assertEqual(orders[0].verb, "build")
            self.assertLess(dist(orders[0].point, (13, 12) if camp else (6, 9)), 5)
            self.assertEqual(w.issue({1: orders}), ((1, uid, ""),))

    def test_forward_does_not_know_an_unseen_base_or_reference_an_enemy_as_ally(self):
        for setup, mode in (("", "place-forward"),
                            ("(up-set-placement-data 2 -1 c: -6)", "place-control")):
            w, ai, _ = self.start("(defrule (true) => "+setup+" (up-build "+mode+
                                  " 0 c: house))", approximate=True)
            self.assertFalse(w.observe(1).visible)
            self.assertEqual(ai(w.observe(1)), ())
            self.assertEqual(ai.blocked, (("build", "house", "no_managed_site"),))
            self.assertEqual(ai.state.memory["remaining"], w.observe(1).stock)

    def test_clear_failed_requests_without_releasing_existing_orders(self):
        w, ai, _ = self.start("""
          (defrule (true) =>
            (set-strategic-number sn-placement-zone-size 0)
            (set-goal 42 6) (set-goal 43 9) (up-set-target-point 42)
            (up-build place-point 0 c: house) (disable-self))
          (defrule (game-time >= 1) =>
            (set-goal 31 70)
            (up-reset-placement g: 31) (disable-self))
        """, approximate=True)
        self.assertEqual(ai(w.observe(1)), ())
        self.assertIn("house", ai.state.memory["zone_failures"])
        w.advance(until=w.hz)
        self.assertEqual(ai(w.observe(1)), ())
        self.assertNotIn("house", ai.state.memory["zone_failures"])

    def test_strict_declaration_future_foundation_and_unique_replacement(self):
        w, ai, uid = self.start("""(defrule (true) =>
          (up-assign-builders c: house c: 1) (disable-self))""")
        self.assertEqual(ai(w.observe(1)), ())
        self.assertNotIn("manager:up-assign-builders", ai.state.approximations)
        w.step()
        site = w.spawn(1, "house", (11, 14), foundation=True)
        orders = ai(w.observe(1))
        self.assertEqual(orders, (Order(uid, "finish", site),))
        w.step({1: orders})
        self.assertFalse(ai(w.observe(1)))
        w.step({1: [Order(uid, "idle")]})
        again = ai(w.observe(1))
        self.assertEqual(again, orders)
        w.step({1: again})
        w.advance(until=99)
        self.assertTrue(next(u for u in w.observe(1).own if u.id == site).finished)
        self.assertFalse(ai.state.approximations)

    def test_zero_setting_differs_from_disabling_and_ties_stay_explicit(self):
        for amount in (0, 1, -1):
            w, ai, uid = self.start(
                f"(defrule (true) => (up-assign-builders c: house c: {amount}) (disable-self))")
            self.assertEqual(ai(w.observe(1)), ())
            w.spawn(1, "house", (11, 14), foundation=True)
            w.spawn(1, "villager", (13.5, 13.5))
            w.step()
            if amount < 0:
                self.assertFalse(ai(w.observe(1)))
            else:
                with self.assertRaisesRegex(ScriptError, "manager:up-assign-builders"):
                    ai(w.observe(1))
                self.assertEqual(ai.last_view.tick, 0)

    def test_supported_setting_does_not_require_native_tie_break_until_needed(self):
        w, ai, uid = self.start("""(defrule (true) =>
            (up-assign-builders c: 621 c: 2)
            (up-assign-builders c: house c: 1) (disable-self))""")
        order = Order(uid, "finish", w.spawn(1, "house", (11, 14), foundation=True))
        second = w.spawn(1, "villager", (13.5, 13.5))
        w.step({1: [order]})
        self.assertTrue(all(o.verb != "finish" for o in ai(w.observe(1))))
        w.step()
        center = w.spawn(1, "town_center", (19, 18), foundation=True)
        self.assertIn(Order(second, "finish", center), ai(w.observe(1)))

    def test_builder_quota_is_shared_and_survives_a_scan(self):
        w, ai, uid = self.start("""
            (defrule (true) =>
              (set-goal 1 2) (up-assign-builders c: house g: 1) (disable-self))
        """, approximate=True)
        first = w.spawn(1, "house", (11, 14), foundation=True)
        second = w.spawn(1, "house", (7, 14), foundation=True)
        w.spawn(1, "villager", (10.5, 12.5))
        w.spawn(1, "villager", (9.5, 12.5))
        w.spawn(1, "villager", (8.5, 12.5))
        start = w.observe(1).stock
        orders = ai(w.observe(1))
        helpers = [o for o in orders if o.verb == "finish"]
        self.assertEqual(len(helpers), 2)
        self.assertEqual({o.actor for o in helpers}, ai.builder_orders)
        self.assertEqual({o.target for o in helpers}, {first, second})
        self.assertFalse(any(r for _, _, r in w.issue({1: orders})))
        w.advance(until=w.hz)
        self.assertFalse(any(o.verb == "finish" for o in ai(w.observe(1))))
        w.issue({1: [Order(helpers[0].actor, "idle")]})
        w.advance(until=2*w.hz)
        self.assertEqual(len([o for o in ai(w.observe(1)) if o.verb == "finish"]), 1)
        self.assertEqual(w.observe(1).stock, start)

    def test_builder_disable_and_town_center_special_id(self):
        for code, quota, count in ((621, 1, 1), (109, 1, 0), (621, -1, 0), (621, 0, 1)):
            w, ai, uid = self.start(
                f"(defrule (true) => (up-assign-builders c: {code} c: {quota}))",
                approximate=True)
            tc = w.spawn(1, "town_center", (14, 14), foundation=True)
            helpers = [o for o in ai(w.observe(1)) if o.verb == "finish"]
            self.assertEqual(helpers, [Order(uid, "finish", tc)]*count)

    def test_manual_assignment_and_new_foundation_do_not_double_spend_a_worker(self):
        w, ai, uid = self.start("""
             (defrule (true) => (up-assign-builders c: house c: 3)
               (set-goal 2 13) (set-goal 3 10) (up-build-line 2 2 c: house))
        """, approximate=True)
        w.spawn(1, "house", (11, 14), foundation=True)
        orders = ai(w.observe(1))
        self.assertEqual(orders, (Order(uid, "build", point=(13, 10), item="house"),))
        self.assertFalse(ai.builder_orders)

    def test_forward_only_uses_scouted_destinations(self):
        w, ai, uid = self.start("(defrule (true) => (build-forward house))", approximate=True)
        self.assertFalse(ai(w.observe(1)))
        self.assertEqual(ai.blocked[-1][-1], "no_managed_site")
        w.spawn(1, "scout", (36.5, 23.5))
        w.step()
        orders = ai(w.observe(1))
        self.assertEqual(len(orders), 1)
        self.assertEqual((orders[0].actor, orders[0].verb), (uid, "move"))
        self.assertIn(uid, ai.site_orders)
        self.assertGreater(orders[0].point[0], 21)

    def test_zone_avoids_visible_hostile_fire_only(self):
        for enemy in (False, True):
            w, ai, _ = self.start("""
              (defrule (true) =>
                (set-strategic-number sn-placement-zone-size 0)
                (set-goal 42 12) (set-goal 43 12) (up-set-target-point 42)
                (up-build place-point 0 c: house))
            """, approximate=True)
            if enemy:
                w.spawn(2, "tower", (14, 10))
            self.assertEqual(bool(ai(w.observe(1))), not enemy)

    def test_economic_fact_does_not_require_builder_but_an_order_does(self):
        w, ai, _ = self.start("""
          (defrule (can-build house) =>
            (set-goal 45 13) (set-goal 46 9) (set-goal 71 1))
          (defrule (up-can-build-line 0 45 c: house) => (set-goal 72 2))
          (defrule (true) => (set-goal 45 6))
          (defrule (up-can-build-line 0 45 c: house) => (set-goal 73 3))
          (defrule (true) => (build house))""", worker=False)
        self.assertFalse(ai(w.observe(1)))
        self.assertEqual((ai.goals[71], ai.goals[72], ai.goals.get(73, 0)), (1, 2, 0))
        self.assertEqual(ai.blocked, (("build", "house", "no_available_builder"),))
        self.assertEqual(w.observe(1).stock[1], 100)

    def test_distant_order_holds_budget_and_builds_exactly_once(self):
        w, ai, uid = self.start(VISIT + """
            (defrule (can-afford-building house) => (set-goal 75 1))""",
                               approximate=True, stock=(0, 25, 0, 0))
        first = ai(w.observe(1))
        self.assertEqual(first[0].verb, "move")
        self.assertIn(uid, ai.site_orders)
        self.assertEqual(ai.goals[70], 1)
        self.assertEqual(ai.goals.get(75, 0), 0)
        self.assertEqual(ai.state.memory["remaining"][1], 25)
        self.assertEqual(w.observe(1).stock[1], 25)
        self.assertNotIn((int(first[0].point[0]), int(first[0].point[1])),
                         w.grid.footprint((22, 14), 2))
        w.step({1: first})
        fork = deepcopy(ai)
        commands = []
        for _ in range(95):
            view = w.observe(1)
            orders = ai(view)
            self.assertEqual(orders, fork(view))
            if orders:
                commands.extend(orders)
                self.assertEqual(orders, (Order(uid, "build", point=(22., 14.), item="house"),))
                self.assertLessEqual(dist(w.units[uid].pos, (22, 14)), w.spec(w.units[uid]).sight)
                self.assertEqual(view.stock[1], 25)
            w.step({1: orders})
        self.assertEqual(len(commands), 1)
        self.assertNotIn("approaches", ai.state.memory)
        self.assertEqual(w.observe(1).stock[1], 0)
        self.assertEqual(sum(u.kind == "house" and u.finished for u in w.observe(1).own), 1)

    def test_visible_obstacle_and_reassignment_release_request(self):
        for event in ("occupied", "retasked"):
            w, ai, uid = self.start(VISIT, approximate=True)
            w.step({1: ai(w.observe(1))})
            if event == "occupied":
                # A hidden enemy foundation must not be detected remotely.
                w.spawn(2, "house", (22, 14))
                self.assertFalse(w.observe(1).visible)
                w.step()
                self.assertFalse(ai(w.observe(1)))
                self.assertIn(uid, ai.state.memory["approaches"])
                w.advance(until=24)
                reason = "site_obstructed"
            else:
                w.step({1: [Order(uid, "move", point=(12., 25.))]})
                reason = "builder_reassigned"
            self.assertFalse(ai(w.observe(1)))
            self.assertNotIn("approaches", ai.state.memory)
            self.assertIn(("build", "house", reason), ai.blocked)
            self.assertEqual(w.observe(1).stock[1], 100)

    def test_builder_retains_carried_food_and_no_duplicate_income(self):
        w, ai, uid = self.start("""
          (defrule (true) =>
            (set-goal 43 12) (set-goal 44 12)
            (up-build-line 43 43 c: house) (disable-self))""")
        w.resource("food", (10.5, 10.5), 100)
        w.step({1: [Order(uid, "gather", -1)]})
        w.advance(until=10)
        carried = w.units[uid].cargo
        self.assertGreater(carried, 0)
        orders = ai(w.observe(1))
        self.assertEqual(orders, (Order(uid, "build", point=(12., 12.), item="house"),))
        w.step({1: orders})
        w.advance(until=90)
        self.assertEqual(w.units[uid].cargo, carried)
        self.assertEqual(w.observe(1).stock[:2], (200, 75))
        self.assertTrue(any(u.finished and u.kind == "house" for u in w.observe(1).own))

    def test_refusals_are_attributed_to_the_actual_constraint(self):
        cases = [("(train villager)", (0, 100, 0, 0), 10, "insufficient_resources"),
                 ("(train villager)", (200, 100, 0, 0), 1, "population_cap"),
                 ("(research 101)", (500, 100, 0, 0), 10, "missing_prerequisite"),
                 ("(train villager) (train villager)", (200, 100, 0, 0), 10, "producer_already_reserved")]
        for commands, stock, cap, error in cases:
            with self.subTest(error=error):
                grid = Grid.plain(41, 31)
                w = World(grid, [Slot(1, stock=stock, cap=cap), Slot(2)])
                w.spawn(1, "town_center", (6, 8))
                w.spawn(1, "villager", (10.5, 8.5))
                seat = Seat(1, grid.rows, {1: (6, 8), 2: (35, 26)}, cap=cap)
                ai = HostController(script("(defrule (true) => " + commands + ")"), seat, rules=w.rules)
                ai(w.observe(1))
                self.assertEqual(ai.blocked[-1][2], error)

    def test_tech_text_and_gold_market_probe_are_explicit_approximations(self):
        w, ai, _ = self.start("""
          (defrule (true) =>
            (set-goal 80 22) (up-store-tech-name g: 80))
          (defrule (can-buy-commodity gold) => (set-goal 56 1))""", approximate=True)
        self.assertFalse(ai(w.observe(1)))
        self.assertEqual(ai.state.memory["text"], "loom")
        self.assertFalse(ai.goals.get(56))
        self.assertIn("market:gold-commodity-probe", ai.state.approximations)
        w, ai, _ = self.start("(defrule (true) => (buy-commodity gold))", approximate=True)
        with self.assertRaisesRegex(ScriptError, "invalid commodity"):
            ai(w.observe(1))

    def test_strict_mode_rejects_assumed_worker_scheduling(self):
        w, ai, _ = self.start(VISIT)
        with self.assertRaisesRegex(ScriptError, "approach-building"):
            ai(w.observe(1))
        self.assertFalse(ai.state.memory)
        self.assertEqual(w.observe(1).stock[1], 100)
