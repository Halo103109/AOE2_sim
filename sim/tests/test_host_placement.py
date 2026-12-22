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
