"""A fixed opening can carry a public tree target through a TC production queue."""
from collections import Counter
from copy import deepcopy
from math import dist
from unittest import TestCase, mock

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


class BoardEvents(TestCase):
    def test_board_rejection_samples_before_step_and_keeps_first_of_each_kind(self):
        from types import SimpleNamespace
        from sim.maps.diagnostics import _record_rejection, _unit_before_tick

        row = dict(rejected=0, firstRejection=None, boardRejections=0, firstBoardRejection=None)
        host = SimpleNamespace(kind="town_center", owner=1, pos=(29, 14), returning=False,
                               builders_needed=2, capacity_used=0, blocked=0)
        before = {3: (1, (31, 13), False, "villager", 0, 0, ()), 7: _unit_before_tick(host)}
        host.builders_needed = 0
        host.capacity_used = 1
        order = dict(event="rejected", tick=104, actor=3, owner=1, target=7, verb="board", reason="cannot_board")
        _record_rejection(row, dict(order, tick=99, verb="build", reason="occupied"), before)
        _record_rejection(row, order, before)
        _record_rejection(row, dict(order, tick=106, reason="conflict"), before)
        self.assertEqual(row["firstRejection"]["tick"], 99)
        self.assertEqual((row["rejected"], row["boardRejections"]), (3, 2))
        self.assertEqual(row["firstBoardRejection"],
                         dict(tick=104, reason="cannot_board", actor=dict(id=3, kind="villager", pos=(31, 13)),
                              target=dict(id=7, kind="town_center", pos=(29, 14), buildersNeeded=2, capacityUsed=0)))

    def test_unknown_and_other_seat_board_targets_are_indistinguishable(self):
        from sim.maps.diagnostics import _record_rejection

        other = {8: (2, (24, 26), False, "transport", 0, 4)}
        for target in (8, 9):
            row = dict(rejected=0, firstRejection=None, boardRejections=0, firstBoardRejection=None)
            order = dict(tick=12, verb="board", owner=1, actor=8, target=target, reason="unavailable")
            _record_rejection(row, order, other)
            self.assertEqual(row["firstBoardRejection"], dict(tick=12, reason="unavailable"))


class DeliveryEvents(TestCase):
    def test_repeating_drop_is_not_a_second_physical_deposit(self):
        from sim.maps.diagnostics import _record_economy

        row = dict(acceptedByVerb=Counter(), deliveryEvents=Counter(), dropsAlreadyReturning=0,
                   firstDelivery=None, lastDeliveryTick=None, delivered=[0]*4)
        scans = {2: row}
        order = dict(event="accepted", owner=2, actor=9, verb="drop")
        _record_economy(scans, order, {9: (2, (4, 9), False)})
        _record_economy(scans, order, {9: (2, (3, 9), True)})
        _record_economy(scans, dict(order, event="rejected"), {9: (2, (3, 9), True)})
        self.assertEqual(row["acceptedByVerb"], {"drop": 2})
        self.assertEqual(row["dropsAlreadyReturning"], 1)
        self.assertIsNone(row["firstDelivery"])
        self.assertFalse(any(row["delivered"]))
        for tick, amount in ((15, 4), (95, 20)):
            event = dict(event="delivery", actor=9, tick=tick, resource="food", amount=amount)
            _record_economy(scans, event, {9: (2, (2, 9), True)})
        self.assertEqual(row["firstDelivery"], dict(tick=15, resource="food", amount=4))
        self.assertEqual(row["lastDeliveryTick"], 95)
        self.assertEqual(row["delivered"], [24, 0, 0, 0])
        self.assertEqual(row["deliveryEvents"], {"food": 2})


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

    def tracked_scene(self, *, receipt="real", **args):
        w, uid, policy, orders = self.scene(**args)
        rows = w.issue({1: orders})
        if receipt == "legacy":
            rows = [tuple(row) for row in rows]
        if receipt != "missing":
            policy.acknowledge(w.tick, rows)
        return w, uid, policy, orders

    def track(self, w, policy, until):
        extra = []
        while w.tick < until:
            w.step()
            if w.tick % 2:
                continue
            view = w.observe(1)
            fog.refresh(w, {1: policy})
            orders = policy(view)
            policy.acknowledge(w.tick, w.issue({1: orders}))
            extra += [(w.tick, o) for o in orders]
        return extra

    def test_blind_order_reaches_revealed_tree_edge_without_harvesting(self):
        for face in (1, -1):
            x = 12 if face == 1 else 19
            origin = x+.5-9*face, 9.5
            w, uid, policy, initial = self.tracked_scene(facing=face, origin=origin, target=(x, 9),
                                                         trees=((x, 9),))
            self.assertNotIn((x, 9), policy.seat.grid.forest)
            self.assertEqual(initial, (Order(uid, "move", point=(x+.5, 9.5)),))
            self.assertFalse(self.track(w, policy, 6))
            self.assertNotEqual(w.units[uid].pos, origin)
            branch, copy_ai = deepcopy((w, policy))
            extra = self.track(w, policy, 56)
            self.assertEqual(extra, self.track(branch, copy_ai, 56))
            self.assertEqual(w.checksum(), branch.checksum())
            tick, order = extra[0]
            self.assertGreaterEqual(tick, 12)
            self.assertEqual(order, Order(uid, "move", point=(x+.5-face, 9.5)))
            self.assertEqual(len(extra), 1)
            self.assertEqual(w.units[uid].pos, order.point)
            self.assertEqual(w.units[uid].order.verb, "idle")
            self.assertNotIn("point_moves", policy.state.memory)
            self.assertIn("order:fixed-tree-stall", policy.state.approximations)
            self.assertFalse(w.players[1].totals.get("collected"))

    def test_no_ownership_from_missing_serial_or_reissued_identical_client_move(self):
        for receipt in ("legacy", "missing", "real"):
            w, uid, policy, orders = self.tracked_scene(receipt=receipt, origin=(3.5, 9.5))
            if receipt == "real":
                w.step()
                w.issue({1: orders})
            self.assertFalse(self.track(w, policy, 44))
            self.assertNotIn("point_moves", policy.state.memory)
            self.assertNotIn("order:fixed-tree-stall", policy.state.approximations)
            self.assertEqual(w.units[uid].order, orders[0])

    def test_public_forest_cut_releases_move_to_empty_ground(self):
        # The empty point only becomes surrounded after the scout sees all eight trees.
        trees = [(x, y) for x in range(19, 22) for y in range(8, 11) if (x, y) != (20, 9)]
        w, uid, policy, _ = self.tracked_scene(origin=(3.5, 9.5), target=(20, 9), trees=trees)
        self.assertFalse(self.track(w, policy, 6))
        w.spawn(1, "scout", (22.5, 9.5))
        extra = self.track(w, policy, 40)
        self.assertEqual([o for _, o in extra], [Order(uid, "idle")])
        self.assertFalse(w.units[uid].cargo)
        self.assertNotIn("point_moves", policy.state.memory)

    def test_known_cut_can_release_an_unseen_goal_without_reading_its_cell(self):
        traces = []
        for surprise in ([], [(25, 9)]):
            trees = [(11, y) for y in range(24)] + surprise
            w, uid, policy, _ = self.tracked_scene(origin=(3.5, 9.5), target=(25, 9), trees=trees)
            self.assertFalse(self.track(w, policy, 6))
            for y in (2.5, 8.5, 14.5, 20.5):
                w.spawn(1, "scout", (9.5, y))
            trace = self.track(w, policy, 36)
            self.assertEqual([o for _, o in trace], [Order(uid, "idle")])
            self.assertEqual(policy.seat.grid.explored[9][25], "0")
            self.assertNotIn((25, 9), policy.seat.grid.forest)
            self.assertEqual(w.units[uid].order.verb, "idle")
            traces.append((trace, w.observe(1)))
        self.assertEqual(*traces)

    def test_a_missing_last_gap_in_the_observed_forest_is_not_a_proven_cut(self):
        # The worker has seen a local wall. Unknown ground could contain a route.
        trees = [(11, y) for y in range(24)]
        w, uid, policy, _ = self.tracked_scene(origin=(3.5, 9.5), target=(25, 9), trees=trees)
        self.assertFalse(self.track(w, policy, 20))
        self.assertEqual(policy.seat.grid.explored[9][25], "0")
        self.assertLess(len(policy.seat.grid.forest), 24)
        self.assertNotIn("order:fixed-tree-stall", policy.state.approximations)
        self.assertEqual(w.units[uid].order.verb, "move")

    def test_short_blind_task_drifting_away_along_a_forest_returns_to_script(self):
        traces = []
        for unseen in ([], [(16, 5)]):
            trees = [(11, y) for y in range(23)] + unseen
            w, uid, ai, moves = self.tracked_scene(origin=(9.5, 5.5), target=(16, 5), trees=trees)
            self.assertFalse(self.track(w, ai, 26))
            self.assertIn(uid, ai.state.memory["point_moves"])
            self.assertEqual(w.units[uid].order, moves[0])
            prior = w.units[uid].pos
            other, fork = deepcopy((w, ai))
            orders = self.track(w, ai, 60)
            self.assertEqual([o for _, o in orders], [Order(uid, "idle")])
            self.assertNotEqual(prior, w.units[uid].pos)
            self.assertGreater(dist(w.units[uid].pos, moves[0].point), 12)
            self.assertEqual(ai.seat.grid.explored[5][16], "0")
            self.assertNotIn("point_moves", ai.state.memory)
            self.assertIn("order:fixed-forest-detour", ai.state.approximations)
            self.assertNotIn("order:fixed-tree-stall", ai.state.approximations)
            self.assertFalse(w.players[1].totals.get("collected"))
            self.assertEqual(orders, self.track(other, fork, 60))
            self.assertEqual(w.checksum(), other.checksum())
            traces.append((orders, w.observe(1)))
        self.assertEqual(*traces)

    def test_long_exploration_and_identical_client_reissue_keep_the_detour(self):
        for x, reissue in ((20, False), (16, True)):
            w, uid, ai, moves = self.tracked_scene(origin=(9.5, 5.5), target=(x, 5),
                                                    trees=[(11, y) for y in range(23)])
            self.assertFalse(self.track(w, ai, 12))
            if reissue:
                w.issue({1: moves})
            self.assertFalse(self.track(w, ai, 58))
            self.assertEqual(w.units[uid].order, moves[0])
            self.assertNotIn("order:fixed-forest-detour", ai.state.approximations)
            self.assertEqual(ai.seat.grid.explored[5][x], "0")
            self.assertEqual(uid in ai.state.memory.get("point_moves", {}), not reissue)

    def test_revealed_goal_keeps_the_long_way_round(self):
        w, uid, ai, moves = self.tracked_scene(origin=(9.5, 5.5), target=(16, 5),
                                               trees=[(11, y) for y in range(23)])
        self.assertFalse(self.track(w, ai, 12))
        w.spawn(1, "scout", (17.5, 5.5))
        self.assertFalse(self.track(w, ai, 58))
        self.assertEqual(ai.seat.grid.explored[5][16], "1")
        self.assertNotIn("order:fixed-forest-detour", ai.state.approximations)
        self.assertEqual(w.units[uid].order, moves[0])

    def test_unrelated_known_trees_do_not_cancel_a_valid_route(self):
        w, uid, policy, _ = self.tracked_scene(origin=(3.5, 9.5), trees=((3, 10),))
        self.assertFalse(self.track(w, policy, 50))
        self.assertEqual(w.units[uid].pos, (12.5, 9.5))
        self.assertNotIn("point_moves", policy.state.memory)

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


class PointPaths(TestCase):
    def test_same_cell_exact_endpoint_and_independent_mutable_lists(self):
        g = Grid([".......", "..###..", "......."])
        paths = {}
        with mock.patch.object(g, "route", wraps=g.route) as route:
            # Integer and float tuples compare equal but serialize differently.
            a = g.point_route((.1, 1.4), (6., 1.), "land", 1, paths)
            self.assertTrue(a)
            a.clear()
            end = (6, 1)
            b = g.point_route((.6, 1.1), end, "land", 1, paths)
            self.assertIs(b[-1], end)
            self.assertIs(type(b[-1][0]), int)
            self.assertEqual(route.call_count, 1)
            b.pop(0)
            self.assertEqual(g.point_route((.6, 1.1), end, "land", 1, paths),
                             Grid.route(g, (.6, 1.1), end, "land", 0., 1))
            self.assertEqual(route.call_count, 1)
            # A legal one-node path in the starting cell is not a cache miss.
            first = g.point_route((.1, 1.4), (.4, 1.7), "land", 1, paths)
            second = g.point_route((.6, 1.1), (.4, 1.7), "land", 1, paths)
            self.assertEqual(first, [(.4, 1.7)])
            self.assertEqual(first, second)
            self.assertIsNot(first, second)
            self.assertEqual(route.call_count, 2)

    def test_blocked_results_do_not_cross_layer_revision_or_movement_type(self):
        a, b = Grid.plain(5, 1), Grid.plain(5, 1)
        a.set_forest({(2, 0)})
        b.set_forest({(0, 0)})
        self.assertEqual(a.revision, b.revision)
        paths = {}
        start, end = (1.5, .5), (4.5, .5)
        with mock.patch.object(a, "route", wraps=a.route) as route:
            self.assertEqual(a.point_route(start, end, "land", 1, paths), [])
            self.assertEqual(a.point_route(start, end, "land", 1, paths), [])
            self.assertEqual(route.call_count, 1)
            self.assertTrue(b.point_route(start, end, "land", 1, paths))
            a.set_forest(())
            self.assertTrue(a.point_route(start, end, "land", 1, paths))
            self.assertFalse(a.point_route(start, end, "water", 1, paths))
            self.assertTrue(a.point_route(start, end, "land", -1, paths))
            self.assertTrue(a.point_route((2.1, .2), end, "land", 1, paths))
            self.assertTrue(a.point_route(start, (4.6, .5), "land", 1, paths))
            self.assertEqual(route.call_count, 6)
            self.assertTrue(a.point_route(start, list(end), "land", 1, paths))
            self.assertEqual(route.call_count, 7)

    def test_cache_bound_keeps_later_queries_exact(self):
        g = Grid.plain(7, 7)
        paths = {}
        for i in range(156):
            start = (.55, .25)
            end = (5+i/200, 6.75)
            self.assertEqual(g.point_route(start, end, "land", 1, paths), g.route(start, end, "land", 0.))
        self.assertEqual(len(paths), 128)
        g = Grid.plain(530, 1)
        start, end = (.25, .25), (520.75, .5)
        paths = {}
        self.assertEqual(g.point_route(start, end, "land", 1, paths), g.route(start, end, "land", 0.))
        self.assertFalse(paths)

    def test_only_one_planning_pass_and_no_native_interception(self):
        g = Grid(["..........", "..........", "..#.......", "..........", ".........."])
        g.set_forest({(8, 3)})
        w = World(g, [Slot(1), Slot(2)])
        ids = [w.spawn(1, "villager", pos) for pos in ((.4, 2.4), (.6, 2.6))]
        w.spawn(2, "villager", (9.5, .5))
        layer = w.routes[1]
        orders = {1: [Order(uid, "move", point=(9., 2.5)) for uid in ids]}
        old = []
        def collect(*args):
            old.append(args[-1])
            return Grid.point_route(layer, *args)
        with mock.patch.object(layer, "point_route", side_effect=collect), \
                mock.patch.object(layer, "route", wraps=layer.route) as route:
            w.step(orders)
            self.assertEqual(len(old), 2)
            self.assertIs(old[0], old[1])
            self.assertEqual(route.call_count, 1)
            self.assertIsNot(w.units[ids[0]].path, w.units[ids[1]].path)
            for uid in ids:
                w.units[uid].path.clear()
            w.step()
            self.assertGreaterEqual(len(old), 3)
            self.assertIsNot(old[0], old[-1])
            for uid in ids:
                w.units[uid].path.clear()
            previous = len(old)
            before = route.call_count
            # Gate only the planning-pass optimisation, leaving the route
            # implementation untouched. This does not exercise a native DLL.
            with mock.patch.object(w, "_visibility", return_value=w._visibility()), \
                    mock.patch("sim.world.accelerator", return_value=object()):
                w.step()
            self.assertEqual(len(old), previous)
            self.assertGreater(route.call_count, before)
