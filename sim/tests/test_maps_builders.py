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
    def opening(self, body=VISIT, *, origin=(10.5, 9.5), reveal=False, water=()):
        grid = Grid(tuple("".join("~" if (x, y) in water else "." for x in range(49)) for y in range(35)))
        w = World(grid, [Slot(1, stock=(0, 25, 0, 0)), Slot(2)], hz=2,
                  systems={"construction": {}}, limit_s=100)
        for p, xy in STARTS.items():
            w.spawn(p, "town_center", xy)
        uid = w.spawn(1, "villager", origin)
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

    def test_only_remembered_buildings_obstruct_fixed_map_placements(self):
        for kind in ("house", "scout"):
            w, ai, uid = self.opening(body=VISIT.replace("(disable-self)", ""))
            contact = w.spawn(2, kind, SITE if kind == "house" else (22.5, 14.5))
            observer = w.spawn(1, "scout", (19.5, 14.5))
            fog.refresh(w, {1: ai})
            self.assertIn(kind, {e.kind for e in w.observe(1).visible})
            w.kill(w.units[observer], 0)
            w.step({})
            view = w.observe(1)
            self.assertFalse(view.visible)
            self.assertIn(kind, {e.kind for e in view.memory})
            before = view.stock
            orders = self.scan(w, ai)
            if kind == "scout":
                self.assertEqual([o.verb for o in orders if o.actor == uid], ["move"])
                continue
            self.assertFalse(orders)
            self.assertFalse(ai.state.memory.get("approaches"))
            # The referee knows it disappeared, the remote builder does not.
            w.kill(w.units[contact], 0)
            w.step({})
            self.assertFalse(self.scan(w, ai))
            self.assertEqual(w.observe(1).stock, before)
            self.assertIn(kind, {e.kind for e in w.observe(1).memory})
            w.spawn(1, "scout", (19.5, 14.5))
            w.step({})
            orders = self.scan(w, ai)
            self.assertNotIn(kind, {e.kind for e in w.observe(1).memory})
            self.assertEqual([o.verb for o in orders if o.actor == uid], ["move"])
            self.assertIn(uid, ai.state.memory["approaches"])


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

    def stalled_on_water(self, *, cover_site=False):
        # The endpoint is unknown and looks like ordinary land. The referee
        # accepts the exact move but cannot give it a physical path.
        goal = self.original_goal()
        cells = {tuple(map(int, goal))}
        if cover_site:
            cells.update(Grid.footprint(SITE, 2))
        w, ai, uid = self.opening(water=cells)
        first, = self.scan(w, ai)
        self.assertEqual(first.point, goal)
        self.assertTrue(ai.seat.grid.allows(goal, "land"))
        self.assertFalse(w.routes[1].allows(goal, "land"))
        until = ai.state.memory["approaches"][uid][3]
        origin = w.units[uid].pos
        w.step({1: [first]})
        for _ in range(3*w.hz-1):
            self.assertFalse(self.scan(w, ai))
            w.step()
        self.assertEqual(w.units[uid].pos, origin)
        leg, = self.scan(w, ai)
        self.assertEqual(leg.verb, "move")
        self.assertNotEqual(leg.point, goal)
        x, y = map(int, leg.point)
        self.assertEqual(ai.seat.grid.explored[y][x], "1")
        self.assertEqual(ai.seat.grid.explored[int(goal[1])][int(goal[0])], "0")
        self.assertTrue(w.routes[1].route(origin, leg.point, "land", 0))
        self.assertEqual(ai.state.memory["approaches"][uid], ("house", SITE, leg.point, until, False))
        self.assertEqual(w.observe(1).stock[1], 25)
        w.step({1: [leg]})
        return w, ai, uid, leg

    def test_unexplored_water_uses_visible_waypoints_and_charges_only_once(self):
        w, ai, uid, _ = self.stalled_on_water()
        self.finish(w, ai)
        self.assertNotIn("approach_watches", ai.state.memory)
        self.assertNotIn("approach_serials", ai.state.memory)

    def test_flooded_lot_releases_reservation_without_moving_the_site(self):
        w, ai, uid, _ = self.stalled_on_water(cover_site=True)
        for _ in range(80):
            orders = self.scan(w, ai)
            self.assertFalse(any(o.verb == "build" for o in orders))
            w.step({1: orders})
            if ("build", "house", "site_obstructed") in ai.blocked:
                break
        else:
            self.fail("builder should have discovered water at the building site")
        self.assertEqual(w.units[uid].order.verb, "idle")
        self.assertEqual(w.observe(1).stock[1], 25)
        self.assertFalse(any(k.startswith("approach") for k in ai.state.memory))

    def test_client_reissued_waypoint_is_never_taken_over(self):
        w, ai, uid, leg = self.stalled_on_water()
        w.step({1: [leg]})
        self.assertFalse(self.scan(w, ai))
        self.assertIn(("build", "house", "builder_reassigned"), ai.blocked)
        self.assertNotIn(uid, ai.site_orders)
        self.assertEqual(w.units[uid].order, leg)
        self.assertNotIn("approach_watches", ai.state.memory)
        self.assertEqual(w.observe(1).stock[1], 25)

    def test_probing_keeps_expiry_and_sight_across_a_branch(self):
        from copy import deepcopy
        w, ai, uid, _ = self.stalled_on_water()
        deadline = ai.state.memory["approaches"][uid][3]
        other = deepcopy(ai)
        for _ in range(80):
            orders = self.scan(w, ai)
            self.assertEqual(orders, self.scan(w, other))
            self.assertEqual(ai.seat.grid.explored, other.seat.grid.explored)
            self.assertEqual(ai.state.memory, other.state.memory)
            pending = ai.state.memory.get("approaches", {}).get(uid)
            if not pending:
                self.assertEqual([o.verb for o in orders], ["build"])
                break
            self.assertEqual(pending[3], deadline)
            w.step({1: orders})
        else:
            self.fail("worker did not return to the original site")

    def test_probe_respects_expiry_and_releases_impossible_detours_early(self):
        for remaining, reason in [(0, "approach_expired"), (1500, "approach_too_far")]:
            with self.subTest(remaining=remaining):
                w, ai, uid, _ = self.stalled_on_water()
                pending = ai.state.memory["approaches"]
                until = w.tick*1000//w.hz + remaining
                pending[uid] = (*pending[uid][:3], until, pending[uid][-1])
                orders = self.scan(w, ai)
                self.assertEqual(orders, (Order(uid, "idle"),))
                self.assertIn(("build", "house", reason), ai.blocked)
                self.assertNotIn("approach_watches", ai.state.memory)
                self.assertEqual(w.observe(1).stock[1], 25)

    def test_centre_in_sight_requires_survey_before_spending(self):
        # The near edge is inside the worker's sight, the opposite corner isn't.
        sample, _, uid = self.opening()
        sight = sample.spec(sample.units[uid]).sight
        origin = (SITE[0]+sight-.1, SITE[1]-.1)
        corner = (SITE[0]-.5, SITE[1]-.5)
        first_orders = []
        for has_tree in (True, False):
            w, ai, uid = self.opening(origin=origin)
            if has_tree:
                w.resource("wood", corner, 100, blocks=True)
            first, = self.scan(w, ai)
            first_orders.append(first)
            self.assertEqual(first.verb, "move")
            self.assertEqual(ai.seat.grid.explored[int(corner[1])][int(corner[0])], "0")
            self.assertEqual(ai.seat.grid.explored[int(first.point[1])][int(first.point[0])], "1")
            self.assertLessEqual(dist(first.point, corner), sight)
            due = ai.state.memory["approaches"][uid][3]
            self.assertEqual(w.observe(1).stock[1], 25)
            w.step({1: [first]})
            for _ in range(25):
                moves = self.scan(w, ai)
                if uid not in ai.site_orders or any(o.verb == "build" for o in moves):
                    break
                self.assertEqual(ai.state.memory["approaches"][uid][3], due)
                w.step({1: moves})
            else:
                self.fail("worker did not finish surveying the footprint")
            self.assertEqual(ai.seat.grid.explored[int(corner[1])][int(corner[0])], "1")
            if has_tree:
                self.assertIn(("build", "house", "site_obstructed"), ai.blocked)
                self.assertFalse(any(o.verb == "build" for o in moves))
            else:
                self.assertTrue(all(ai.seat.grid.explored[y][x] == "1"
                                    for x, y in w.grid.footprint(SITE, 2)))
                self.assertEqual([(o.verb, o.item, o.point) for o in moves], [("build", "house", SITE)])
            w.step({1: moves})
            w.advance(until=110)
            self.assertFalse(any(e["event"] == "rejected" for e in w.events))
            self.assertEqual(w.observe(1).stock[1], 25 if has_tree else 0)
            self.assertEqual(sum(u.finished and u.kind == "house" for u in w.observe(1).own),
                             int(not has_tree))
        self.assertEqual(*first_orders)

    def test_client_can_take_over_a_survey_even_at_the_same_coordinate(self):
        sample, _, uid = self.opening()
        sight = sample.spec(sample.units[uid]).sight
        w, ai, uid = self.opening(origin=(SITE[0]+sight-.1, SITE[1]-.1))
        first, = self.scan(w, ai)
        self.assertEqual(first.verb, "move")
        w.step({1: [first]})
        w.step({1: [first]})
        self.assertFalse(self.scan(w, ai))
        self.assertIn(("build", "house", "builder_reassigned"), ai.blocked)
        self.assertNotIn("approaches", ai.state.memory)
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
