"""Reopening a lost drop-off never takes a worker off a delivery that still works.

``DecisionTests`` places loads by hand and never advances the world. ``DeliveryTests``
gathers, carries and builds for real.
"""
from __future__ import annotations

from copy import deepcopy
import unittest

from sim import Order
from sim.economy import audit
from sim.run import run
from sim.settlement import Decisions
from sim.tests.test_dropoff_restore import CAMP, HOUSES, LOAD, Scene, events, foundations

MILL = ("mill", 22, 18)


def orders_for(s, uid, *verbs):
    for verb in verbs:
        s.w.issue({s.seat: [Order(uid, verb)]})


def placed(crew, *, seat=1, loads=None, **options):
    """A scene at tick zero whose gatherers already hold ``loads`` (full by default)."""
    s = Scene(crew, seat=seat, full=False, **options)
    for kind, workers in s.crew.items():
        for uid in workers:
            amount = (loads or {}).get(kind, LOAD)
            u = s.w.units[uid]
            u.cargo, u.cargo_kind = amount, kind if amount else ""
    return s


def decide(s):
    """The policy's orders by actor, without giving them to the world."""
    return {o.actor: o for o in s.orders()}


class DecisionTests(unittest.TestCase):
    def tearDown(self):
        for s in getattr(self, "scenes", ()):
            self.assertEqual((s.w.tick, events(s.w, "rejected")), (0, []))

    def scene(self, *args, **options):
        s = placed(*args, **options)
        self.scenes = [*getattr(self, "scenes", ()), s]
        return s

    def test_a_working_delivery_is_kept_and_the_blocked_worker_builds(self):
        for seat in (1, 2):
            for verbs in ((), ("drop",), ("idle", "drop")):
                for load in (LOAD, 4):
                    with self.subTest(seat=seat, verbs=verbs, load=load):
                        s = self.scene({"food": 1, "wood": 1}, seat=seat, standing=[MILL],
                                       loads={"food": load})
                        (carrier,), (blocked,) = s.crew["food"], s.crew["wood"]
                        orders_for(s, carrier, *verbs)
                        self.assertEqual(s.w.units[carrier].order.verb,
                                         "drop" if "idle" in verbs else "gather")
                        orders = decide(s)
                        self.assertNotIn(carrier, orders)
                        self.assertEqual((orders[blocked].verb, orders[blocked].item),
                                         ("build", "lumber_camp"))
                        self.assertEqual(s.bot.carriers, {blocked})

    def test_an_idle_worker_goes_before_a_nearer_delivery_and_the_blocked_load(self):
        for seat in (1, 2):
            with self.subTest(seat=seat):
                s = self.scene({"food": 1, "wood": 1}, seat=seat, standing=[MILL], extra=1)
                carrier, = s.crew["food"]
                orders_for(s, carrier, "idle", "drop")
                u = s.w.units[carrier]
                u.x, u.y = s.at(14.5, 14.5)
                orders = decide(s)
                self.assertNotIn(carrier, orders)
                self.assertEqual({a for a, o in orders.items() if o.verb in ("build", "move")},
                                 set(s.idle))
                self.assertFalse(s.bot.carriers)

    def test_an_empty_gatherer_is_not_idle(self):
        s = self.scene({"food": 1, "wood": 1}, standing=[MILL], loads={"food": 0})
        builder, = (a for a, o in decide(s).items() if o.verb == "build")
        self.assertEqual(builder, s.crew["wood"][0])

    def test_a_delivery_without_a_dropoff_is_blocked_and_may_build(self):
        s = self.scene({"food": 1}, standing=[MILL, *HOUSES])
        carrier, = s.crew["food"]
        orders_for(s, carrier, "idle", "drop")
        s.w.kill(next(u for u in s.w.units.values() if u.kind == "mill"), 0)
        order = decide(s)[carrier]
        self.assertEqual((order.verb, order.item), ("build", "mill"))
        self.assertEqual(s.w.units[carrier].cargo, LOAD)

    def test_without_the_means_nobody_is_moved(self):
        for stock in ((0, 0, 0, 0), (0, 99, 0, 0)):
            with self.subTest(stock=stock):
                s = self.scene({"food": 1, "wood": 1}, stock=stock, standing=[MILL, *HOUSES])
                orders_for(s, s.crew["food"][0], "idle", "drop")
                self.assertEqual(decide(s), {})

    def test_a_builder_on_its_way_keeps_the_job(self):
        s = self.scene({"food": 1, "wood": 2}, standing=[MILL])
        (carrier,), (walker, other) = s.crew["food"], s.crew["wood"]
        orders_for(s, carrier, "idle", "drop")
        u = s.w.units[walker]
        u.x, u.y = s.at(34.5, 20.5)
        s.w.units[other].x, s.w.units[other].y = s.at(36.5, 20.5)
        walk = decide(s)[walker]
        self.assertEqual(walk.verb, "move")
        s.w.issue({1: [walk]})
        # The other blocked worker is now nearer, and an idle one has turned up.
        s.w.units[other].x, s.w.units[other].y = s.at(30.5, 20.5)
        s.w.spawn(1, "villager", s.at(31.5, 20.5))
        orders = decide(s)
        self.assertEqual({a for a, o in orders.items() if o.verb in ("move", "build")}, set())
        self.assertNotIn(carrier, orders)
        self.assertEqual(s.bot.carriers, {walker})

    def test_a_paid_foundation_is_resumed_without_the_delivery(self):
        for extra in (0, 1):
            with self.subTest(idle=extra):
                s = self.scene({"food": 1, "wood": 2}, stock=(0, 250, 0, 0), standing=[MILL, *HOUSES])
                carrier, = s.crew["food"]
                orders_for(s, carrier, "idle", "drop")
                first, = (o for o in decide(s).values() if o.verb == "build")
                s.w.issue({1: [first]})
                s.w.kill(s.w.units[first.actor], 0)
                # Idle hands turn up farther from the site than the delivery is.
                s.idle = [s.w.spawn(1, "villager", s.at(26.5, 24.5)) for _ in range(extra)]
                u = s.w.units[carrier]
                u.x, u.y = s.at(14.5, 14.5)
                orders = decide(s)
                self.assertNotIn(carrier, orders)
                resumed, = (o for o in orders.values() if o.verb != "gather")
                self.assertEqual((resumed.verb, s.w.units[resumed.target].kind),
                                 ("finish", "lumber_camp"))
                self.assertIn(resumed.actor, s.idle if extra else s.crew["wood"])
                self.assertEqual(s.player.totals["spent"], list(CAMP))

    def test_the_normal_plan_is_untouched_while_every_load_has_a_dropoff(self):
        s = self.scene({"food": 2, "wood": 2}, standing=[MILL, ("lumber_camp", 14, 16)])
        orders_for(s, s.crew["food"][0], "idle", "drop")
        view = s.w.observe(1)
        decision = Decisions(s.bot, view)
        self.assertFalse(decision.restore([u for u in view.own if u.kind == "villager"]))
        self.assertEqual((decision.sent, decision.budget), ({}, list(view.stock)))


class DeliveryTests(unittest.TestCase):
    def scene(self, *, seat=1, extra=0, direct=True):
        """Both loads really gathered. Wood has no drop-off, food has a finished mill."""
        s = Scene({"food": 1, "wood": 1}, seat=seat, standing=[MILL, *HOUSES],
                  extra=extra, full=False)
        s.food, s.wood = s.crew["food"][0], s.crew["wood"][0]
        while s.w.units[s.wood].cargo < LOAD or direct and s.w.units[s.food].cargo < LOAD:
            s.w.step()
            u = s.w.units[s.food]
            if direct and u.cargo == LOAD and u.order.verb == "gather":
                # Hold the full load until the wood is blocked too.
                orders_for(s, s.food, "idle")
        if direct:
            orders_for(s, s.food, "drop")
            self.assertEqual(s.w.units[s.food].order.verb, "drop")
        return s

    def first_food(self, w):
        return next((e["tick"] for e in events(w, "delivery") if e["resource"] == "food"), None)

    def assert_clean(self, w):
        audit(w)
        self.assertEqual(events(w, "rejected"), [])

    def test_a_real_delivery_arrives_on_time_while_the_camp_is_built(self):
        for seat in (1, 2):
            with self.subTest(seat=seat):
                s = self.scene(seat=seat)
                alone = deepcopy(s.w)  # The same trip with no policy at all.
                while self.first_food(alone) is None:
                    alone.step()
                s.until(lambda: events(s.w, "constructed"))
                self.assertEqual(foundations(s.w), ["lumber_camp"])
                self.assertEqual([e["builder"] for e in events(s.w, "foundation")], [s.wood])
                self.assertEqual(s.player.totals["spent"], list(CAMP))
                self.assertLessEqual(self.first_food(s.w), self.first_food(alone) + 2 * s.w.hz)
                s.run(60)
                self.assertGreaterEqual(s.player.totals["delivered"][1], LOAD)
                self.assert_clean(s.w)

    def test_a_normal_gather_trip_is_kept_too(self):
        s = self.scene(direct=False)
        s.until(lambda: events(s.w, "constructed"))
        self.assertEqual([e["builder"] for e in events(s.w, "foundation")], [s.wood])
        self.assertIsNotNone(self.first_food(s.w))
        self.assert_clean(s.w)

    def test_a_real_idle_worker_builds_for_both(self):
        s = self.scene(extra=1)
        s.until(lambda: events(s.w, "constructed"))
        self.assertEqual([e["builder"] for e in events(s.w, "foundation")], s.idle)
        s.run(40)
        self.assertGreater(s.player.totals["delivered"][0], 0)
        self.assertGreater(s.player.totals["delivered"][1], 0)
        self.assert_clean(s.w)

    def test_a_saved_mixed_recovery_continues_identically(self):
        s = self.scene()
        s.run(6)
        w, bot = deepcopy((s.w, s.bot))
        s.run(90)
        run(w, {1: bot}, interval=3, until=s.w.tick / s.w.hz)
        self.assertEqual((w.checksum(), w.events), (s.w.checksum(), s.w.events))


if __name__ == "__main__":
    unittest.main()
