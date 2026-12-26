"""Fixed-map PER routing. Use a real HostController, observations and physical steps."""
from math import dist
import unittest

from sim import Grid, Slot, Order, World
from sim.economy import audit
from sim.maps import fog
from sim.per import Seat
from sim.per.host_controller import HostController
from sim.tests.test_host_placement import VISIT
from sim.tests.test_host_route_flow import query
from sim.tests.test_host_vm import script


SITE = (22, 14)
STARTS = {1: (6, 9), 2: (40, 23)}


class BuilderRouteTest(unittest.TestCase):
    def opening(self, body=VISIT, *, reveal=False):
        grid = Grid.plain(49, 35)
        w = World(grid, [Slot(1, stock=(0, 25, 0, 0)), Slot(2)], hz=2,
                  systems={"construction": {}}, limit_s=100)
        for p, xy in STARTS.items():
            w.spawn(p, "town_center", xy)
        uid = w.spawn(1, "villager", (10.5, 9.5))
        if reveal:
            w.spawn(1, "scout", (19.5, 14.5))
        seat = Seat(1, grid.rows, STARTS)
        seat.grid = fog.empty(w)
        ai = HostController(script(body), seat, rules=w.rules, allow_approximate=True)
        self.addCleanup(audit, w)
        return w, ai, uid

    def scan(self, w, ai):
        view = w.observe(1)
        fog.refresh(w, {1: ai})
        return ai(view)

    def original_goal(self):
        w, ai, _ = self.opening()
        move, = self.scan(w, ai)
        self.assertEqual(move.verb, "move")
        return move.point

    def finish(self, w, ai):
        builds = []
        for _ in range(95):
            orders = self.scan(w, ai)
            builds.extend(o for o in orders if o.verb == "build")
            w.step({1: orders})
        self.assertEqual([(o.item, o.point) for o in builds], [("house", SITE)])
        self.assertEqual(w.observe(1).stock[1], 0)
        self.assertEqual(sum(u.kind == "house" and u.finished for u in w.observe(1).own), 1)
        self.assertNotIn("approaches", ai.state.memory)

    def test_known_tree_does_not_receive_a_build_approach(self):
        goal = self.original_goal()
        w, ai, uid = self.opening(reveal=True)
        w.resource("wood", goal, 100, blocks=True)
        move, = self.scan(w, ai)
        self.assertFalse(ai.seat.grid.allows(goal, "land"))
        self.assertEqual(move.verb, "move")
        self.assertNotEqual(move.point, goal)
        self.assertTrue(w.routes[1].route(w.units[uid].pos, move.point, "land", 0))
        self.assertLessEqual(dist(move.point, SITE), w.spec(w.units[uid]).sight)
        self.assertEqual(w.observe(1).stock[1], 25)
        w.step({1: [move]})
        self.finish(w, ai)

    def test_blind_until_scout_then_replan_and_charge_exactly_once(self):
        goal = self.original_goal()
        w, ai, uid = self.opening()
        w.resource("wood", goal, 100, blocks=True)
        first, = self.scan(w, ai)
        self.assertFalse(w.observe(1).resources)
        self.assertEqual(first.point, goal)
        w.step({1: [first]})
        w.spawn(1, "scout", (19.5, 14.5))
        new, = self.scan(w, ai)
        self.assertEqual((new.actor, new.verb), (uid, "move"))
        self.assertNotEqual(new.point, goal)
        self.assertTrue(w.routes[1].allows(new.point, "land"))
        self.assertEqual(w.observe(1).stock[1], 25)
        w.step({1: [new]})
        self.finish(w, ai)

    def test_client_reissued_identical_move_is_not_ours(self):
        goal = self.original_goal()
        w, ai, uid = self.opening()
        w.resource("wood", goal, 100, blocks=True)
        first = self.scan(w, ai)
        w.step({1: first})
        w.step({1: first})
        w.spawn(1, "scout", (19.5, 14.5))
        self.assertFalse(self.scan(w, ai))
        self.assertIn(("build", "house", "builder_reassigned"), ai.blocked)
        self.assertNotIn(uid, ai.site_orders)
        self.assertEqual(w.observe(1).stock[1], 25)

    def test_no_visible_staging_cell_releases_only_the_held_move(self):
        w, ai, uid = self.opening()
        sight = w.spec(w.units[uid]).sight
        cells = set(w.grid.footprint(SITE, 2))
        for p in w.grid.around(SITE, sight, "land", cells):
            w.resource("wood", p, 100, blocks=True)
        first, = self.scan(w, ai)
        w.step({1: [first]})
        w.spawn(1, "scout", (22.5, 8.5))
        w.spawn(1, "scout", (22.5, 19.5))
        w.spawn(1, "scout", (16.5, 14.5))
        w.spawn(1, "scout", (27.5, 14.5))
        orders = self.scan(w, ai)
        self.assertEqual(w.routes[1].forest, w.grid.forest)
        self.assertEqual(orders, (Order(uid, "idle"),))
        self.assertIn(("build", "house", "approach_unreachable"), ai.blocked)
        self.assertNotIn(uid, ai.site_orders)
        w.step({1: orders})
        self.assertEqual(w.units[uid].order.verb, "idle")
        self.assertEqual(w.observe(1).stock[1], 25)

    def test_point_query_matches_observed_physical_route(self):
        goal = self.original_goal()
        cell = tuple(map(int, goal))
        body = query("(up-find-local c: villager c: 1)", cell)
        w, ai, _ = self.opening(body)
        w.resource("wood", goal, 100, blocks=True)
        self.scan(w, ai)
        self.assertLess(ai.goals[71], 65535)
        w.step()
        w.spawn(1, "scout", (19.5, 14.5))
        self.scan(w, ai)
        self.assertEqual(ai.goals[71], 65535)
        self.assertEqual(ai.goals[73], 1)
        self.assertLess(ai.goals[70], 65535)
        self.assertFalse(ai.seat.grid.solid)

    def test_explored_queries_and_percentage_use_the_same_tile_centres(self):
        # An edge of the villager's sight disk, a previously scouted tile, and
        # a tile beyond all sight. Do not infer visibility at the tile corner.
        w, ai, _ = self.opening("""
          (defrule (true) =>
            (set-goal 40 15) (set-goal 41 11) (set-goal 42 30) (set-goal 43 24)
            (set-goal 44 40) (set-goal 45 30) (set-goal 46 10) (set-goal 47 9)
            (up-get-fact 38 22 80))
          (defrule (up-point-explored 40 == 0) => (set-goal 81 1))
          (defrule (up-point-explored 42 == 128) => (set-goal 82 1))
          (defrule (up-point-explored 44 == 0) => (set-goal 83 1))
          (defrule (up-point-explored 46 == 15) => (set-goal 84 1))
        """)
        scout = w.spawn(1, "scout", (30.5, 24.5))
        # Discover cells between PER passes. Moving away changes only current sight.
        observed = set()
        grid = ai.seat.grid
        for t in range(24):
            w.observe(1)
            fog.refresh(w, {1: ai})
            visible = w._visibility()
            observed.update((x, y) for y in range(grid.height) for x in range(grid.width)
                            if visible(1, (x + .5, y + .5)))
            if t < 23:
                w.step({1: [Order(scout, "move", point=(18.5, 24.5))]} if t == 0 else {})
        self.assertIn((30, 24), observed)
        self.assertNotIn((15, 11), observed)
        self.assertFalse(visible(1, (30.5, 24.5)))
        self.scan(w, ai)
        self.assertEqual([ai.goals.get(i, 0) for i in range(81, 85)], [1]*4)
        self.assertEqual(ai.goals[80], int(len(observed)*100/(grid.width*grid.height)*100))
        for y in range(grid.height):
            for x in range(grid.width):
                self.assertEqual(grid.visible_rows[y][x] == "1", visible(1, (x+.5, y+.5)))
                self.assertEqual(grid.explored[y][x] == "1", (x, y) in observed)

    def test_tangent_cells_match_world_even_just_off_a_cell_centre(self):
        # The first two coordinates come from a real DE 188329 opening with
        # Immortal in seat 2 at ticks 1890 and 2148. Test both signs of the
        # rounding error and positions far enough away to remain hidden.
        for x, y in [(113.49999998509884, 109.5), (65.50000000745058, 111.5),
                     (113.49999, 109.5), (65.50001, 111.5), (3.5, .5), (119.5, 119.5)]:
            with self.subTest(position=(x, y)):
                w = World(Grid.plain(120, 120), [Slot(1), Slot(2)], hz=2, limit_s=100)
                uid = w.spawn(2, "villager", (x, y))
                radius = w.spec(w.units[uid]).sight
                seen = w._visibility()
                grid = fog.empty(w)
                fog._observe(grid, w.grid, [(x, y, radius)], current=True)
                for j in range(120):
                    row = "".join("1" if seen(2, (i+.5, j+.5)) else "0" for i in range(120))
                    self.assertEqual(grid.visible_rows[j], row)
                    self.assertEqual(grid.explored[j], row)

    def test_visibility_boundary_never_grants_extra_terrain(self):
        actual = Grid.plain(12, 12)
        for dx in (-2**-48, 0., 2**-48):
            for dy in (-2**-48, 0., 2**-48):
                x, y, r = 5.5+dx, 5.5+dy, 5.
                grid = Grid.plain(12, 12)
                grid.explored = ("0"*12,)*12
                fog._observe(grid, actual, [(x, y, r)])
                for j in range(12):
                    for i in range(12):
                        a, b = i+.5-x, j+.5-y
                        self.assertEqual(grid.explored[j][i] == "1", a*a+b*b <= r*r,
                                         (i, j, dx, dy))

    def test_staging_avoids_buildings_and_does_not_persist_query_overlays(self):
        goal = self.original_goal()
        cell = tuple(map(int, goal))
        probe = query("(up-find-local c: villager c: 1)", cell)
        w, ai, uid = self.opening(probe + VISIT)
        w.spawn(1, "house", (cell[0]+1, cell[1]+1))
        move, = self.scan(w, ai)
        self.assertEqual(ai.goals[71], 65535)
        self.assertEqual((move.verb, move.actor), ("move", uid))
        self.assertTrue(w.routes[1].route(w.units[uid].pos, move.point, "land", 0))
        self.assertFalse(ai.seat.grid.solid)
        self.assertFalse(ai.support.grid.solid)
