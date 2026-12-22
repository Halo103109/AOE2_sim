from copy import deepcopy
from unittest import TestCase

from sim import Grid, Order, Slot, World
from sim.economy import audit
from sim.per import Seat
from sim.per.host_controller import HostController
from sim.per.language import ScriptError
from sim.tests.test_host_vm import script


class IncomingTests(TestCase):
    def scene(self, distance=5.5, *, extra=None, actor="tower", target="archer"):
        grid = Grid.plain(43, 37)
        seat = Seat(1, grid.rows, {1: (8, 9), 2: (32, 30), 3: (8, 30)}, cap=40)
        w = World(grid, [Slot(1), Slot(2), Slot(3)], hz=2, limit_s=60,
                  systems=dict({"incoming": {}}, **(extra or {})))
        self.addCleanup(audit, w)
        for i, home in ((1, (8, 9)), (2, (32, 30)), (3, (8, 30))):
            w.spawn(i, "town_center", home)
        victim = w.spawn(1, target, (24-distance, 15.5))
        shooter = w.spawn(2, actor, (24, 15))
        enemy = next(u.id for u in w.observe(2).visible if u.kind == target)
        self.assertEqual(w.issue({2: [Order(shooter, "attack", target=enemy)]}), ((2, shooter, ""),))
        return seat, w, victim, shooter

    def test_launch_before_impact_and_timers_without_leaking_to_other_seats(self):
        seat, w, victim, _ = self.scene()
        ai = HostController(script("""
            (defrule (up-projectile-target projectile-watch-tower == class-archery)
                     (up-projectile-detected projectile-fortification < 1000)
                     (up-projectile-detected projectile-any >= 0)
              => (up-get-projectile-player 2 9) (up-modify-goal 10 c:+ 1))
            (defrule (up-projectile-detected projectile-castle >= 0) => (set-goal 20 1))
            (defrule (up-projectile-detected 2 >= 1000) => (set-goal 21 1))
        """), seat, rules=w.rules)
        before = w.units[victim].hp
        self.assertEqual(ai(w.observe(1)), ())
        self.assertFalse(ai.goals)
        w.step()
        self.assertEqual(w.units[victim].hp, before)
        self.assertEqual(w.observe(1).incoming, ((1, 2, "tower", "archer"),))
        for player in (2, 3):
            self.assertFalse(w.observe(player).incoming)
        ai(w.observe(1))
        self.assertEqual(ai.goals, {9: 2, 10: 0})
        branch = deepcopy(w)
        for _ in range(2):
            w.step()
            branch.step()
            ai(w.observe(1))
        self.assertEqual(ai.goals, {9: 2, 10: 1, 21: 1})
        self.assertEqual(w.checksum(), branch.checksum())
        self.assertFalse(ai.state.approximations)

    def test_unseen_tower_can_hit_but_not_reveal_itself(self):
        _, w, victim, _ = self.scene(8.5)
        hp = w.units[victim].hp
        self.assertFalse(w.observe(1).visible)
        w.advance(until=4)
        self.assertLess(w.units[victim].hp, hp)
        self.assertFalse(w.observe(1).incoming)
        self.assertFalse(w.observe(1).visible)

    def test_no_ranged_warning_for_melee(self):
        _, w, _, _ = self.scene(0.7, actor="scout")
        w.advance(until=3)
        self.assertFalse(w.observe(1).incoming)

    def test_volley_and_livestock_share_no_private_handles(self):
        seat, w, _, _ = self.scene(4.5, actor="castle", target="scout",
                                    extra={"harvest": {}, "livestock": {"capture_radius": 3, "speed": 1}})
        w.resource("food", (5.5, 9.5), 100, source="herd")
        w.step()
        view = w.observe(1)
        self.assertEqual(len(view.livestock), 1)
        self.assertEqual(view.incoming, ((1, 2, "castle", "scout"),))
        ai = HostController(script("""
          (defrule (up-projectile-target projectile-fortification == class-scout)
                   (up-projectile-target projectile-castle != class-archery)
            => (up-get-projectile-player projectile-any 1))
        """), seat, rules=w.rules)
        ai(view)
        self.assertEqual(ai.goals, {1: 2})

    def test_reject_unknown_categories_and_options(self):
        seat, w, _, _ = self.scene()
        ai = HostController(script("(defrule (up-projectile-detected 9 >= 0) => (do-nothing))"),
                            seat, rules=w.rules)
        with self.assertRaisesRegex(ScriptError, "projectile type"):
            ai(w.observe(1))
        with self.assertRaises(ValueError):
            World(Grid.plain(15, 15), [Slot(1)], systems={"incoming": {"all": True}})
