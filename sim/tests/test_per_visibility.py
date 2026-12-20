"""Exercise only public views, positive contact handles and asymmetric seats."""
from dataclasses import replace
import unittest

from sim import Grid, Order, Slot, World
from sim.per import Controller, Seat, parse


class VisibilityTests(unittest.TestCase):
    def world(self, hidden=False, *, observer=11):
        layout = Grid.plain(45, 24)
        starts = {3: (5, 10), 7: (39, 10), 15: (6, 18)}
        numbers = {1: 7, 2: 15, 3: 3}
        own = Seat(3, layout.rows, starts, numbers=numbers, teams={3: 9, 7: 2, 15: 9}, humans=(7, 15))
        w = World(layout, [Slot(3, 9), Slot(7, 2, age=3, stock=(0, 500, 0, 200)), Slot(15, 9)])
        actor = w.spawn(3, "knight", (observer, 10))
        if hidden:
            w.spawn(7, "knight", (40, 10))
            w.resource("food", (38, 10), 200)
        return w, own, actor

    def test_explicit_player_remap_allies_opponent_and_humans(self):
        w, own, _ = self.world()
        p = parse("""
         (defrule (player-number 3) (player-in-game 1) (stance-toward 2 ally)
            (players-stance 1 enemy) (not (player-computer 1)) (player-computer 3)
            (not (player-in-game 4)) (not (players-stance 4 enemy))
            => (set-strategic-number sn-target-player-number 1))
         (defrule (stance-toward target-player enemy)
            (player-number my-player-number) => (set-goal 78 1))
        """)
        a, b = Controller(p, own), Controller(p, own)
        a(w.observe(3))
        self.assertEqual(a.goals, {78: 1})
        self.assertFalse(b.goals)
        with self.assertRaises(ValueError):
            b(replace(w.observe(3), allies=(3,)))
        with self.assertRaises(ValueError):
            Seat(3, own.grid.rows, own.starts, numbers={1: 3, 2: 7, 3: 7})

    def test_public_elimination_changes_targets_without_revealing_remaining_units(self):
        grid = Grid.plain(48, 24)
        w = World(grid, [Slot(3), Slot(7), Slot(15)], victory="last_standing")
        rider = w.spawn(3, "knight", (5, 10))
        w.spawn(15, "villager", (44, 15))
        seat = Seat(3, grid.rows, {3: (5, 10), 7: (19, 10), 15: (41, 15)}, numbers={1: 7, 2: 15, 3: 3})
        ai = Controller(parse("""
          (defrule (player-in-game 1) => (set-strategic-number sn-target-player-number 1))
          (defrule (not (player-in-game 1)) (player-in-game 2)
             (players-unit-type-count 2 villager == 0) => (set-strategic-number sn-target-player-number 2))
          (defrule (true) => (attack-now))
        """), seat)
        self.assertEqual(ai(w.observe(3)), (Order(rider, "assault", point=(19, 10)),))
        w.step()
        self.assertEqual(w.observe(3).active_players, (3, 15))
        self.assertEqual(ai(w.observe(3)), (Order(rider, "assault", point=(41, 15)),))

    def test_hidden_prefix_and_resource_do_not_shift_contacts_or_commands(self):
        decisions = []
        script = parse("""
          (defrule (players-unit-type-count 1 villager == 1) (players-unit-type-count 1 knight == 0) =>
             (set-strategic-number sn-focus-player-number 1) (up-full-reset-search)
             (up-find-remote c: 904 c: 3) (up-find-local c: 38 c: 1)
             (up-get-search-state 70) (up-set-target-object 2 c: 0)
             (up-get-point 12 80))
          (defrule (up-point-explored 80 == 15) => (up-target-objects 1 0 -1 0))
        """)
        for hidden in (False, True):
            w, seat, rider = self.world(hidden)
            target = w.spawn(7, "villager", (14, 10))
            ai = Controller(script, seat)
            result = ai(w.observe(3))
            handle = w.contact_id(3, target)
            self.assertEqual(result, (Order(rider, "attack", handle),))
            self.assertNotEqual(target, handle)
            self.assertEqual([ai.goals[i] for i in range(70, 74)], [1, 1, 1, 1])
            self.assertEqual(w.issue({3: result}), ((3, rider, ""),))
            self.assertEqual(w.units[rider].order.target, target)
            decisions.append((result, ai.goals))
        self.assertEqual(decisions[0], decisions[1])

    def test_memory_does_not_supply_a_current_worker_or_an_order(self):
        w, seat, rider = self.world()
        w.spawn(7, "villager", (16, 10))
        ai = Controller(parse("""
          (defrule (true) => (set-strategic-number sn-focus-player-number 1)
            (up-full-reset-search) (up-find-remote c: 904 c: 3)
            (up-get-search-state 50) (up-set-target-object search-remote c: 0)
            (up-get-point position-object 60) (up-find-local c: 38 c: 1)
            (up-target-objects 1 0 -1 -1))
        """), seat)
        self.assertTrue(ai(w.observe(3)))
        w.advance({3: [Order(rider, "move", point=(2, 10))]}, until=12)
        v = w.observe(3)
        self.assertTrue(v.memory)
        self.assertFalse(v.visible)
        self.assertFalse(ai(v))
        self.assertEqual((ai.goals[52], ai.goals[60], ai.goals[61]), (0, -1, -1))
        self.assertIn(("up-target-objects", "", "no_current_target"), ai.blocked)

    def test_activity_filter_cannot_read_unobserved_job(self):
        w, seat, rider = self.world()
        target = w.spawn(7, "villager", (13.5, 10))
        w.spawn(7, "villager", (13.5, 11))
        site = Order(target, "build", item="town_center", point=(16, 10))
        self.assertFalse(w.issue({7: [site]})[0][2])
        ai = Controller(parse("""
          (defrule (true) => (set-strategic-number sn-focus-player-number 1)
             (up-full-reset-search) (up-find-local c: 38 c: 5)
             (up-find-remote c: 904 c: 10)
             (up-remove-objects 2 object-data-action != actionid-build)
             (up-get-search-state 85) (up-target-objects 0 action-default -1 0))
        """), seat)
        self.assertFalse(ai(w.observe(3)))
        w.step()
        self.assertEqual(ai(w.observe(3)), (Order(rider, "attack", w.contact_id(3, target)),))
        self.assertEqual((ai.goals[87], ai.goals[88]), (1, 2))

    def test_distance_sort_cap_and_eligible_actor_ownership(self):
        w, seat, rider = self.world()
        w.spawn(7, "villager", (16, 10))
        near = w.spawn(7, "villager", (13, 10))
        w.spawn(15, "villager", (12, 10))
        ai = Controller(parse("""
          (defrule (true) => (set-strategic-number sn-focus-player-number 1)
             (up-full-reset-search) (up-find-local c: knight c: 1)
             (up-set-target-object 1 c: 0) (up-get-point position-object 40)
             (up-set-target-point 40) (up-filter-distance c: -1 c: 6)
             (up-find-remote c: 904 c: 7) (up-clean-search 2 44 search-order-asc)
             (up-remove-objects 2 object-data-index > 0)
             (up-target-objects 0 0 -1 0) (up-target-point 40 2 -1 0))
        """), seat)
        self.assertEqual(ai(w.observe(3)), (Order(rider, "attack", w.contact_id(3, near)),))
        ally = Controller(parse("""
          (defrule (true) => (set-strategic-number sn-focus-player-number 2)
             (up-find-remote c: 904 c: 1) (up-find-local c: 38 c: 1)
             (up-target-objects 0 0 -1 0))
        """), seat)
        self.assertFalse(ally(w.observe(3)))
        self.assertTrue(ally.blocked)

    def test_cursor_resets_and_list_resets_are_different(self):
        w, seat, _ = self.world()
        w.spawn(3, "knight", (12, 10))
        ai = Controller(parse("""
          (defrule (true) => (up-full-reset-search)
            (up-find-local c: 38 c: 1) (up-reset-search 1 0 0 0)
            (up-find-local c: 38 c: 1) (up-get-search-state 44)
            (up-reset-search 0 1 0 0)
            (up-find-local c: 38 c: 8) (up-get-search-state 60))
        """), seat)
        ai(w.observe(3))
        self.assertEqual((ai.goals[44], ai.goals[45]), (2, 1))
        self.assertEqual((ai.goals[60], ai.goals[61]), (1, 1))

    def test_attack_uses_public_start_until_contact_then_current_handle(self):
        w, seat, rider = self.world(True)
        ai = Controller(parse("""
          (defrule (true) => (set-strategic-number sn-target-player-number 1)
             (set-strategic-number sn-minimum-attack-group-size 1) (attack-now))
        """), seat)
        self.assertEqual(ai(w.observe(3)), (Order(rider, "assault", point=seat.starts[7]),))
        w.step()
        target = w.spawn(7, "spearman", (13, 10))
        self.assertEqual(ai(w.observe(3)), (Order(rider, "attack", w.contact_id(3, target)),))
        blocked = Controller(parse("""
          (defrule (true) => (set-strategic-number sn-target-player-number 2) (attack-now))
        """), seat)
        self.assertFalse(blocked(w.observe(3)))

    def test_waypoints_follow_coordinates_without_raw_target_ids(self):
        w, seat, rider = self.world()
        ai = Controller(parse("""
           (defrule (true) => (up-get-point 9 60) (set-goal 70 35) (set-goal 71 10)
              (up-get-point-distance 60 70 72) (up-lerp-tiles 60 70 c: 12)
              (up-bound-point 80 60) (up-find-local c: knight c: 1) (up-target-point 80 2 -1 0))
        """), seat)
        self.assertEqual(ai(w.observe(3)), (Order(rider, "assault", point=(17, 10)),))
        self.assertEqual(ai.goals[72], 30)
