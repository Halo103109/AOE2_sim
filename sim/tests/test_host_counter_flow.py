"""Scouted threat to paid counter unit, with causal controls on one real World.

Every seat 1 order comes from the synthetic script below. Enemy movement uses
ordinary seat 2 orders. All scans are strict, so no approximate service is hit.
"""
from copy import deepcopy
from unittest import TestCase

from sim import Grid, Order, Slot, World
from sim.economy import audit
from sim.per import Seat
from sim.per.host_controller import HostController
from sim.tests.test_host_vm import script


WORK = """
(defrule (true) =>
  (up-full-reset-search)
  (up-find-local c: villager c: 10)
  (up-filter-status c: status-ready c: list-active)
  (up-find-resource c: wood c: 1)
  (up-target-objects 0 action-default -1 -1) (disable-self))
"""
# Goal 43: visible archers. Goal 50: 1 while countering, 2 after standing down.
# Goal 51 holds with-escrow for the goal-based forms.
SCOUT = """
(defrule (true) =>
  (set-goal 51 with-escrow)
  (set-strategic-number sn-focus-player-number 2)
  (up-full-reset-search)
  (up-find-remote c: archer-line c: 40)
  (up-get-search-state 41))
(defrule (up-compare-goal 43 c:>= 3) => (set-goal 50 1))
(defrule (goal 50 1) (up-compare-goal 43 c:== 0) => (set-goal 50 2) (up-release-escrow))
"""
CANCEL = """
(defrule (goal 50 2) (up-pending-objects c: archery-range > 0) => (delete-building archery-range))
(defrule (goal 50 2) (up-pending-objects c: skirmisher > 0) => (up-reset-building 1 c: archery-range))
"""
SAVE_SITE = """
(defrule (goal 50 1) (up-object-type-count-total c: archery-range == 0) => (up-modify-escrow wood c:= 175))
"""
BUILD = """
(defrule (goal 50 1) (up-object-type-count-total c: archery-range == 0)
         (up-can-build 51 c: archery-range)
  => (up-build place-normal 51 c: archery-range) (up-release-escrow))
"""
# Two candidate tiles. A line request has no escrow operand, so it releases first.
BUILD_AT = """
(defrule (true) => (set-goal 71 14) (set-goal 72 18) (set-goal 73 12) (set-goal 74 21) (set-goal 75 0))
(defrule (goal 50 1) (up-object-type-count-total c: archery-range == 0)
         (up-can-build-line 51 71 c: archery-range)
  => (up-release-escrow) (up-build-line 71 71 c: archery-range) (set-goal 75 1))
(defrule (goal 50 1) (goal 75 0) (up-object-type-count-total c: archery-range == 0)
         (up-can-build-line 51 73 c: archery-range)
  => (up-release-escrow) (up-build-line 73 73 c: archery-range) (set-goal 75 2))
"""
SAVE_UNIT = """
(defrule (goal 50 1) (up-object-type-count-total c: archery-range > 0)
         (up-object-type-count-total c: skirmisher == 0)
  => (up-modify-escrow wood c:= 35) (up-modify-escrow food c:= 25))
"""
TRAIN = """
(defrule (goal 50 1) (up-object-type-count-total c: skirmisher == 0) (can-train-with-escrow skirmisher)
  => (release-escrow wood) (release-escrow food) (train skirmisher))
"""
# The standing army plan competes for the same wood and food.
DEFAULT = """
(defrule (true) => (up-get-fact escrow-amount wood 60) (up-get-fact wood-amount 0 61))
(defrule (can-train spearman) => (train spearman))
"""


def plan(*, save=True, cancel=True, build=BUILD):
    return (WORK + SCOUT + CANCEL*cancel + SAVE_SITE*save + build
            + SAVE_UNIT*save + TRAIN + DEFAULT)


class Game:
    """Real world, one scripted seat, and a complete order and receipt log."""

    def __init__(self, src, *, foes=3, kind="archer", stock=(400, 140), forest=True,
                 scout=(16.5, 12.5), extra=()):
        grid = Grid.plain(44, 32)
        self.w = w = World(grid, [Slot(1, age=2, stock=(*stock, 0, 0), cap=40),
                                  Slot(2, age=2, cap=40)],
                           hz=2, systems={"construction": {}}, limit_s=600)
        w.spawn(1, "town_center", (8, 10))
        w.spawn(2, "town_center", (36, 24))
        self.barracks = w.spawn(1, "barracks", (8.5, 16.5))
        w.spawn(1, "house", (3, 4))
        for i in range(4):
            w.spawn(1, "villager", (11.5+i % 2, 9.5+i//2))
        w.spawn(1, "scout", scout)
        if forest:
            w.resource("wood", (11.5, 7.5), 5000)
        for owner, unit, pos in extra:
            w.spawn(owner, unit, pos)
        self.foes = [w.spawn(2, kind, (27.5, 8.5+i)) for i in range(foes)]
        seat = Seat(1, grid.rows, {1: (8, 10), 2: (36, 24)}, cap=40)
        self.ai = HostController(script(src), seat, rules=w.rules)
        self.log = []

    def fork(self):
        return deepcopy(self)

    def walk(self, x):
        return [Order(uid, "move", point=(x, 8.5+i)) for i, uid in enumerate(self.foes)]

    def step(self, enemy=()):
        w, tick = self.w, self.w.tick
        before = tuple(w.players[1].stock)
        orders = self.ai(w.observe(1))
        receipts = w.issue({1: orders, 2: enemy})
        self.ai.acknowledge(tick, [row for row in receipts if row[0] == 1])
        self.log.append((tick, before, orders, tuple(r for k, _, r in receipts if k == 1)))
        w.step()
        audit(w)

    def until(self, test, limit=420):
        while not test():
            if self.w.tick >= limit:
                raise AssertionError(f"condition not reached by tick {limit}")
            self.step()

    def to(self, tick):
        while self.w.tick < tick:
            self.step()

    def contact(self, tick=20):
        """The enemy marches into the scout's real sight. Return the first scan with a plan."""
        self.to(tick)
        self.step(self.walk(18.5))
        self.until(lambda: self.ai.goals.get(50) == 1)
        return self.w.tick-1

    def events(self, *kinds):
        # Seat is encoded in the actor id, including events without an owner.
        return [e for e in self.w.events if e["event"] in kinds and e["actor"] >> 32 == 1]

    def queued(self, item):
        return [e["tick"] for e in self.events("queued") if e["item"] == item]

    def own(self, kind):
        return [u for u in self.w.observe(1).own if u.kind == kind]

    def total(self, name):
        return tuple(self.w.players[1].totals.get(name, (0, 0, 0, 0)))

    @property
    def stock(self):
        return tuple(self.w.players[1].stock)


class CounterFlowTests(TestCase):
    def clean(self, *games):
        for g in games:
            self.assertEqual(g.ai.state.approximations, set())
            self.assertFalse([r for *_, rs in g.log for r in rs if r])

    def building(self):
        g = Game(plan())
        g.contact()
        g.until(lambda: g.own("range"))
        return g

    def test_scouted_archers_redirect_income_into_a_range_and_one_counter_unit(self):
        g = Game(plan())
        seen = g.contact()
        self.assertGreater(seen, 20)
        self.assertEqual(g.queued("spearman"), [0])
        # Contact comes from the enemy's march, not from the script's clock.
        self.assertEqual(g.ai.goals[43], 3)
        self.assertLess(g.stock[1], 175)
        while not g.own("range"):
            self.assertEqual((g.ai.goals[60], g.ai.goals[61]), (min(175, g.log[-1][1][1]), 0))
            self.assertLess(g.log[-1][1][1], 175)
            g.step()
        # Funded by deliveries, on the first scan that could pay for it.
        start, before, orders, _ = g.log[-1]
        site, = g.own("range")
        self.assertEqual([(o.verb, o.item, o.point) for o in orders], [("build", "range", site.pos)])
        self.assertGreaterEqual(before[1], 175)
        self.assertGreater(g.total("delivered")[1], 0)
        self.assertEqual([e["cost"] for e in g.events("foundation")], [(0, 175, 0, 0)])
        self.assertFalse(site.finished)
        # The script had bought spearmen until contact. None while saving.
        self.assertFalse([t for t in g.queued("spearman") if seen <= t <= start])

        g.until(lambda: g.queued("skirmisher"))
        done, = g.events("constructed")
        paid, = g.queued("skirmisher")
        self.assertEqual((done["kind_name"], done["actor"]), ("range", site.id))
        self.assertGreaterEqual(paid, done["tick"])
        producer, = [u for u in g.w.observe(1).own if u.queue and u.kind == "range"]
        self.assertEqual((producer.id, producer.queue), (site.id, ("skirmisher",)))
        g.until(lambda: g.own("skirmisher"))
        trained, = [e for e in g.events("trained") if e["kind_name"] == "skirmisher"]
        self.assertEqual(trained["tick"]-paid, g.w.ticks(g.w.rules.types["skirmisher"].seconds))
        # Independent ledger: opening stock, real income and itemized purchases.
        n = len(g.queued("spearman"))
        spent = (35*n+25, 25*n+175+35)
        self.assertEqual(g.total("spent")[:2], spent)
        self.assertEqual(g.total("refund"), (0, 0, 0, 0))
        self.assertEqual(g.stock[:2], (400-spent[0], 140+g.total("delivered")[1]-spent[1]))
        self.clean(g)

    def test_without_the_reservation_the_same_income_keeps_feeding_spearmen(self):
        saved, spent = Game(plan()), Game(plan(save=False))
        self.assertEqual(saved.contact(), spent.contact())
        self.assertEqual(saved.w.checksum(), spent.w.checksum())
        saved.until(lambda: saved.own("skirmisher"))
        spent.to(saved.w.tick)
        # Same intelligence and decision. Only the wood is no longer protected.
        self.assertEqual(spent.ai.goals[50], 1)
        self.assertFalse(spent.own("range"))
        self.assertFalse(spent.own("skirmisher"))
        self.assertGreater(len(spent.queued("spearman")), len(saved.queued("spearman")))
        self.clean(saved, spent)

    def test_unscouted_archers_leave_no_trace_and_other_contacts_do_not_trigger(self):
        empty, hidden = Game(plan(), foes=0), Game(plan())
        two, riders = Game(plan(), foes=2), Game(plan(), kind="scout")
        for g in (empty, hidden, two, riders):
            g.to(20)
            g.step(g.walk(18.5) if g in (two, riders) else ())
            g.to(110)
        self.assertEqual(len(hidden.foes), 3)
        self.assertFalse(hidden.w.observe(1).visible)
        self.assertEqual(hidden.log, empty.log)
        self.assertEqual(hidden.ai.goals, empty.ai.goals)
        self.assertEqual({c.kind for c in riders.w.observe(1).visible}, {"scout"})
        self.assertEqual((two.ai.goals[43], riders.ai.goals[43]), (2, 0))
        self.assertEqual(len(riders.w.observe(1).visible), 3)
        for g in (empty, hidden, two, riders):
            self.assertNotIn(50, g.ai.goals)
            self.assertEqual(g.ai.goals[60], 0)
            self.assertFalse(g.own("range"))
            self.assertGreater(len(g.queued("spearman")), 1)
        self.clean(empty, hidden, two, riders)

    def test_one_missing_resource_stops_the_matching_stage(self):
        # Without income: 25 wood buys the opening spearman before contact.
        for stock, stage in (((400, 199), "saving"), ((400, 200), "waiting"),
                             ((400, 235), "trained"), ((59, 235), "hungry"), ((60, 235), "trained")):
            with self.subTest(stock=stock):
                g = Game(plan(), stock=stock, forest=False)
                g.contact(tick=0)
                g.to(60 if stage == "saving" else 210)
                self.assertFalse(g.total("delivered")[1])
                self.assertEqual(len(g.own("range")), int(stage != "saving"))
                self.assertEqual(len(g.own("skirmisher")), int(stage == "trained"))
                self.assertEqual(g.ai.goals[50], 1)
                if stage == "saving":
                    self.assertEqual((g.ai.goals[60], g.ai.goals[61], g.stock[1]), (174, 0, 174))
                    self.assertEqual(g.queued("spearman"), [0])
                elif stage == "hungry":
                    # The range is finished and wood is sufficient, food is one short.
                    self.assertTrue(g.own("range")[0].finished)
                    self.assertEqual(g.stock[:2], (24, 35))
                else:
                    self.assertEqual(g.stock[1], 0)
                self.clean(g)

    def test_withdrawal_during_construction_refunds_only_the_remaining_work(self):
        stay, keep = self.building(), Game(plan(cancel=False))
        keep.contact()
        keep.until(lambda: keep.own("range"))
        # Without its cancel rules the script reaches the identical world.
        self.assertEqual(stay.w.checksum(), keep.w.checksum())
        for g in (stay, keep):
            g.until(lambda: g.w.units[g.own("range")[0].id].builders_needed <= 90)
        leave = stay.fork()
        site = leave.own("range")[0].id
        builder, = [u.id for u in leave.w.observe(1).own if u.order.target == site and u.order.verb == "finish"]
        for g in (leave, keep):
            g.step(g.walk(31.5))
        while leave.own("range"):
            left, before = leave.w.units[site].builders_needed, leave.total("refund")
            self.assertEqual(before, (0, 0, 0, 0))
            leave.step()
        tick, before, orders, _ = leave.log[-1]
        self.assertIn(Order(site, "cancel_build"), orders)
        self.assertFalse(leave.w.observe(1).visible)
        total = leave.w.ticks(leave.w.rules.types["range"].seconds)
        refund = 175*left//total
        self.assertTrue(0 < refund < 175)
        cancelled, = leave.events("build_cancelled")
        self.assertEqual((cancelled["actor"], cancelled["refund"]), (site, (0, refund, 0, 0)))
        self.assertEqual(leave.total("refund"), (0, refund, 0, 0))
        self.assertEqual(leave.w.units[builder].order.verb, "idle")

        stay.until(lambda: stay.own("skirmisher"))
        for g in (leave, keep):
            g.to(stay.w.tick)
        # Refunded wood returns to the default army, once.
        self.assertTrue([t for t in leave.queued("spearman") if t > tick])
        self.assertFalse(leave.own("range"))
        self.assertFalse(leave.queued("skirmisher"))
        self.assertEqual(leave.total("refund"), (0, refund, 0, 0))
        self.assertEqual(leave.total("spent")[1], 175+25*len(leave.queued("spearman")))
        # Neither the enemy's presence nor its retreat cancels anything by itself.
        self.assertEqual(keep.ai.goals[50], 2)
        self.assertTrue(keep.own("range")[0].finished)
        for g in (stay, keep):
            self.assertEqual(g.total("refund"), (0, 0, 0, 0))
        self.clean(stay, leave, keep)

    def test_withdrawal_during_training_returns_full_price_and_population(self):
        stay, keep = Game(plan()), Game(plan(cancel=False))
        for g in (stay, keep):
            g.contact()
            g.until(lambda: g.queued("skirmisher"))
        self.assertEqual(stay.w.checksum(), keep.w.checksum())
        site = stay.own("range")[0].id
        leave = stay.fork()
        for g in (leave, keep):
            g.step(g.walk(31.5))
        self.assertTrue(leave.w.units[site].queue)
        leave.until(lambda: not leave.w.units[site].queue)
        tick, before, orders, _ = leave.log[-1]
        self.assertIn(Order(site, "cancel"), orders)
        # The job had really advanced, but had not completed.
        self.assertGreater(tick, leave.queued("skirmisher")[0])
        cancelled, = leave.events("cancelled")
        self.assertEqual((cancelled["actor"], cancelled["item"], cancelled["refund"]),
                         (site, "skirmisher", (25, 35, 0, 0)))
        self.assertEqual(leave.total("refund"), (25, 35, 0, 0))
        jobs = sum(len(u.queue) for u in leave.w.observe(1).own)
        self.assertEqual(leave.w.players[1].reserved, jobs)
        end = leave.queued("skirmisher")[0]+60
        for g in (stay, leave, keep):
            g.to(end)
        self.assertEqual([len(g.own("skirmisher")) for g in (stay, leave, keep)], [1, 0, 1])
        self.assertEqual(keep.ai.goals[50], 2)
        self.assertTrue(leave.own("range")[0].finished)
        self.assertEqual(leave.total("refund"), (25, 35, 0, 0))
        for g in (stay, keep):
            self.assertEqual(g.total("refund"), (0, 0, 0, 0))
        self.clean(stay, leave, keep)

    def test_site_choice_uses_visible_blockers_and_a_hidden_one_costs_nothing(self):
        src = plan(build=BUILD_AT)
        # The builder sees both centers, but not the far corner of the first site.
        # Too little food for spearmen keeps new sight away from that corner.
        crew = (1, "villager", (10.5, 17.5))
        for name, blocker in (("open", ()), ("visible", ((2, "spearman", (14.5, 18.5)),)),
                              ("hidden", ((2, "spearman", (15.4, 19.4)),))):
            with self.subTest(blocker=name):
                g = Game(src, stock=(30, 210), forest=False, scout=(16.5, 7.5),
                         extra=(crew, *blocker))
                g.contact(tick=0)
                g.until(lambda: any(o.verb == "build" for o in g.log[-1][2]))
                tick, before, orders, receipts = g.log[-1]
                build, = [o for o in orders if o.verb == "build"]
                self.assertEqual(build.point, (12.5, 21.5) if name == "visible" else (14.5, 18.5))
                seen = {c.kind for c in g.ai.last_view.visible}
                self.assertEqual("spearman" in seen, name == "visible")
                if name != "hidden":
                    self.assertEqual(g.stock[1], before[1]-175)
                    self.assertEqual(g.own("range")[0].pos, build.point)
                    self.clean(g)
                    continue
                self.assertEqual(receipts, ("occupied",))
                self.assertEqual(g.stock, before)
                self.assertFalse(g.own("range") or g.events("foundation"))
                # The blocker leaves by itself. The retried request is charged once.
                foe, = [u.id for u in g.w.units.values() if u.owner == 2 and u.kind == "spearman"]
                g.step([Order(foe, "move", point=(24.5, 24.5))])
                g.until(lambda: g.own("range"))
                self.assertEqual(g.stock[1], before[1]-175)
                self.assertEqual(len(g.events("foundation")), 1)
                self.assertEqual({r for *_, rs in g.log for r in rs}, {"", "occupied"})
                self.assertEqual(g.ai.state.approximations, set())
