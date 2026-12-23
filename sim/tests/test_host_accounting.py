"""The decision to pay, the world's actual receipt and the next scan are separate."""
from copy import deepcopy
from unittest import TestCase

from sim import Grid, Order, Slot, World
from sim.economy import audit
from sim.per import Seat
from sim.per.host_accounting import Journal, debit
from sim.per.host_controller import HostController
from sim.session.orders import Receipt
from sim.tests.test_host_vm import script


SITE = "(defrule (true) => (set-goal 51 0) (set-goal 43 14) (set-goal 44 18))"
READ = "(defrule (true) => (up-get-fact escrow-amount wood 60) (up-get-fact wood-amount 0 61))"
RESERVE = SITE + """
(defrule (true) => (up-modify-escrow wood c:= 175) (disable-self))""" + READ + """
(defrule (true) => (set-strategic-number sn-placement-zone-size 0) (up-set-target-point 43)
  (up-build place-point 51 c: archery-range) (disable-self))
(defrule (game-time >= 1) (can-train spearman) => (train spearman) (disable-self))"""
RATE = SITE + """
(defrule (true) => (set-escrow-percentage wood 100) (disable-self))""" + READ + """
(defrule (true) => (up-build-line 43 43 c: archery-range) (disable-self))"""


def scene(program, *, blocked=True, approximate=False):
    grid = Grid.plain(44, 32)
    world = World(grid, [Slot(1, age=2, stock=(100, 175, 0, 0), cap=40),
                         Slot(2, age=2, cap=40)], hz=2)
    for owner, kind, pos in ((1, "town_center", (8, 10)), (2, "town_center", (36, 24)),
                             (1, "barracks", (4.5, 16.5)), (1, "villager", (10.5, 16.5))):
        world.spawn(owner, kind, pos)
    if blocked:
        world.spawn(2, "spearman", (15.4, 19.4))
    seat = Seat(1, grid.rows, {1: (8, 10), 2: (36, 24)}, cap=40)
    return world, HostController(script(program), seat, rules=world.rules, allow_approximate=approximate)


def issue(world, ai):
    orders = ai(world.observe(1))
    replies = world.issue({1: orders})
    ai.acknowledge(world.tick, replies)
    world.step()
    audit(world)
    return [row[2] for row in replies]


class Receipts(TestCase):
    def test_hidden_site_and_open_control(self):
        for blocked in (False, True):
            for reserve in (False, True):
                with self.subTest(blocked=blocked, reserve=reserve):
                    w, ai = scene(RESERVE if reserve else RATE, blocked=blocked, approximate=reserve)
                    self.assertFalse(w.observe(1).visible)
                    self.assertEqual(issue(w, ai), ["occupied" if blocked else ""])
                    for _ in range(3):
                        self.assertEqual(issue(w, ai), [])
                        wood = 175 if blocked else 0
                        self.assertEqual(w.players[1].stock[1], wood)
                        self.assertEqual(ai.state.memory["remaining"][1], wood)
                        self.assertEqual((ai.goals[60], ai.goals[61]), (wood, 0) if reserve else (0, wood))
                    self.assertNotIn("escrow:net-receipts", ai.state.approximations)

    def test_only_new_deposit_counts_after_refusal(self):
        w, ai = scene(RATE.replace("wood 100", "wood 50"), approximate=True)
        uid = w.spawn(1, "villager", (5.5, 10.5))
        tree = w.resource("wood", (4.5, 10.5), 10)
        self.assertEqual(issue(w, ai), ["occupied"])
        self.assertEqual(w.issue({1: [Order(uid, "gather", tree)]}), ((1, uid, ""),))
        for _ in range(200):
            if w.players[1].stock[1] > 175:
                break
            w.step()
            audit(w)
        self.assertEqual(w.players[1].totals["delivered"][1], 10)
        self.assertEqual(issue(w, ai), [])
        self.assertEqual((ai.goals[60], ai.goals[61]), (5, 180))
        self.assertIn("escrow:net-receipts", ai.state.approximations)

    def test_ordered_changes_after_refusal(self):
        for command, expected in (("(up-release-escrow)", 0), ("(release-escrow wood)", 0),
                                  ("(up-modify-escrow wood c:- 40)", 135),
                                  ("(up-modify-escrow wood c:= 60)", 60)):
            with self.subTest(command=command):
                w, ai = scene(RESERVE + "(defrule (true) => " + command + " (disable-self))", approximate=True)
                self.assertEqual(issue(w, ai), ["occupied"])
                self.assertEqual(issue(w, ai), [])
                self.assertEqual((ai.goals[60], ai.goals[61]), (expected, 175-expected))

    def test_bad_receipt_is_atomic_and_retryable(self):
        w, ai = scene(RATE)
        order, = ai(w.observe(1))
        old = deepcopy(ai.state.memory)
        actor = order.actor
        for rows in ([], [(1, actor, ""), (1, actor, "")], [(1, actor+1, "")], [(2, actor, "")],
                     [(True, actor, "")], [(1, actor, None)], ["bad"], [Receipt(actor, "move", True, "")],
                     [Receipt(actor, order.verb, False, "")], [Receipt(actor, order.verb, 1, "")]):
            with self.assertRaises(ValueError):
                ai.acknowledge(0, rows)
            self.assertEqual(ai.state.memory, old)
        for tick in (False, 1):
            with self.assertRaises(ValueError):
                ai.acknowledge(tick, [(1, actor, "")])
        other = deepcopy(ai)
        ai.acknowledge(0, [Receipt(actor, order.verb, False, "rejected")])
        self.assertEqual(ai.state.memory["remaining"][1], 175)
        other.acknowledge(0, [Receipt(actor, order.verb, True, "")])
        self.assertEqual(other.state.memory["remaining"][1], 0)
        self.assertEqual(ai(w.observe(1)), (order,))
        with self.assertRaises(ValueError):
            ai.acknowledge(0, [(1, actor, "")])

    def test_mixed_acceptance_and_unissued_purchase(self):
        # Acceptance order follows the outgoing batch, not the script's order.
        x, y = Order(2, "train", item="a"), Order(3, "train", item="b")
        j = Journal([0, 175, 0, 0])
        j.purchase(x, debit(1, 150), debit(1, 100))
        j.purchase(y, debit(1, 80), debit(1, 20))
        j.purchase(None, debit(1, 15), debit(1, 5))
        j.bind((y, x))
        for flags, total, reserve in (((True, False), 170, 170), ((False, True), 100, 100),
                                      ((True, True), 20, 20), ((False, False), 250, 175)):
            memory = {"remaining": debit(1, 5), "escrow": [0, 5, 0, 0]}
            j.settle(memory, flags)
            self.assertEqual(memory["remaining"][1], total)
            self.assertEqual(memory["escrow"][1], reserve)

    def test_same_actor_equal_orders_remain_separate(self):
        x, y = Order(2, "tribute"), Order(2, "tribute")
        j = Journal([0, 0, 0, 0])
        j.purchase(x, debit(1, 50))
        j.change(1, "=", 200, 150)
        j.change(1, "z/", 2, 150)
        j.purchase(y, debit(1, 50))
        j.bind((x, y))
        memory = {"remaining": debit(1, 100), "escrow": [0, 75, 0, 0]}
        j.settle(memory, (False, True))
        self.assertEqual(memory["remaining"][1], 150)
        self.assertEqual(memory["escrow"][1], 100)
