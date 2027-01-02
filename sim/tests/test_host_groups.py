"""World receipts for native group triggers. No original packages."""
from copy import deepcopy
from dataclasses import replace
from unittest import TestCase

from sim import Grid, Order, Slot, World
from sim.match import openings
from sim.per import Seat, host_restart
from sim.per.host_controller import HostController
from sim.per.language import ScriptError
from sim.tests.test_host_vm import script


ENABLE = "(set-strategic-number sn-enable-offensive-priority 1)"
SEND = "(set-strategic-number sn-percent-attack-soldiers 100) (attack-now)"
AUTO = """(set-strategic-number sn-number-attack-groups 1)
          (set-strategic-number sn-minimum-attack-group-size 1)"""


class NativeGroups(TestCase):
    def scene(self, *, allies=False, grid=None):
        starts = {1: (4, 4), 2: (45, 25)}
        slots = [Slot(1, 1), Slot(2, 2)]
        if allies:
            starts[3] = (4, 27)
            slots.append(Slot(3, 1))
        self.starts = starts
        w = World(grid or Grid.plain(52, 35), slots, hz=4, seed=6, systems={"posture": {}})
        for p, origin in starts.items():
            w.spawn(p, "town_center", origin)
        uid = w.spawn(1, "archer", (14.5, 13.5))
        return w, uid

    def ai(self, w, body, *, approx=True, enabled=True, numbers=None, extra="", defaults=False):
        source = script("(defrule (true) => "+body+" (disable-self)) "+extra)
        seat = Seat(1, w.grid.rows, self.starts, numbers=numbers)
        book = dict(openings(), script_groups=enabled, script_priority_defaults=defaults)
        return HostController(source, seat, rules=w.rules, book=book, allow_approximate=approx)

    def target(self, w, body, **kwargs):
        ai = self.ai(w, body, **kwargs)
        view = w.observe(1)
        order, = ai(view)
        self.assertEqual(order.verb, "attack")
        self.assertFalse(w.fork().issue({1: [order]})[0][2])
        return next(u.kind for u in view.visible if u.id == order.target)

    def test_disabled_and_strict_no_silent_substitutions(self):
        w, uid = self.scene()
        set_value = "(up-set-offense-priority c: class-infantry c: 11)"
        with self.assertRaises(ValueError):
            self.ai(w, SEND, enabled=1)
        with self.assertRaisesRegex(ScriptError, "manager:up-set-offense"):
            self.ai(w, set_value, enabled=False, approx=False)(w.observe(1))
        with self.assertRaisesRegex(ScriptError, "requires script_groups"):
            self.ai(w, SEND, enabled=False)(w.observe(1))
        exact = self.ai(w, set_value+AUTO, approx=False)
        self.assertEqual(exact(w.observe(1)), ())
        self.assertEqual(exact.state.memory["priorities"][0], {906: 11})
        before = host_restart.machine_digest(exact)
        w.step()
        w.spawn(2, "militia", (16.5, 13.5))
        with self.assertRaisesRegex(ScriptError, "groups:group"):
            exact(w.observe(1))
        self.assertEqual(before, host_restart.machine_digest(exact))

    def test_visible_orders_are_not_group_membership(self):
        w, a = self.scene()
        b = w.spawn(1, "archer", (13.5, 13.5))
        w.spawn(2, "militia", (16.5, 13.5))
        self.assertFalse(w.issue({1: [Order(b, "attack", w.observe(1).visible[0].id)]})[0][2])
        ai = self.ai(w, AUTO, extra="""
          (defrule (true) => (up-get-fact soldier-count 0 101)
            (up-get-fact attack-soldier-count 0 102)
            (up-get-fact defend-soldier-count 0 103))""")
        batch = ai(w.observe(1))
        self.assertEqual([o.actor for o in batch], [a])
        self.assertEqual([ai.goals[i] for i in range(101, 104)], [2, 0, 2])
        w.step({1: batch})
        self.assertEqual(ai(w.observe(1)), ())
        self.assertEqual([ai.goals[i] for i in range(101, 104)], [2, 1, 1])

    def test_class_base_override_negative_line_gate_and_reset(self):
        w, _ = self.scene()
        w.spawn(2, "villager", (16.5, 13.5))
        w.spawn(2, "pikeman", (18.5, 13.5))
        priority = """(set-goal 51 906) (set-goal 52 11)
                      (up-set-offense-priority g: 51 g: 52)"""
        self.assertEqual(self.target(w, priority+SEND), "villager")
        self.assertEqual(self.target(w, ENABLE+priority+SEND), "pikeman")
        for code, result in ((93, "villager"), (-295, "pikeman")):
            low = f"(up-set-offense-priority c: {code} c: -1)"
            self.assertEqual(self.target(w, ENABLE+priority+low+SEND), result)
        for mode in (0, 1):
            reset = f"(up-reset-target-priorities priority-offense {mode})"
            self.assertEqual(self.target(w, ENABLE+priority+reset+SEND), "villager")
        with self.assertRaisesRegex(ScriptError, "invalid targeting"):
            self.ai(w, "(up-reset-target-priorities 2 1)")(w.observe(1))
        with self.assertRaisesRegex(ScriptError, "priority-out-of-range"):
            self.ai(w, "(up-set-offense-priority c: 83 c: 12)", approx=False)(w.observe(1))

    def test_attack_now_uses_reserve_percent_independent_of_group_size(self):
        w, uid = self.scene()
        for i in range(3):
            w.spawn(1, "militia", (13.5+i, 15.5))
        w.spawn(1, "villager", (15.5, 12.5))
        foe = w.spawn(2, "villager", (17.5, 13.5))
        ai = self.ai(w, """(set-strategic-number sn-percent-attack-soldiers 50)
                          (set-strategic-number sn-minimum-attack-group-size 10)
                          (set-strategic-number sn-number-attack-groups 0) (attack-now)""")
        orders = ai(w.observe(1))
        self.assertEqual(len(orders), 2)
        self.assertEqual({o.actor for o in orders}, ai.state.memory["mobilized"])
        self.assertEqual(set(ai.group_orders.values()), {"now"})
        self.assertNotIn("villager", {w.units[o.actor].kind for o in orders})
        before = w.units[foe].hp
        w.step({1: orders})
        self.assertEqual(ai(w.observe(1)), ())
        for _ in range(7):
            w.step()
        self.assertTrue(foe not in w.units or w.units[foe].hp < before)

    def test_visible_target_lock_retarget_and_reset_do_not_recruit_reserves(self):
        w, uid = self.scene()
        b = w.spawn(2, "militia", (16.5, 13.5))
        for value, reset, changed in ((0, "", False), (-1, "", True),
                                      (-1, "(defrule (true) => (up-reset-attack-now))", False)):
            branch = w.fork()
            setup = ENABLE+f"""(up-set-offense-priority c: militia c: {value})
                                (up-set-offense-priority c: 83 c: 10)"""+SEND
            ai = self.ai(branch, setup, extra=reset.replace("(true)", "(game-time >= 1)"))
            batch = ai(branch.observe(1))
            self.assertEqual(len(batch), 1)
            branch.step({1: batch})
            for _ in range(3):
                branch.step()
            branch.spawn(2, "villager", (17.5, 13.5))
            branch.spawn(1, "militia", (15.5, 14.5))
            orders = ai(branch.observe(1))
            self.assertEqual(bool(orders), changed)
            if orders:
                self.assertEqual(orders[0].actor, uid)
                self.assertNotEqual(orders[0].target, batch[0].target)
            if reset:
                self.assertNotIn("mobilized", ai.state.memory)

    def test_town_priorities_only_affect_buildings_and_respect_radius_and_clear(self):
        w, uid = self.scene()
        w.spawn(2, "militia", (15.5, 13.5))
        w.spawn(2, "tower", (13, 10))
        w.spawn(2, "house", (16, 11))
        tower = "(up-set-defense-priority c: watch-tower c: 3000)"
        high = tower+"(up-set-defense-priority c: house c: 3500)"
        self.assertEqual(self.target(w, tower), "tower")
        self.assertEqual(self.target(w, high+"(up-set-defense-priority c: militia c: 9500)"), "house")
        self.assertEqual(self.target(w, high+"(set-strategic-number 74 12)"), "tower")
        for control in ("(set-strategic-number 74 5)", "(up-reset-target-priorities priority-defense 1)"):
            self.assertEqual(self.ai(w, high+control)(w.observe(1)), ())
        self.assertEqual(self.target(w, high+"(up-reset-target-priorities priority-defense 0)"), "house")

    def test_documented_defense_defaults_override_clear_and_reset(self):
        w, _ = self.scene()
        w.spawn(2, "militia", (15.5, 13.5))
        w.spawn(2, "tower", (13, 10))
        w.spawn(2, "house", (16, 11))
        reset = "(up-reset-target-priorities priority-defense 0)"
        clear = "(up-reset-target-priorities priority-defense 1)"
        override = "(up-set-defense-priority c: house c: 3200)"
        ignored = "(up-set-defense-priority c: militia c: 9500)"
        self.assertEqual(self.target(w, reset), "house")
        with self.assertRaisesRegex(ValueError, "requires script_groups"):
            self.ai(w, reset, enabled=False, defaults=True)
        with self.assertRaisesRegex(ValueError, "boolean"):
            self.ai(w, reset, defaults=1)
        for body, kind in ((reset, "tower"), (ignored, "tower"), (override, "house"),
                           (override+reset, "tower"), (clear+override, "house"),
                           (ignored+"(up-set-defense-priority c: -398 c: 0)", "tower")):
            with self.subTest(body=body):
                self.assertEqual(self.target(w, body, defaults=True), kind)
        self.assertFalse(self.ai(w, override+clear, defaults=True)(w.observe(1)))
        strict = self.ai(w, reset, defaults=True, approx=False)
        held = host_restart.machine_digest(strict)
        with self.assertRaisesRegex(ScriptError, "groups:town"):
            strict(w.observe(1))
        self.assertEqual(host_restart.machine_digest(strict), held)

    def test_offense_defaults_still_require_enable_and_explicit_mobilization(self):
        w, _ = self.scene()
        w.spawn(2, "villager", (18.5, 13.5))
        w.spawn(2, "militia", (15.5, 13.5))
        self.assertEqual(self.target(w, SEND, defaults=True), "militia")
        self.assertFalse(self.ai(w, ENABLE, defaults=True)(w.observe(1)))
        self.assertEqual(self.target(w, ENABLE+SEND, defaults=True), "villager")
        clear = "(up-reset-target-priorities priority-offense 1)"
        reset = "(up-reset-target-priorities priority-offense 0)"
        self.assertEqual(self.target(w, ENABLE+clear+SEND, defaults=True), "militia")
        self.assertEqual(self.target(w, ENABLE+clear+reset+SEND, defaults=True), "villager")
        tag = "(up-set-offense-priority c: class-infantry c: 11)"
        self.assertEqual(self.target(w, ENABLE+tag+SEND, defaults=True), "militia")

    def test_wall_gate_and_disabled_automatic_offense(self):
        w, uid = self.scene()
        w.spawn(2, "wall", (16.5, 13.5))
        wall = "(up-set-defense-priority c: 927 c: 3000)"
        self.assertEqual(self.ai(w, wall)(w.observe(1)), ())
        allow = "(set-strategic-number sn-wall-targeting-mode 1)"
        self.assertEqual(self.target(w, wall+allow), "wall")
        w.spawn(2, "militia", (15.5, 14.5))
        no = AUTO+"(set-strategic-number sn-disable-attack-groups 1)"
        self.assertEqual(self.ai(w, no)(w.observe(1)), ())
        self.assertEqual(self.target(w, no+allow), "wall")

    def test_minimum_maximum_and_multiple_groups(self):
        w, uid = self.scene()
        w.spawn(2, "villager", (17.5, 13.5))
        setup = """(set-strategic-number sn-minimum-attack-group-size 2)
                   (set-strategic-number sn-maximum-attack-group-size 2)
                   (set-strategic-number sn-number-attack-groups 2)"""
        ai = self.ai(w, setup)
        self.assertEqual(ai(w.observe(1)), ())
        w.step()
        for i in range(5):
            w.spawn(1, "militia", (13.5+i, 15.5))
        self.assertEqual(len(ai(w.observe(1))), 4)
        self.assertEqual(set(ai.group_orders.values()), {"group"})

    def test_separate_boat_quota(self):
        rows = ("."*52,)*17+("~"*52,)*5+("."*52,)*13
        w, uid = self.scene(grid=Grid(rows))
        ship = w.spawn(1, "galley", (14.5, 18.5))
        w.spawn(2, "galley", (17.5, 18.5))
        for soldiers, boats, actor in ((0, 100, ship), (100, 0, uid)):
            ai = self.ai(w, f"""(set-strategic-number 227 {soldiers})
                                (set-strategic-number 228 {boats}) (attack-now)""")
            self.assertEqual([o.actor for o in ai(w.observe(1))], [actor])

    def test_mapped_enemy_and_own_explicit_commands_take_precedence(self):
        w, uid = self.scene(allies=True)
        w.spawn(3, "house", (16, 11))
        w.spawn(2, "militia", (17.5, 13.5))
        numbers = {1: 1, 2: 3, 3: 2}
        for player, enabled in ((2, False), (3, True), (-1, False)):
            ai = self.ai(w, AUTO+f"(set-strategic-number 249 {player})", numbers=numbers)
            self.assertEqual(bool(ai(w.observe(1))), enabled)
        ai = self.ai(w, SEND+"""(up-full-reset-search) (up-find-local c: archer c: 1)
                             (set-goal 71 12) (set-goal 72 15)
                             (up-target-point 71 action-move -1 -1)""")
        self.assertEqual(ai(w.observe(1)), (Order(uid, "move", point=(12, 15)),))
        self.assertEqual(ai.group_orders, {})
        for order in (Order(uid, "stance", 3), Order(uid, "move", point=(20, 16))):
            other = w.fork()
            self.assertEqual(other.issue({1: [order]})[0][2], "")
            self.assertEqual(self.ai(other, SEND)(other.observe(1)), ())

    def test_no_spawn_leak_visible_then_remembered_building_not_mobile(self):
        w, uid = self.scene()
        ai = self.ai(w, SEND)
        self.assertEqual(ai(w.observe(1)), ())
        w.step()
        w.spawn(2, "militia", (16.5, 13.5))
        w.spawn(2, "house", (16, 11))
        snapshot = w.observe(1)
        remembered = replace(snapshot, visible=(), memory=snapshot.visible)
        order, = deepcopy(ai)(remembered)
        self.assertEqual(order.verb, "assault")
        self.assertEqual(order.target, 0)
        mobile = tuple(u for u in snapshot.visible if u.kind == "militia")
        self.assertEqual(ai(replace(remembered, memory=mobile)), ())
