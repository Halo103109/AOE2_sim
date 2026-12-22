from copy import deepcopy
from math import dist
from unittest import TestCase

from sim import Grid, Order, Slot, World
from sim.economy import audit
from sim.per import Seat
from sim.per.host_controller import HostController
from sim.per.language import ScriptError
from sim.tests.test_host_vm import script


class ScoutTests(TestCase):
    def scene(self, actions, *, extra="", approximate=True, far=(33, 21), coast=True):
        g = Grid.plain(42, 37, water_y=26 if coast else None)
        seat = Seat(1, g.rows, {1: (8, 10), 2: far}, cap=20)
        w = World(g, [Slot(1), Slot(2)], limit_s=60)
        w.spawn(1, "town_center", (8, 10))
        w.spawn(2, "town_center", far)
        self.worker = w.spawn(1, "villager", (12.5, 9.5))
        src = "(defrule (true) => " + actions + " (disable-self))" + extra
        ai = HostController(script(src), seat, rules=w.rules, allow_approximate=approximate, seed=1)
        self.addCleanup(audit, w)
        return ai, w

    def issue(self, w, orders, end):
        receipts = w.issue({1: orders})
        self.assertFalse(any(reason for _, _, reason in receipts), receipts)
        w.advance(until=end)

    def test_retreat_uses_public_home_and_ignores_explorers_workers_and_boats(self):
        ai, w = self.scene("(up-send-scout 101 0) (up-retreat-now)", extra="""
            (defrule (game-time >= 1) =>
                (up-reset-scouts) (up-retreat-now) (disable-self))""")
        army = w.spawn(1, "archer", (23.5, 13.5))
        scout = w.spawn(1, "scout", (30.5, 8.5))
        w.spawn(1, "archer", (12.5, 11.5))
        w.spawn(1, "villager", (21.5, 12.5))
        w.spawn(1, "galley", (22.5, 32.5))
        orders = ai(w.observe(1))
        self.assertEqual(ai.retreat_orders, {army})
        self.assertEqual(ai.scout_orders, {scout})
        self.assertEqual({o.actor for o in orders}, {scout, army})
        self.assertLessEqual(dist(next(o.point for o in orders if o.actor == army), (8, 10)), 6)
        self.issue(w, orders, w.hz)
        again = ai(w.observe(1))
        self.assertFalse(ai.scout_orders)
        self.assertIn(scout, ai.retreat_orders)
        self.assertEqual([o.verb for o in again if o.actor == scout], ["move"])
        self.assertNotIn(scout, ai.state.memory.get("scout_moves", {}))
        self.issue(w, again, 30*w.hz)
        for uid in (scout, army):
            self.assertLessEqual(dist(w.units[uid].pos, (8, 10)), 6)

    def test_only_requested_troops_retreat_to_the_named_object(self):
        ai, w = self.scene("(up-retreat-to town-center c: scout-cavalry-line)")
        far = w.spawn(1, "scout", (22.5, 8.5))
        near = w.spawn(1, "scout", (12.5, 10.5))
        other = w.spawn(1, "knight", (23.5, 10.5))
        orders = ai(w.observe(1))
        self.assertEqual(ai.retreat_orders, {far})
        self.assertNotIn(near, ai.retreat_orders)
        self.assertNotIn(other, ai.retreat_orders)
        self.issue(w, orders, 25*w.hz)
        self.assertLessEqual(dist(w.units[far].pos, (8, 10)), 6)

    def test_retreat_to_a_mobile_anchor_does_not_require_a_building_footprint(self):
        ai, w = self.scene("(up-retreat-to villager c: knight)")
        knight = w.spawn(1, "knight", (22.5, 8.5))
        orders = ai(w.observe(1))
        self.assertEqual(ai.retreat_orders, {knight})
        self.issue(w, orders, 25*w.hz)
        self.assertLessEqual(dist(w.units[knight].pos, w.units[self.worker].pos), 6)

    def test_retreat_fails_closed_in_strict_mode(self):
        ai, w = self.scene("(up-retreat-now)", approximate=False)
        with self.assertRaisesRegex(ScriptError, "retreat-land"):
            ai(w.observe(1))

    def test_prefer_scout_observe_task_then_stop_only_land(self):
        ai, w = self.scene("""
            (up-send-scout group-type-land-explore scout-opposite)
            (up-send-scout group-type-water-explore scout-border)""", extra="""
            (defrule (game-time >= 1) =>
              (up-full-reset-search) (up-find-local c: 448 c: 1)
              (up-set-target-object 1 c: 0)
              (up-get-object-data 5 81) (up-get-object-data 6 82)
              (up-reset-scouts) (disable-self))""")
        archer = w.spawn(1, "archer", (10.5, 12.5))
        scout = w.spawn(1, "scout", (11.5, 9.5))
        boat = w.spawn(1, "galley", (12.5, 32.5))
        orders = ai(w.observe(1))
        self.assertEqual([o.actor for o in orders], [scout, boat])
        self.assertEqual(ai.scout_orders, {scout, boat})
        self.assertTrue(all(o.verb == "move" for o in orders))
        self.assertLess(orders[0].point[1], 26)
        self.assertGreater(orders[1].point[1], 26)
        self.issue(w, (*orders, Order(archer, "move", point=(30.5, 10.5))), w.hz)
        self.assertGreater(dist(w.units[scout].pos, (11.5, 9.5)), 0)
        self.assertLess(w.units[boat].x, 12.5)
        halt = ai(w.observe(1))
        self.assertEqual((ai.goals[81], ai.goals[82]), (605, 705))
        self.assertEqual(halt, (Order(scout, "idle"),))
        self.issue(w, halt, 2*w.hz)
        self.assertEqual(w.units[scout].order.verb, "idle")
        self.assertEqual(w.units[archer].order.verb, "move")
        self.assertEqual(w.units[boat].order.verb, "move")
        self.assertEqual(set(ai.state.memory["explorers"]), {boat})

    def test_reset_does_not_cancel_new_direct_order(self):
        ai, w = self.scene("(up-send-scout 101 0)", extra="""
              (defrule (game-time >= 2) => (up-reset-scouts))""")
        scout = w.spawn(1, "scout", (11.5, 9.5))
        self.issue(w, ai(w.observe(1)), w.hz)
        self.issue(w, (Order(scout, "move", point=(1.5, 15.5)),), 2*w.hz)
        self.assertEqual(ai(w.observe(1)), ())
        self.assertEqual(ai.state.memory["explorers"], {})

    def test_scout_enemy_respects_fog_and_remembered_target(self):
        results = []
        for far in ((33, 21), (30, 14)):
            ai, w = self.scene("(set-strategic-number sn-target-player-number 2)"
                               "(up-send-scout 101 scout-enemy)", far=far, coast=False)
            w.spawn(1, "scout", (11.5, 9.5))
            view = w.observe(1)
            self.assertFalse(view.visible)
            results.append(ai(view)[0].point)
        self.assertEqual(results, [(33.5, 26.5)]*2)
        ai, w = self.scene("(set-strategic-number sn-target-player-number 2)"
                           "(up-send-scout 101 3)", coast=False)
        w.spawn(1, "scout", (11.5, 9.5))
        w.spawn(2, "house", (16, 10))
        view = w.observe(1)
        self.assertTrue(view.visible)
        twin = deepcopy(ai)
        orders = ai(view)
        self.assertEqual(twin(view), orders)
        self.assertLess(max(abs(a-b) for a, b in zip(orders[0].point, (16, 10))), 9)

    def test_no_soldier_no_hidden_helper_and_invalid_group(self):
        ai, w = self.scene("(up-send-scout 101 3) (up-send-scout 103 0)")
        self.assertEqual(ai(w.observe(1)), ())
        self.assertEqual([x[2] for x in ai.blocked], ["no_eligible_scout"]*2)
        ai, w = self.scene("(up-send-scout 101 2)", approximate=False)
        with self.assertRaisesRegex(ScriptError, "explicit-scout-task"):
            ai(w.observe(1))
        ai, w = self.scene("(up-send-scout 102 1)")
        with self.assertRaisesRegex(ScriptError, "invalid scout"):
            ai(w.observe(1))
        self.assertEqual(ai.state.passes, 0)

    def test_grouped_and_busy_units_are_protected(self):
        ai, w = self.scene("""
            (up-full-reset-search) (up-find-local c: 448 c: 1)
            (up-create-group 0 0 c: 4) (up-send-scout 101 0)""")
        w.spawn(1, "scout", (11.5, 9.5))
        archer = w.spawn(1, "archer", (12.5, 12.5))
        self.issue(w, (Order(archer, "move", point=(30.5, 11.5)),), w.hz)
        self.assertFalse(ai(w.observe(1)))
        self.assertEqual(ai.blocked[0][2], "no_eligible_scout")

    def test_handoff_applies_only_to_a_prior_direct_move_from_this_script(self):
        direct = """
          (up-full-reset-search) (up-find-local c: 448 c: 1)
          (set-goal 21 29) (set-goal 22 9)
          (up-target-point 21 action-move -1 -1)"""
        ai, w = self.scene(direct+" (up-send-scout 101 2)", extra="""
            (defrule (game-time >= 1) => (up-send-scout 101 2))""")
        scout = w.spawn(1, "scout", (11.5, 9.5))
        first = ai(w.observe(1))
        self.assertEqual(first, (Order(scout, "move", point=(29, 9)),))
        self.assertIn(("up-send-scout", "101", "no_eligible_scout"), ai.blocked)
        self.issue(w, first, w.hz)
        second = ai(w.observe(1))
        self.assertEqual(second, (Order(scout, "move", point=(.5, .5)),))
        self.assertEqual(ai.scout_orders, {scout})
        self.assertNotIn("scout_moves", ai.state.memory)

        ai, w = self.scene("(up-send-scout 101 2)")
        scout = w.spawn(1, "scout", (11.5, 9.5))
        self.issue(w, (Order(scout, "move", point=(29, 9)),), w.hz)
        self.assertFalse(ai(w.observe(1)))
        self.assertFalse(ai.scout_orders)

    def test_send_then_reset_in_one_pass(self):
        ai, w = self.scene("(up-send-scout 101 scout-flank) (up-reset-scouts)")
        w.spawn(1, "scout", (11.5, 9.5))
        self.assertEqual(ai(w.observe(1)), ())
        self.assertFalse(ai.scout_orders)
        self.assertFalse(ai.state.memory["explorers"])
