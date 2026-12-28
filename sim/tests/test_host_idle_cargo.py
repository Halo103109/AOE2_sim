"""Real pickup, interrupted work, retasking and acknowledged delivery."""
from unittest import TestCase

from sim import Grid, Order, Slot, World
from sim.economy import audit
from sim.match import openings
from sim.per import Seat
from sim.per.host_controller import HostController
from sim.per.host_restart import machine_digest
from sim.per.host_snapshot import named_content
from sim.per.language import ScriptError
from sim.reach import DEFAULTS
from sim.tests.test_host_vm import script


TAG = "labor:idle-cargo-drop"
SHARE = "(set-strategic-number sn-wood-gatherer-percentage 100)"
MOVE = """(up-full-reset-search) (up-find-local c: villager c: 1)
          (set-strategic-number 292 5) (set-goal 51 18) (set-goal 52 10)
          (up-target-point 51 action-move -1 -1)"""


class IdleCargo(TestCase):
    def scene(self, *, enabled=True, depot=True, crossing=True, share=SHARE, count=1, automatic=True,
              approximate=True, access=False, interrupted=True):
        rows = ["." * 36 for _ in range(27)]
        if not crossing:
            rows = [row[:10] + "#" + row[11:] for row in rows]
        w = World(Grid(rows), [Slot(1), Slot(2)], hz=2, trace=True)
        starts = {1: (5, 8), 2: (30, 19)}
        if depot:
            w.spawn(1, "town_center", starts[1])
        w.spawn(2, "town_center", starts[2])
        uid = w.spawn(1, "villager", (13.5, 8.5))
        tree = w.resource("wood", (14.5, 8.5), count, blocks=True)
        w.step({1: [Order(uid, "gather", w.resource_handle(1, tree))]})
        for _ in range(120):
            if w.units[uid].cargo:
                break
            w.step()
        self.assertEqual(w.units[uid].cargo, 1)
        if interrupted:
            self.assertEqual(w.issue({1: [Order(uid, "idle")]})[0][2], "")
            w.step()
            self.assertEqual(w.units[uid].order.verb, "idle")
        self.assertEqual(w.nodes[tree].amount, count - 1)
        self.addCleanup(audit, w)
        book = openings()
        if enabled is not None:
            book["script_return_idle_cargo"] = enabled
        if access:
            book["economy"]["gather_access"] = {}
        bot = HostController(script(f"(defrule (true) => {share})"), Seat(1, rows, starts), rules=w.rules,
                             book=book, allow_approximate=approximate, auto_gather=automatic)
        return w, bot, uid

    def scan(self, w, bot):
        orders = bot(w.observe(1))
        receipts = w.issue({1: orders})
        self.assertFalse(any(row[2] for row in receipts))
        if bot.awaiting is not None:
            bot.acknowledge(w.tick, receipts)
        return orders

    def test_drop_is_a_real_trip_with_a_single_deposit(self):
        for access, helper in ((False, True), (True, True), (False, "shares")):
            with self.subTest(access=access, helper=helper):
                w, bot, uid = self.scene(access=access, automatic=helper)
                self.assertEqual(self.scan(w, bot), ())
                w.step()
                self.assertEqual(self.scan(w, bot), (Order(uid, "drop"),))
                self.assertIn(uid, bot.assisted)
                self.assertIn(TAG, bot.state.approximations)
                if bot.labor_receipts:
                    self.assertEqual(bot.state.memory["helper_orders"][uid], Order(uid, "drop"))
                w.step()
                self.assertEqual(w.units[uid].cargo, 1)
                self.assertFalse(any(e["event"] == "delivery" for e in w.events))
                self.assertEqual(self.scan(w, bot), ())
                for _ in range(60):
                    w.step()
                self.assertEqual(w.units[uid].cargo, 0)
                self.assertEqual([(e["actor"], e["amount"], e["resource"]) for e in w.events
                                  if e["event"] == "delivery"], [(uid, 1, "wood")])
                self.assertEqual(w.players[1].totals["delivered"][1], 1)
                self.assertEqual(self.scan(w, bot), ())

    def test_filled_slots_do_not_block_an_unassigned_carrier_after_the_retry_interval(self):
        for kind, age, due in (("gold", -1, False), ("stone", 0, True), ("gold", 1, True),
                               ("wood", 1, True), ("food", 1, True)):
            with self.subTest(kind=kind, age=age, due=due):
                w, bot, uid = self.scene()
                # A scout sees a site, then leaves the game. Its actual stock
                # stays positive. Another villager takes the only gather slot.
                scout = w.spawn(1, "villager", (26.5, 6.5))
                site = w.resource(kind, (27.5, 6.5), 1)
                handle = w.resource_handle(1, site)
                w.kill(w.units[scout], 0)
                w.step()
                last = next(t for actor, _, t in w.observe(1).commands if actor == uid)
                goal = last + w.hz * DEFAULTS["retry_s"] + age
                while w.tick < goal - 1:
                    w.step()
                other = w.spawn(1, "villager", (10.5, 7.5))
                self.assertFalse(w.issue({1: [Order(other, "gather", handle)]})[0][2])
                self.assertEqual(self.scan(w, bot), ())
                w.step()
                self.assertEqual(w.tick, goal)
                self.assertEqual(w.nodes[site].amount, 1)
                self.assertEqual(self.scan(w, bot), (Order(uid, "drop"),) if due else ())
                self.assertEqual(w.units[other].order.verb, "gather")

    def test_site_in_sight_and_new_command_do_not_steal_a_trip(self):
        w, bot, uid = self.scene()
        site = w.resource("wood", (12.5, 8.5), 1)
        other = w.spawn(1, "villager", (9.5, 7.5))
        handle = w.resource_handle(1, site)
        for _ in range(w.hz * DEFAULTS["retry_s"]):
            w.step()
        self.assertFalse(w.issue({1: [Order(other, "gather", handle)]})[0][2])
        self.assertEqual(self.scan(w, bot), ())
        w.step({1: [Order(uid, "idle")]})
        self.assertEqual(self.scan(w, bot), ())
        w.step()
        self.assertEqual(self.scan(w, bot), ())
        self.assertEqual(w.units[uid].cargo, 1)
        self.assertEqual(w.units[other].order.verb, "gather")

    def test_a_recently_claimed_visible_site_is_not_work_for_every_carrier(self):
        w, bot, uid = self.scene()
        site = w.resource("wood", (12.5, 8.5), 1)
        other = w.spawn(1, "villager", (9.5, 7.5))
        handle = w.resource_handle(1, site)
        for _ in range(w.hz * DEFAULTS["retry_s"]):
            w.step()
        self.assertFalse(w.issue({1: [Order(other, "gather", handle)]})[0][2])
        self.assertEqual(self.scan(w, bot), ())
        w.step()
        self.assertEqual(self.scan(w, bot), (Order(uid, "drop"),))
        self.assertEqual(w.nodes[site].amount, 1)
        self.assertEqual(w.units[other].order.verb, "gather")

    def test_inactive_or_unreachable_cases_leave_cargo_alone(self):
        for config in (dict(enabled=None), dict(enabled=False), dict(automatic=False),
                       dict(share=SHARE.replace("100", "0")), dict(share="(set-goal 1 1)"),
                       dict(crossing=False), dict(crossing=False, access=True), dict(depot=False)):
            with self.subTest(config=config):
                w, bot, uid = self.scene(**config)
                for _ in range(3):
                    self.assertFalse(self.scan(w, bot))
                    w.step()
                self.assertNotIn(TAG, bot.state.approximations)
                self.assertEqual(w.units[uid].cargo, 1)

    def test_live_trip_new_command_and_script_take_precedence(self):
        w, bot, uid = self.scene(interrupted=False)
        for _ in range(2):
            self.assertFalse(self.scan(w, bot))
            w.step()
        self.assertEqual(w.units[uid].order.verb, "gather")
        w, bot, uid = self.scene(share=SHARE + MOVE)
        self.assertEqual(self.scan(w, bot), (Order(uid, "move", point=(18.5, 10.5)),))
        self.assertNotIn(uid, bot.assisted)
        self.assertNotIn(TAG, bot.state.approximations)
        w, bot, uid = self.scene()
        self.assertFalse(self.scan(w, bot))
        w.step({1: [Order(uid, "idle")]})
        self.assertFalse(self.scan(w, bot))
        move = Order(uid, "move", point=(18.5, 10.5))
        w.step({1: [move]})
        self.assertFalse(self.scan(w, bot))
        self.assertEqual(w.units[uid].order, move)
        self.assertNotIn(TAG, bot.state.approximations)

    def test_assignment_and_default_binding_are_unchanged(self):
        for enabled in (False, True):
            w, bot, uid = self.scene(enabled=enabled, count=8)
            self.assertEqual(self.scan(w, bot), (Order(uid, "gather", -1),))
            self.assertNotIn(TAG, bot.state.approximations)
        bindings = [named_content(self.scene(enabled=flag)[1]) for flag in (None, False, True)]
        self.assertEqual(bindings[0], bindings[1])
        self.assertNotEqual(len(bindings[0]), len(bindings[2]))
        for invalid in ("true", 1, {}):
            with self.assertRaisesRegex(ValueError, "script_return_idle_cargo"):
                self.scene(enabled=invalid)

    def test_strict_rejection_is_transactional(self):
        w, bot, _ = self.scene(approximate=False)
        self.assertFalse(self.scan(w, bot))
        w.step()
        before = machine_digest(bot), w.checksum()
        for _ in range(2):
            with self.assertRaises(ScriptError) as caught:
                bot(w.observe(1))
            self.assertIn(TAG, str(caught.exception.reason))
            self.assertEqual(before, (machine_digest(bot), w.checksum()))
            self.assertFalse(bot.orders)
