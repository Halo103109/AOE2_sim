"""A fixed opening can carry a public tree target through a TC production queue."""
from copy import deepcopy
from math import dist
from unittest import TestCase

from sim import Grid, Order, Slot, World
from sim.economy import audit
from sim.maps import fog
from sim.match import openings
from sim.per import Seat
from sim.per.host_controller import HostController
from sim.tests.test_host_vm import script


POINT = (10.5, 9.5)
WOOD = "(up-find-resource c: wood c: 1) (up-target-objects 0 action-gather -1 -1)"
GROUND = ("(set-strategic-number 292 5) (set-goal 11 10) (set-goal 12 9) "
          "(up-target-point 11 action-gather -1 -1)")


class MapTreeMoveTest(TestCase):
    """Point movement must not manufacture a harvest order from a tree cell."""

    def scene(self, *, fixed=True, action="1", trees=((12, 9),), origin=(9.5, 9.5),
              kind="villager", target=None, facing=1, scout=None):
        grid = Grid.plain(32, 24)
        target = target or (12, 9)
        w = World(grid, [Slot(1, facing=facing), Slot(2)], hz=2, limit_s=90)
        home, away = (6, 8), (28, 19)
        uid = w.spawn(1, kind, origin)
        if scout is not None:
            w.spawn(1, "scout", scout)
        for i, j in trees:
            w.resource("wood", (i+.5, j+.5), 130, blocks=True)
        seat = Seat(1, grid.rows, {1: home, 2: away}, facing=facing)
        if fixed:
            seat.grid = fog.empty(w)
        body = (f"(defrule (true) => (up-full-reset-search) (up-find-local c: {kind} c: 1) "
                f"(set-strategic-number 292 5) (set-goal 11 {target[0]}) (set-goal 12 {target[1]}) "
                f"(up-target-point 11 {action} -1 -1) (disable-self))")
        policy = HostController(script(body), seat, rules=w.rules, allow_approximate=True)
        self.addCleanup(audit, w)
        view = w.observe(1)
        if fixed:
            fog.refresh(w, {1: policy})
        return w, uid, policy, policy(view)

    def test_idle_worker_walks_to_known_edge_and_does_not_chop(self):
        w, uid, ai, orders = self.scene()
        self.assertEqual(orders, (Order(uid, "move", point=(11.5, 9.5)),))
        self.assertIn("order:fixed-tree-edge", ai.state.approximations)
        w.step({1: orders})
        w.advance(until=30)
        self.assertEqual(w.units[uid].order.verb, "idle")
        self.assertLessEqual(dist(w.units[uid].pos, (11.5, 9.5)), 1e-8)
        self.assertFalse(w.units[uid].cargo)
        self.assertFalse(any(w.players[1].totals.get("collected", ())))
        self.assertIn((12, 9), w.grid.forest)

    def test_thick_wood_stops_at_seen_rim_within_sight(self):
        trees = [(x, y) for x in range(11, 14) for y in range(8, 11)]
        w, uid, ai, orders = self.scene(trees=trees)
        self.assertEqual(orders, (Order(uid, "move", point=(10.5, 9.5)),))
        goal = orders[0].point
        self.assertEqual(ai.seat.grid.explored[9][10], "1")
        self.assertLessEqual(dist(goal, (12.5, 9.5)), w.rules.types["villager"].sight)
        w.step({1: orders})
        w.advance(until=30)
        self.assertEqual(w.units[uid].order.verb, "idle")
        self.assertLessEqual(dist(w.units[uid].pos, goal), 1e-8)
        self.assertFalse(any(w.players[1].totals.get("collected", ())))

    def test_only_fixed_land_worker_point_movement_changes(self):
        for opts in (dict(fixed=False), dict(origin=(2.5, 2.5)), dict(trees=()),
                     dict(kind="militia"), dict(action="0")):
            with self.subTest(options=opts):
                _, uid, ai, orders = self.scene(**opts)
                self.assertEqual(orders, (Order(uid, "move", point=(12.5, 9.5)),))
                self.assertNotIn("order:fixed-tree-edge", ai.state.approximations)

    def test_no_known_route_is_reported_without_redirecting_to_harvest(self):
        ring = [(x, y) for x in range(1, 4) for y in range(8, 11) if (x, y) != (2, 9)]
        w, uid, ai, orders = self.scene(origin=(2.5, 9.5), scout=(13.5, 12.5),
                                        trees=[(12, 9), *ring])
        self.assertIn((12, 9), ai.seat.grid.forest)
        self.assertIn("order:fixed-tree-edge", ai.state.approximations)
        self.assertIn(("up-target-point", "1", "no_eligible_direct_order"), ai.blocked)
        self.assertFalse(orders)
        self.assertEqual(w.units[uid].order.verb, "idle")

    def test_blocked_approach_is_walkable_and_mirrored(self):
        for face in (1, -1):
            with self.subTest(facing=face):
                x = 12 if face == 1 else 19
                origin = (x+.5-3*face, 9.5)
                w, uid, ai, orders = self.scene(facing=face, origin=origin, target=(x, 9),
                                               trees=((x, 9), (x-face, 9)))
                order, = orders
                self.assertEqual(order.verb, "move")
                a, b = map(int, order.point)
                self.assertNotIn((a, b), w.grid.forest)
                self.assertEqual(ai.seat.grid.explored[b][a], "1")
                self.assertTrue(w.routes[1].route(origin, order.point, "land", 0))
                if face == 1:
                    expected = (32-order.point[0], order.point[1])
                else:
                    self.assertEqual(order.point, expected)


class MapRallyTest(TestCase):
    def scene(self, *, fixed=True, body=WOOD, amount=130, parallel=True):
        grid = Grid.plain(36, 27)
        systems = {"construction": {"independent_rally": parallel}}
        w = World(grid, [Slot(1, stock=(250, 150, 0, 0)), Slot(2)], hz=2, systems=systems)
        home, away = (5, 7), (30, 20)
        tc = w.spawn(1, "town_center", home)
        w.spawn(2, "town_center", away)
        # Allocate the referee's first node in fog. Only the second is public.
        w.resource("wood", (26.5, 20.5), 180, blocks=True)
        tree = w.resource("wood", POINT, amount, blocks=True)
        seat = Seat(1, grid.rows, {1: home, 2: away})
        if fixed:
            w.construction.wood_rallies = {}
            seat.grid = fog.empty(w)
        p = script("(defrule (true) => (up-full-reset-search)"
                   " (up-find-local c: town-center c: 1) " + body + " (disable-self))")
        ai = HostController(p, seat, rules=w.rules, allow_approximate=True,
                            book=dict(openings(), systems=systems))
        if fixed:
            fog.refresh(w, {1: ai})
        self.addCleanup(audit, w)
        orders = ai(w.observe(1))
        return w, tc, tree, ai, orders

    def test_direct_object_is_a_local_handle_and_produces_a_real_delivery(self):
        w, tc, tree, ai, orders = self.scene()
        self.assertEqual(orders, (Order(tc, "rally", -1, POINT),))
        self.assertNotEqual(tree, -1)
        self.assertEqual(w.resource_handle(1, tree), -1)
        self.assertNotIn("order:rally-object-position", ai.state.approximations)
        replies = w.issue({1: [*orders, Order(tc, "train", item="villager")]})
        self.assertFalse(any(reason for _, _, reason in replies))
        self.assertEqual(w.construction.state()["wood_rallies"][str(tc)], [1, tree])
        w.advance(until=54)
        worker, = (v for v in w.observe(1).own if v.kind == "villager")
        self.assertEqual(worker.order, Order(worker.id, "gather", -1))
        self.assertEqual(w.units[worker.id].order.target, tree)
        self.assertNotIn(worker.id, w.commanded)
        w.advance(until=210)
        self.assertGreater(w.players[1].totals["delivered"][1], 0)
        self.assertLess(w.nodes[tree].amount, 130)
        self.assertEqual(next(iter(w.nodes.values())).amount, 180)

    def test_single_channel_queue_keeps_the_target_without_stealing_the_train_slot(self):
        w, tc, tree, _, orders = self.scene(parallel=False)
        self.assertEqual(orders, (Order(tc, "rally", -1, POINT),))
        recruit = Order(tc, "train", item="villager")
        self.assertEqual([row[2] for row in w.issue({1: [*orders, recruit]})],
                         ["conflict", "conflict"])
        self.assertNotIn("wood_rallies", w.construction.state())
        self.assertFalse(w.issue({1: orders})[0][2])
        w.step()
        self.assertFalse(w.issue({1: [recruit]})[0][2])
        w.advance(until=54)
        worker, = (v for v in w.observe(1).own if v.kind == "villager")
        self.assertEqual(worker.order, Order(worker.id, "gather", -1))
        self.assertEqual(w.units[worker.id].order.target, tree)
        w.advance(until=210)
        self.assertGreater(w.players[1].totals["delivered"][1], 0)


    def test_ground_click_and_ordinary_script_keep_point_orders(self):
        for params in ({"body": GROUND}, {"fixed": False}):
            with self.subTest(params=params):
                w, tc, _, _, orders = self.scene(**params)
                self.assertEqual(orders, (Order(tc, "rally", point=POINT),))
                w.issue({1: orders})
                w.issue({1: [Order(tc, "train", item="villager")]})
                w.advance(until=54)
                worker, = (v for v in w.observe(1).own if v.kind == "villager")
                self.assertEqual(worker.order, Order(worker.id, "move", point=POINT))
                self.assertNotIn("wood_rallies", w.construction.state())

    def test_same_point_replaces_resource_and_clear_does_not_reuse_it(self):
        w, tc, _, _, orders = self.scene()
        w.issue({1: orders})
        clone = deepcopy(w)
        clone.issue({1: [Order(tc, "rally", point=POINT)]})
        self.assertNotEqual(w.checksum(), clone.checksum())
        self.assertNotIn("wood_rallies", clone.construction.state())
        self.assertIn("wood_rallies", w.construction.state())
        w.issue({1: [Order(tc, "rally")]})
        self.assertFalse(w.construction.state()["rally"])
        self.assertNotIn("wood_rallies", w.construction.state())
        w.issue({1: [Order(tc, "train", item="villager")]})
        w.advance(until=54)
        worker, = (v for v in w.observe(1).own if v.kind == "villager")
        self.assertEqual(worker.order.verb, "idle")

    def test_unknown_or_displaced_handle_cannot_supplant_existing_rally(self):
        w, tc, _, _, orders = self.scene()
        w.issue({1: orders})
        before = w.construction.state()
        for handle, point in [(-2, (26.5, 20.5)), (-1, (26.5, 20.5)), (1, POINT), (-1, None)]:
            row, = w.issue({1: [Order(tc, "rally", handle, point)]})
            self.assertEqual(row[2], "unknown_resource")
            self.assertEqual(w.construction.state(), before)
        w.kill(w.units[tc], 0, reason="retired")
        self.assertNotIn("wood_rallies", w.construction.state())

    def test_known_exhaustion_does_not_rally_new_workers_into_a_stump(self):
        w, tc, tree, _, orders = self.scene(amount=1)
        cutter = w.spawn(1, "villager", (9.5, 9.5))
        w.step({1: [*orders, Order(cutter, "gather", -1), Order(tc, "train", item="villager")]})
        w.advance(until=58)
        self.assertEqual(w.nodes[tree].amount, 0)
        latest, = (v for v in w.observe(1).own if v.kind == "villager" and v.id != cutter)
        self.assertEqual(latest.order.verb, "idle")
        self.assertEqual(w.players[1].totals["collected"][1], 1)
