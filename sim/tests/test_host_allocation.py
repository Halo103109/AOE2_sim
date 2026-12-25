"""Idle labor scheduling is opt-in, distinct from both script and scan helper."""
from copy import deepcopy
from unittest import TestCase

from sim import Grid, Order, Slot, World
from sim.match import Match
from sim.per import Seat
from sim.per.host_controller import HostController
from sim.per.host_probe import probe
from sim.tests.test_host_vm import script


def stop_once(food=100):
    return script(f"""
        (defrule (true) =>
          (set-strategic-number sn-food-gatherer-percentage {food})
          (up-full-reset-search)
          (up-find-local c: villager c: 10)
          (up-target-point 0 action-stop -1 -1)
          (disable-self))""")


class AllocationTests(TestCase):
    def test_interval_receipt_and_explicit_opt_in(self):
        p = stop_once()
        args = dict(seconds=1, every=4, config=Match(teams=(1, 1, 2)), seat=3)
        for rest in ({"auto_gather": False}, {"every": 1, "auto_gather": True}):
            with self.assertRaises(ValueError):
                probe(p, **(args | rest), between_scans=True)
        ref = probe(p, **args, auto_gather=True)
        self.assertFalse(ref["accepted"])
        between = probe(p, **args, auto_gather=True, between_scans=True)
        self.assertTrue(between["between_scans"])
        self.assertFalse(between["training_eligible"])
        self.assertEqual(between["accepted"], {"manager/gather": 3})
        self.assertEqual((between["scans"], between["steps"]), (1, ref["steps"]))
        self.assertEqual(between["worker_observations"], ref["worker_observations"])
        self.assertEqual(between["trace_digest"], ref["trace_digest"])
        self.assertNotEqual(between["order_digest"], ref["order_digest"])
        for plan in (stop_once(0), script("""
            (defrule (true) =>
              (up-full-reset-search) (up-find-local c: villager c: 10)
              (up-target-point 0 action-stop -1 -1))""")):
            self.assertFalse(probe(plan, **args, auto_gather=True, between_scans=True)["accepted"])

    def test_zero_shares_release_control_without_stopping_previous_work(self):
        grid = Grid.plain(32, 32)
        w = World(grid, [Slot(1), Slot(2)], hz=2)
        seat = Seat(1, grid.rows, {1: (5, 5), 2: (26, 26)})
        w.spawn(1, "town_center", (5, 5))
        worker = w.spawn(1, "villager", (8.5, 5.5))
        w.resource("wood", (12.5, 6.5), 400)
        w.resource("food", (8.5, 6.5), 100)
        ai = HostController(script("""
            (defrule (game-time == 0) => (set-strategic-number 120 100))
            (defrule (game-time == 1) => (set-strategic-number 120 0))
            (defrule (game-time == 2) => (set-strategic-number 117 100))
            (defrule (game-time == 3) => (set-strategic-number 117 0)
              (up-full-reset-search) (up-find-local c: villager c: 1)
              (up-target-point 0 action-stop -1 -1))"""),
            seat, rules=w.rules, auto_gather=True)
        first = ai(w.observe(1))
        self.assertEqual(first, (Order(worker, "gather", -1),))
        ai.acknowledge(0, w.advance({1: first}, until=1))      # control needs the receipt
        self.assertFalse(w.units[worker].cargo)
        self.assertEqual(ai(w.observe(1)), ())
        self.assertFalse(ai.assisted)
        self.assertEqual(ai.state.memory["helper_orders"][worker], first[0])
        w.step()
        self.assertEqual(ai.allocate_idle(w.observe(1)), ())
        self.assertEqual(w.units[worker].order, first[0])
        w.step()
        next_order = ai(w.observe(1))
        self.assertEqual(next_order, (Order(worker, "gather", -2),))
        ai.acknowledge(4, w.advance({1: next_order}, until=3))
        stop = ai(w.observe(1))
        self.assertEqual(stop, (Order(worker, "idle"),))
        self.assertFalse(ai.assisted)
        self.assertFalse(ai.state.memory["helper_orders"])

    def test_only_empty_idle_workers_and_no_register_updates(self):
        grid = Grid.plain(32, 32)
        w = World(grid, [Slot(1), Slot(2)], hz=2)
        seat = Seat(1, grid.rows, {1: (5, 5), 2: (26, 26)})
        w.spawn(1, "town_center", (5, 5))
        actors = [w.spawn(1, "villager", (8.5+i, 5.5)) for i in range(3)]
        w.resource("food", (8.5, 6.5), 200)
        ai = HostController(stop_once(), seat, rules=w.rules, auto_gather=True)
        self.assertEqual(ai.allocate_idle(w.observe(1)), ())
        ai(w.observe(1))
        with self.assertRaises(ValueError):
            ai.allocate_idle(w.observe(1))
        w.step({1: [Order(actors[0], "gather", -1), Order(actors[1], "move", point=(18, 8))]})
        before = deepcopy((ai.goals, ai.strategic, ai.timers, ai.last_view, ai.orders))
        issued = ai.allocate_idle(w.observe(1))
        self.assertEqual(issued, (Order(actors[2], "gather", -1),))
        self.assertEqual(before, (ai.goals, ai.strategic, ai.timers, ai.last_view, ai.orders))
        self.assertEqual(issued, ai.allocate_idle(w.observe(1)))
        self.assertEqual(w.issue({1: issued}), ((1, actors[2], ""),))
        self.assertEqual(ai.allocate_idle(w.observe(1)), ())
        with self.assertRaises(ValueError):
            ai.allocate_idle(w.observe(2))
        with self.assertRaises(TypeError):
            ai.allocate_idle(w)

    def test_protected_assignments_count_towards_labor_share_and_site_capacity(self):
        for amount, wood in ((200, 30), (10, 10)):
            grid = Grid.plain(32, 32)
            w = World(grid, [Slot(1), Slot(2)], hz=2)
            seat = Seat(1, grid.rows, {1: (5, 5), 2: (26, 26)})
            w.spawn(1, "town_center", (5, 5))
            actors = [w.spawn(1, "villager", (8.5+i, 5.5)) for i in range(4)]
            w.resource("food", (8.5, 8.5), amount)
            w.resource("wood", (9.5, 8.5), 200)
            ai = HostController(script(f"""
                (defrule (true) =>
                    (set-strategic-number sn-food-gatherer-percentage {100-wood})
                    (set-strategic-number sn-wood-gatherer-percentage {wood})
                    (disable-self))"""), seat, rules=w.rules, auto_gather=True)
            ai(w.observe(1))
            w.step({1: [Order(worker, "gather", -1) for worker in actors[:3]]})
            view = w.observe(1)
            # First three commands belong to a separate caller.
            self.assertEqual(ai.allocate_idle(view), (Order(actors[3], "gather", -2),))
            self.assertTrue(all(u.order.target == -1 for u in view.own if u.id in actors[:3]))

    def test_new_worker_after_scan_has_no_prior_script_handle(self):
        report = probe(script("""
          (defrule (true) =>
            (set-strategic-number sn-food-gatherer-percentage 100)
            (train villager) (disable-self))"""),
            every=80, seconds=30, between_scans=True, auto_gather=True)
        self.assertEqual(report["scans"], 1)
        self.assertEqual(report["accepted"]["manager/gather"], 1)
        self.assertEqual(report["accepted"]["helper/gather"], 3)
        self.assertEqual(report["accepted"]["train/villager"], 1)
        self.assertFalse(report["rejected"])
