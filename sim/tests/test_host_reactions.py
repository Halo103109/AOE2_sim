"""Paired native reaction probes. Only small synthetic worlds and rules."""
from copy import deepcopy
from dataclasses import replace
from unittest import TestCase

from sim import Grid, Order, Slot, World
from sim.per import Seat
from sim.per.host_controller import HostController
from sim.per.host_restart import machine_digest
from sim.per.language import ScriptError
from sim.tests.test_host_vm import script


DODGE = "(set-difficulty-parameter ability-to-dodge-missiles 0)"
LATE = "(set-difficulty-parameter 1 100)"
KITE = "(set-difficulty-parameter ability-to-maintain-distance 0)"
PROFILE = {"posture": {}, "projectiles": {}, "incoming": {"threats": "damage", "reactions": True}}


class ReactionTests(TestCase):
    def scene(self, *, kind="archer", x=18.5, systems=PROFILE, grid=None):
        w = World(grid or Grid.plain(50, 30), [Slot(1), Slot(2)], hz=8, seed=7, systems=systems)
        w.spawn(1, "town_center", (4, 4))
        w.spawn(2, "town_center", (43, 24))
        a = w.spawn(1, kind, (14.5, 13.5))
        b = w.spawn(2, "archer", (x, 13.5))
        w.players[2].types["archer"] = replace(w.players[2].types["archer"], accuracy=1)
        return w, a, b

    def ai(self, w, body, *, approx=True, seed=0):
        source = script("(defrule (true) => " + body + " (disable-self))")
        return HostController(source, Seat(1, w.grid.rows, {1: (4, 4), 2: (43, 24)}),
                              rules=w.rules, allow_approximate=approx, seed=seed)

    def release(self, w):
        for _ in range(24):
            w.step()
            seat = w.observe(1)
            if seat.warnings:
                return seat
        self.fail("no observed incoming flight")

    def test_identical_flight_finishes_as_hit_or_miss(self):
        w, a, b = self.scene()
        view = self.release(w)
        self.assertEqual(view.warnings, ((w.tick, a, "archer", (18.5, 13.5)),))
        self.assertNotIn(a, {alert[1] for alert in w.observe(2).warnings})
        fast, slow = self.ai(w, DODGE), self.ai(w, LATE)
        other = w.fork()
        before = machine_digest(fast)
        dodge = fast(view)
        self.assertEqual(fast.reaction_orders, {a: "dodge"})
        self.assertEqual(dodge, (Order(a, "move", point=(14.5, 12.5)),))
        self.assertNotEqual(before, machine_digest(fast))
        self.assertEqual(fast(view), dodge)
        self.assertEqual(slow(view), ())
        self.assertEqual(slow.state.memory["difficulty"], {1: 100})
        self.assertEqual(w.checksum(), other.checksum())
        self.assertEqual(w.issue({1: dodge})[0][2], "")
        for _ in range(8):
            w.step()
            other.step()
        self.assertEqual(w.units[a].hp, view.own[-1].hp)
        self.assertLess(other.units[a].hp, w.units[a].hp)
        self.assertEqual((w.observe(1).warnings, other.observe(1).warnings), ((), ()))
        self.assertEqual(slow(self.release(other))[0].actor, a)
        self.assertEqual(slow.reaction_orders, {a: "dodge"})

    def test_no_implicit_support_rollback_and_typed_range(self):
        old, _, _ = self.scene(systems={"incoming": {"threats": "damage"}})
        self.assertFalse(hasattr(old.observe(1), "warnings"))
        with self.assertRaisesRegex(ScriptError, "manager:set-difficulty-parameter"):
            self.ai(old, DODGE, approx=False)(old.observe(1))
        for bad in ({"reactions": True}, {"threats": "damage", "reactions": 1},
                    {"threats": "release", "reactions": True}, PROFILE["incoming"]):
            with self.assertRaises(ValueError):
                self.scene(systems={"incoming": bad})
        w, _, _ = self.scene()
        for invalid in ("2 0", "0 101", "1 -1"):
            with self.assertRaisesRegex(ScriptError, "invalid difficulty"):
                self.ai(w, "(set-difficulty-parameter " + invalid + ")")(w.observe(1))
        strict = self.ai(w, DODGE, approx=False)
        self.assertEqual(strict(w.observe(1)), ())
        before = machine_digest(strict)
        with self.assertRaisesRegex(ScriptError, "reaction:dodge"):
            strict(self.release(w))
        self.assertEqual(before, machine_digest(strict))
        self.assertEqual(strict.last_view.tick, 0)

    def test_reloading_only_move_patrol_stance_and_script_orders_win(self):
        w, a, b = self.scene(x=16.5)
        ai = self.ai(w, KITE)
        self.assertEqual(ai(w.observe(1)), ())
        view = self.release(w)
        self.assertEqual(ai(view), (Order(a, "move", point=(13.5, 13.5)),))
        self.assertEqual(ai.reaction_orders, {a: "maintain"})
        for op in ("(set-difficulty-parameter 0 100)",
                   KITE+" (set-strategic-number sn-enable-patrol-attack 1)"):
            self.assertEqual(self.ai(w, op)(view), ())
        for order in (Order(a, "move", point=(17, 11)), Order(a, "patrol", point=(15, 9)),
                      Order(a, "stance", 2), Order(a, "stance", 3),
                      Order(a, "attack", view.visible[0].id), Order(a, "assault", point=(16, 13))):
            local = w.fork()
            self.assertEqual(local.issue({1: [order]})[0][2], "")
            self.assertEqual(self.ai(local, DODGE+KITE)(local.observe(1)), (), order)
        duc = self.ai(w, DODGE+KITE+"""
            (up-full-reset-search) (up-find-local c: archer c: 1)
            (set-goal 52 12) (set-goal 53 11)
            (up-target-point 52 action-move formation-ignore stance-ignore)""")
        self.assertEqual(duc(view)[0].point, (12, 11))
        self.assertEqual(duc.reaction_orders, {})

    def test_unseen_launch_no_early_warning_and_workers_not_reassigned(self):
        w, _, b = self.scene()
        w.players[1].types["archer"] = replace(w.players[1].types["archer"], sight=1)
        for _ in range(6):
            w.step()
        self.assertTrue(any(s.source == b for s in w.shots))
        self.assertEqual(w.observe(1).visible, ())
        self.assertEqual(w.observe(1).warnings, ())
        w, a, b = self.scene(kind="villager")
        self.assertEqual(self.ai(w, DODGE)(self.release(w)), ())

    def test_heavy_class_exception_scorpion_exclusion_and_no_repeat(self):
        w, a, b = self.scene()
        view = self.release(w)
        for code, kind, active in ((280, 913, True), (42, 954, True), (279, 913, False),
                                   (542, 913, False), (4, 900, False)):
            ai = self.ai(w, LATE)
            ai.catalog.ids["archer"] = code
            ai.catalog.classes[code] = kind
            self.assertIs(bool(ai(view)), active)
            w2 = w.fork()
            w2.step()
            self.assertEqual(w2.observe(1).warnings, view.warnings)
            self.assertEqual(ai(w2.observe(1)), ())

    def test_seeded_sampling_does_not_consume_script_rng_or_use_other_seat(self):
        w, a, _ = self.scene()
        view = self.release(w)
        actions = set()
        for seed in range(30):
            ai = self.ai(w, "(set-difficulty-parameter 1 75)", seed=seed)
            clone, initial = deepcopy(ai), ai.state.random.getstate()
            orders = ai(view)
            actions.add(bool(orders))
            self.assertEqual(ai.state.random.getstate(), initial)
            self.assertEqual(clone(view), orders)
            self.assertEqual(machine_digest(ai), machine_digest(clone))
        self.assertEqual(actions, {True, False})

    def test_blocked_side_and_no_legal_destination(self):
        for both in (False, True):
            rows = [list(row) for row in Grid.plain(50, 30).rows]
            rows[12][14] = "#"
            if both:
                rows[14][14] = "#"
            w, a, _ = self.scene(grid=Grid(tuple(map("".join, rows))))
            orders = self.ai(w, DODGE)(self.release(w))
            expected = () if both else (Order(a, "move", point=(14.5, 14.5)),)
            self.assertEqual(orders, expected)
