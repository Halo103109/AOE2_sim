"""Local path invalidation: what a map change may and may not do to units on the move.

The real native library is optional:

    SIM_NATIVE_TEST_LIBRARY=/abs/path/libaoes_native.so python3 -m unittest sim.tests.test_path_invalidation
"""
from contextlib import contextmanager, nullcontext
import json
from math import floor
import os
from pathlib import Path
from random import Random
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sim import Grid, Order, Slot, World
from sim.economy import audit
from sim.native import use_native
from sim.per.host_snapshot import CLASSES, DERIVED
from sim.session import Session, codec, graph

LIBRARY = os.environ.get("SIM_NATIVE_TEST_LIBRARY")
LOCAL = {"navigation": {}}
RICH = (2000, 2000, 2000, 2000)


@contextmanager
def planned():
    """Count complete A* searches on any layer."""
    calls, route = [], Grid.route

    def counted(self, *args, **options):
        calls.append(args[0])
        return route(self, *args, **options)
    with patch.object(Grid, "route", counted):
        yield calls


def barrier(width=40, height=40, x=20, gap=10):
    """One wall across the map that is open only along the lower edge."""
    row, open_row = "." * x + "#" + "." * (width - x - 1), "." * width
    return Grid([row] * (height - gap) + [open_row] * gap)


def army(systems=LOCAL, *, facing=0):
    """Appendix of docs/openage-research.md: twelve knights walk around the barrier."""
    w = World(barrier(41), [Slot(1, 1, facing=facing), Slot(2, 2)], seed=1, hz=4, limit_s=900, systems=systems)

    def x(value):
        return value if facing != -1 else w.grid.width - value
    # A start on a vertical tile edge has no mirror image, so mirrored runs begin inside a tile.
    left = 4.75 if facing else 4.5
    ids = [w.spawn(1, "knight", (x(left + i % 4 * 1.5), 4.5 + i // 4 * 1.5)) for i in range(12)]
    w.issue({1: [Order(u, "move", point=(x(34.5), 6.5)) for u in ids]})
    return w, ids, x


def walk(w, ids, ticks, changes={}):
    track = []
    for k in range(ticks):
        if k in changes:
            changes[k]()
        w.step()
        for u in ids:
            if not w.grid.allows(w.units[u].pos, "land"):
                raise AssertionError(f"unit {u} stands inside an obstacle at tick {w.tick}")
        track.append([w.units[u].pos for u in ids])
    return track


def paths(w, ids):
    return [(tuple(w.units[u].path), w.units[u].path_goal, w.units[u].blocked) for u in ids]


def lone(kind="knight", start=(4.5, 10.5), goal=(30.5, 10.5), systems=LOCAL, grid=None):
    w = World(grid or Grid.plain(36, 24), [Slot(1), Slot(2)], hz=4, systems=systems)
    uid = w.spawn(1, kind, start)
    w.step({1: [Order(uid, "move", point=goal)]})
    return w, w.units[uid]


class InvalidationTests(unittest.TestCase):
    def backend(self):
        return nullcontext()

    def setUp(self):
        self.enterContext(self.backend())

    # ----- the reported defect ------------------------------------------------------
    def test_distant_houses_change_neither_searches_nor_tracks(self):
        def play(houses, systems):
            w, ids, _ = army(systems)
            add = {k: (lambda k=k: w.spawn(1, "house", (k - 5., 37.))) for k in (8, 12, 16)} if houses else {}
            with planned() as calls:
                track = walk(w, ids, 160, add)
            return len(calls), track, w

        (n0, base, _), (n1, legacy, _) = play(False, None), play(True, None)
        (n2, quiet, a), (n3, built, b) = play(False, LOCAL), play(True, LOCAL)
        self.assertEqual((n0, n1, n2, n3), (12, 48, 12, 12))
        self.assertNotEqual(legacy, base)       # the old engine is reproduced, not repaired
        self.assertEqual(quiet, base)
        self.assertEqual(built, base)
        self.assertEqual(b.routes[1].revision - a.routes[1].revision, 3)

    def test_paid_construction_far_away(self):
        def play(build):
            w = World(barrier(), [Slot(1, 1, stock=RICH), Slot(2, 2)], seed=1, hz=4, systems=LOCAL)
            ids = [w.spawn(1, "knight", (4.5 + i % 4 * 1.5, 4.5 + i // 4 * 1.5)) for i in range(12)]
            worker = w.spawn(1, "villager", (2.5, 36.5))
            orders = [Order(u, "move", point=(34.5, 6.5)) for u in ids]
            if build:
                orders.append(Order(worker, "build", point=(4, 37), item="house"))
            receipts = w.issue({1: orders})
            self.assertFalse(any(reason for *_, reason in receipts), receipts)
            with planned() as calls:
                track = walk(w, ids, 160)
            audit(w)
            return len(calls), track, w
        (n0, base, a), (n1, built, b) = play(False), play(True)
        self.assertEqual((b.counts["foundation"], b.constructed[1, "house"]), (1, 1))
        self.assertEqual(sum(a.players[1].stock) - sum(b.players[1].stock), 25)
        self.assertEqual((n1, built), (n0, base))

    # ----- a new obstacle that matters ----------------------------------------------
    def test_only_paths_through_a_new_obstacle_are_planned_again(self):
        w = World(Grid.plain(36, 24), [Slot(1), Slot(2)], hz=4, systems=LOCAL)
        ids = [w.spawn(1, "knight", (4.5, y)) for y in (4.5, 10.5, 18.5)]
        w.step({1: [Order(u, "move", point=(30.5, w.units[u].y)) for u in ids]})
        before = paths(w, ids)
        w.spawn(1, "house", (18, 10))
        with planned() as calls:
            w.step()
        after = paths(w, ids)
        self.assertEqual(len(calls), 1)         # in the same step in which the house is known
        self.assertEqual((after[0], after[2]), (before[0], before[2]))
        self.assertNotEqual(after[1], before[1])
        points = [w.units[ids[1]].pos, *after[1][0]]
        self.assertTrue(all(w.routes[1].straight(a, b, "land") for a, b in zip(points, points[1:])))
        walk(w, ids, 160)
        self.assertEqual([w.units[u].pos for u in ids], [(30.5, 4.5), (30.5, 10.5), (30.5, 18.5)])

    def test_adjacent_cells_do_not_count_but_crossed_corners_do(self):
        level, diagonal = ((4.5, 10.5), (30.5, 10.5)), ((2.5, 2.5), (20.5, 20.5))
        for (start, goal), house, kept in ((level, (18, 12), True), (level, (18, 9), True),
                                           (level, (18, 11), False), (level, (18, 10), False),
                                           (diagonal, (11, 9), False), (diagonal, (12, 9), True),
                                           (diagonal, (9, 11), False), (diagonal, (9, 12), True)):
            with self.subTest(start=start, house=house):
                w, u = lone(start=start, goal=goal)
                before = paths(w, [u.id])
                w.spawn(1, "house", house)
                w.step()
                self.assertEqual(paths(w, [u.id]) == before, kept)

    def test_obstacles_behind_the_unit_do_not_count(self):
        w, u = lone()
        walk(w, [u.id], 40)
        before = paths(w, [u.id])
        w.spawn(1, "house", (8, 10))
        w.step()
        self.assertEqual(paths(w, [u.id]), before)

    def test_range_ends_the_path_before_the_target(self):
        """Cells between the last point of a ranged approach and its target are free to build on."""
        for offset, kept in ((0, False), (1, True), (2, True)):
            with self.subTest(offset=offset):
                w = World(Grid.plain(36, 24), [Slot(1), Slot(2)], hz=4, systems=LOCAL)
                u = w.units[w.spawn(1, "archer", (4.5, 10.5))]
                w.spawn(1, "scout", (25.5, 14.5))
                target = w.spawn(2, "house", (28, 11))
                w.step({1: [Order(u.id, "attack", w.contact_id(1, target))]})
                before, end = paths(w, [u.id]), u.path[-1]
                self.assertGreater(28 - end[0], 3)
                w.spawn(1, "wall", (floor(end[0]) + offset + .5, floor(end[1]) + .5))
                w.step()
                self.assertEqual(paths(w, [u.id]) == before, kept)

    def test_matches_the_planning_rule_on_random_maps(self):
        """Exactly the paths that are no longer walkable are dropped, never others."""
        random, seen = Random(83), set()
        for _ in range(150):
            size = random.randint(8, 18)
            w = World(Grid.plain(size, size), [Slot(1), Slot(2)], systems=LOCAL)
            for _ in range(size):
                cell = random.randrange(size), random.randrange(size)
                if w.grid.buildable(*cell, "land"):
                    w.spawn(1, "wall", (cell[0] + .5, cell[1] + .5))
            free = w.grid.around((size / 2, size / 2), size, "land")
            start, goal = random.sample(free, 2)
            u = w.units[w.spawn(1, "knight", start)]
            w._refresh()
            navigation = w.systems.navigation
            navigation.update(w)
            u.path = w.routes[1].route(start, goal, "land", 0)
            if not u.path:
                continue
            u.path_goal = (*goal, 0., 0)
            points = [start, *u.path]
            for _ in range(random.randint(1, 4)):
                cell = random.choice(free)
                if cell != start and w.grid.buildable(floor(cell[0]), floor(cell[1]), "land"):
                    w.spawn(1, "wall", cell)
            w._refresh()
            navigation.update(w)
            walkable = all(w.routes[1].straight(a, b, "land") for a, b in zip(points, points[1:]))
            self.assertEqual(bool(u.path), walkable)
            seen.add(walkable)
        self.assertEqual(seen, {True, False})

    # ----- cells that open ----------------------------------------------------------
    def test_demolished_wall_opens_a_shorter_way(self):
        w = World(barrier(), [Slot(1), Slot(2)], hz=4, systems=LOCAL)
        grid = [list(r) for r in w.grid.rows]
        grid[6][20] = "."
        w = World(Grid("".join(r) for r in grid), [Slot(1), Slot(2)], hz=4, systems=LOCAL)
        plug = w.spawn(1, "wall", (20.5, 6.5))
        u = w.units[w.spawn(1, "knight", (6.5, 6.5))]
        w.step({1: [Order(u.id, "move", point=(34.5, 6.5))]})
        self.assertGreater(max(y for _, y in u.path), 29)
        w.step({1: [Order(plug, "retire")]})
        w.step()
        self.assertEqual(u.path, [(34.5, 6.5)])

    def test_unreachable_is_kept_for_new_obstacles_and_dropped_when_a_cell_opens(self):
        w = World(Grid.plain(17, 5), [Slot(1), Slot(2)], hz=4, systems=LOCAL)
        walls = [w.spawn(1, "wall", (8.5, y + .5)) for y in range(5)]
        u = w.units[w.spawn(1, "knight", (3.5, 2.5))]
        w.advance({1: [Order(u.id, "move", point=(14.5, 2.5))]}, until=2)
        self.assertEqual((w.counts["blocked"], u.blocked), (1, 8))
        w.spawn(1, "house", (13, 1))
        with planned() as calls:
            w.advance(until=3)
        self.assertEqual((w.counts["blocked"], u.blocked, len(calls)), (1, 12, 0))
        w.advance({1: [Order(walls[0], "retire")]}, until=20)
        self.assertEqual((u.pos, u.order.verb), ((14.5, 2.5), "idle"))

    def test_harvested_tree_opens_the_way(self):
        w = World(Grid.plain(17, 1), [Slot(1), Slot(2)], hz=4, systems=LOCAL)
        w.spawn(1, "villager", (7.5, .5))
        rider = w.units[w.spawn(1, "knight", (3.5, .5))]
        tree = w.resource("wood", (8.5, .5), 1, blocks=True)
        w.advance({1: [Order(rider.id, "move", point=(14.5, .5))]}, until=1)
        self.assertTrue(rider.blocked)
        worker = next(u for u in w.units.values() if u.kind == "villager")
        w.advance({1: [Order(worker.id, "gather", w.resource_handle(1, tree))]}, until=30)
        self.assertEqual((w.counts["tree_cleared"], rider.pos), (1, (14.5, .5)))

    def test_gate_permission_opens_and_closes_paths_of_one_seat(self):
        w = World(Grid.plain(17, 1), [Slot(1, 4), Slot(5, 4), Slot(9, 7)], hz=2,
                  systems={"relations": {"gates": ["wall"]}, **LOCAL})
        gate = w.spawn(1, "wall", (8.5, .5))
        friend = w.units[w.spawn(5, "villager", (5.5, .5))]
        w.advance({5: [Order(friend.id, "move", point=(14.5, .5))]}, until=2)
        self.assertTrue(friend.blocked)
        stranger = w.systems.navigation.seats[9]
        w.step({1: [Order(gate, "gate_allow", 5)]})
        w.step()
        self.assertEqual((friend.blocked, friend.path), (0, [(14.5, .5)]))
        closed = w.fork()
        closed.advance({1: [Order(gate, "gate_lock")]}, until=20)
        self.assertLess(closed.units[friend.id].x, 8)
        self.assertTrue(closed.units[friend.id].blocked)
        w.advance(until=20)
        self.assertEqual(friend.pos, (14.5, .5))
        self.assertEqual(w.systems.navigation.seats[9], stranger)

    def test_replacement_and_walkable_fields_are_no_obstacle_change(self):
        w, u = lone()
        w.spawn(1, "mill", (4, 20))
        w.step()
        before, revision = paths(w, [u.id]), w.routes[1].revision
        w.spawn(1, "farm", (18, 10))
        w.step()
        self.assertGreater(w.routes[1].revision, revision)
        self.assertEqual(paths(w, [u.id]), before)

    # ----- media, fog, mirrored seats, new orders -----------------------------------
    def test_land_and_water_are_separate(self):
        w = World(Grid.plain(36, 24, water_y=12), [Slot(1), Slot(2)], hz=4, systems=LOCAL)
        rider = w.units[w.spawn(1, "knight", (4.5, 10.5))]
        ship = w.units[w.spawn(1, "galley", (4.5, 13.5))]
        w.step({1: [Order(u.id, "move", point=(30.5, u.y)) for u in (rider, ship)]})
        before = paths(w, [rider.id, ship.id])
        dock = w.spawn(1, "dock", (18.5, 13.5))
        w.step()
        after = paths(w, [rider.id, ship.id])
        self.assertEqual(after[0], before[0])
        self.assertNotEqual(after[1], before[1])
        w.kill(w.units[dock], 0)
        w.step()
        self.assertEqual(paths(w, [rider.id])[0], before[0])
        self.assertEqual(ship.path, [(30.5, 13.5)])

    def test_unscouted_obstacles_leave_no_trace(self):
        def play(hidden):
            w, u = lone()
            if hidden:
                w.spawn(2, "house", (22, 10))
            rows = []
            with planned() as calls:
                while not w.players[1].visible and u.x < 28:
                    cells = dict(w.systems.navigation.state()["known_blocked"])
                    self.assertEqual(cells[1], [])      # the referee's record tells seat 1 nothing
                    rows.append((u.pos, paths(w, [u.id]), w.systems.navigation.seats[1], len(calls)))
                    w.step()
            return rows, w, u
        (clear, _, _), (fog, w, u) = play(False), play(True)
        self.assertGreater(len(fog), 10)
        self.assertEqual(fog, clear[:len(fog)])
        w.step()                                # scouted: go around it
        self.assertGreater(len(u.path), 1)
        walk(w, [u.id], 120)
        self.assertEqual(u.pos, (30.5, 10.5))

    def test_other_seats_keep_their_own_versions(self):
        w = World(Grid.plain(60, 24), [Slot(1), Slot(2)], hz=4, systems=LOCAL)
        w.spawn(1, "knight", (4.5, 10.5))
        rival = w.units[w.spawn(2, "knight", (55.5, 10.5))]
        w.step({2: [Order(rival.id, "move", point=(40.5, 10.5))]})
        before, seat = paths(w, [rival.id]), w.systems.navigation.seats[2]
        w.kill(w.units[w.spawn(1, "house", (8, 3))], 0)
        w.spawn(1, "house", (8, 3))
        w.step()
        self.assertEqual((paths(w, [rival.id]), w.systems.navigation.seats[2]), (before, seat))

    def test_mirrored_seats_reflect(self):
        def play(facing):
            w, ids, x = army(facing=facing)
            changes = {8: lambda: w.spawn(1, "house", (x(3.), 37.)),
                       20: lambda: w.spawn(1, "house", (x(19.), 31.)),      # on the way around
                       60: lambda: w.kill(w.units[max(w.units)], 0)}
            track = walk(w, ids, 120, changes)
            return [[(round(x(a), 7), round(b, 7)) for a, b in row] for row in track]
        self.assertEqual(play(1), play(-1))

    def test_new_destination_plans_once_and_keeps_local_rules(self):
        w, u = lone()
        with planned() as calls:
            w.step({1: [Order(u.id, "move", point=(30.5, 20.5))]})
            self.assertEqual(u.path[-1], (30.5, 20.5))
            before = paths(w, [u.id])
            w.spawn(1, "house", (30, 10))       # on the abandoned way
            w.step()
        self.assertEqual((paths(w, [u.id]), len(calls)), (before, 0))

    def test_crowd_with_a_blocked_lane_arrives_without_crossing(self):
        w, ids, _ = army()
        walk(w, ids, 240, {k: (lambda k=k: w.spawn(1, "house", (14. + k / 4, 31. + k % 3)))
                           for k in (8, 16, 24, 32)})
        self.assertTrue(all(w.units[u].x > 21 for u in ids))

    def test_haulers_keep_their_way_and_blocked_cargo_waits_for_an_opening(self):
        def play(sealed, distant):
            w = World(Grid.plain(24, 9), [Slot(1), Slot(2)], hz=4, systems=LOCAL)
            w.spawn(1, "lumber_camp", (20, 2))
            walls = [w.spawn(1, "wall", (12.5, y + .5)) for y in range(9 if sealed else 8)]
            u = w.units[w.spawn(1, "villager", (9.5, 1.5))]
            tree = w.resource("wood", (8.5, 1.5), 100)
            u.cargo, u.cargo_kind = 10, "wood"         # set by hand, so there is no audit
            w.step({1: [Order(u.id, "drop")]})
            with planned() as calls:
                track = walk(w, [u.id], 40, {4: lambda: distant and w.spawn(1, "house", (2, 7))})
            return w, u, walls, track, len(calls), tree
        base, built = play(False, False), play(False, True)
        self.assertEqual(built[3:5], base[3:5])
        w, u, walls, _, searches, _ = play(True, True)
        self.assertEqual((w.counts["blocked"], searches), (1, 0))
        self.assertEqual(u.path_goal[0], "dropoff_blocked")
        w.advance({1: [Order(walls[-1], "retire")]}, until=60)
        self.assertEqual((u.cargo, w.players[1].stock[1]), (0, 10))

    # ----- identity of the remembered obstacles --------------------------------------
    def rebuilt(self, first, *, moving=True):
        """A house stood at `first` for eight steps, then the same new one replaces it."""
        w, ids, _ = army()
        if not moving:
            for u in ids:
                w.units[u].assign(Order(u, "idle"))
        old = w.spawn(1, "house", first)
        track = walk(w, ids, 8)
        w.kill(w.units[old], 0)
        w.spawn(1, "house", (3., 37.))
        return w, ids, track

    def test_histories_that_part_ways_have_different_checksums(self):
        (a, ids, before), (b, _, same) = self.rebuilt((3., 37.)), self.rebuilt((9., 37.))
        twin = self.rebuilt((3., 37.))[0]
        self.assertEqual(before, same)
        self.assertEqual(a.observe(1), b.observe(1))        # no seat is told about the difference
        self.assertEqual(a.observe(2), b.observe(2))
        self.assertEqual(paths(a, ids), paths(b, ids))
        self.assertEqual(a.routes[1].solid, b.routes[1].solid)
        self.assertEqual(a.routes[1].revision, b.routes[1].revision)
        self.assertNotEqual(a.checksum(), b.checksum())
        self.assertEqual(a.checksum(), twin.checksum())
        searches = []
        for w in (a, b, twin):
            with planned() as calls:
                w.step()
            searches.append(len(calls))
        self.assertEqual(searches, [0, 12, 0])
        self.assertNotEqual([a.units[u].pos for u in ids], [b.units[u].pos for u in ids])
        self.assertEqual(a.checksum(), twin.checksum())

    def test_histories_that_end_alike_have_equal_checksums(self):
        a, b = (self.rebuilt(point, moving=False)[0] for point in ((3., 37.), (9., 37.)))
        self.assertNotEqual(a.checksum(), b.checksum())     # an order could still tell them apart
        a.step()
        b.step()
        self.assertEqual(a.checksum(), b.checksum())        # nothing is left of the old house
        ids = [u.id for u in a.units.values() if u.kind == "knight"]
        for w in (a, b):
            w.issue({1: [Order(u, "move", point=(34.5, 6.5)) for u in ids]})
        self.assertEqual(walk(a, ids, 40), walk(b, ids, 40))
        self.assertEqual(a.checksum(), b.checksum())

    def test_checksum_does_not_disturb_the_pending_change(self):
        (a, ids, _), (b, *_) = self.rebuilt((9., 37.)), self.rebuilt((9., 37.))
        for _ in range(3):
            a.checksum()
        self.assertEqual(walk(a, ids, 20), walk(b, ids, 20))
        self.assertEqual(a.checksum(), b.checksum())

    def test_pending_change_survives_forks_and_a_snapshot_in_another_process(self):
        script = ("import json, sys\nfrom sim.rules import Rules\n"
                  "from sim.per.host_snapshot import CLASSES, DERIVED\nfrom sim.session import graph\n"
                  "w = graph.load(json.load(open(sys.argv[1])), classes=CLASSES, "
                  "inputs={'rules': Rules.load()}, derived=DERIVED)\n"
                  "print(w.checksum())\nfor _ in range(12): w.step()\nprint(w.checksum())\n")
        results = []
        for first in ((3., 37.), (9., 37.)):
            w, ids, _ = self.rebuilt(first)
            fork, start = w.fork(), w.checksum()
            self.assertEqual(fork.checksum(), start)
            table = graph.dump(w, classes=CLASSES, inputs={"rules": w.rules}, derived=DERIVED)
            with TemporaryDirectory() as folder:
                path = Path(folder) / "world.json"
                path.write_bytes(codec.encode(table))
                run = subprocess.run([sys.executable, "-B", "-c", script, str(path)], text=True,
                                     capture_output=True, cwd=Path(__file__).resolve().parents[2], timeout=120)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(walk(w, ids, 12), walk(fork, ids, 12))
            self.assertEqual(fork.checksum(), w.checksum())
            self.assertEqual(run.stdout.split(), [start, w.checksum()])
            results.append((start, w.checksum()))
        self.assertTrue(all(x != y for x, y in zip(*results)))

    def test_state_covers_every_medium_and_ignores_construction_order(self):
        points = [(4.5, 3.5), (9.5, 7.5), (2.5, 5.5)]

        def cells(order):
            w = World(Grid.plain(36, 24, water_y=12), [Slot(1), Slot(2)], systems=LOCAL)
            w.spawn(1, "dock", (18.5, 13.5))
            for point in order:
                w.spawn(1, "wall", point)
            w.step()
            return w.systems.navigation.state()["known_blocked"]
        known = cells(points)
        self.assertEqual(known, cells(points[::-1]))
        self.assertEqual([owner for owner, _ in known], [1, 2])
        self.assertLess({(4, 3), (9, 7), (2, 5), (18, 13)}, set(known[0][1]))
        self.assertEqual(known[1][1], [])

    # ----- persistence --------------------------------------------------------------
    def test_forks_and_exact_snapshots_continue_identically(self):
        w, ids, _ = army()
        walk(w, ids, 20, {8: lambda: w.spawn(1, "house", (3., 37.))})
        rules = {"rules": w.rules}
        table = graph.dump(w, classes=CLASSES, inputs=rules, derived=DERIVED)
        restored = graph.load(json.loads(codec.encode(table)),
                              classes=CLASSES, inputs=rules, derived=DERIVED)
        fork, other = w.fork(), w.fork()

        def follow(world, point):
            walk(world, ids, 60, {2: lambda: world.spawn(1, "house", point),
                                  30: lambda: world.kill(world.units[max(world.units)], 0)})
            return world.checksum(), world.events, paths(world, ids), world.systems.navigation.seats
        self.assertEqual(w.checksum(), restored.checksum())
        expected = follow(w, (20., 31.))
        self.assertEqual(follow(fork, (20., 31.)), expected)
        self.assertEqual(follow(restored, (20., 31.)), expected)
        self.assertNotEqual(follow(other, (30., 37.))[0], expected[0])

    def test_recording_continues_in_another_process(self):
        config = dict(schema="sim.scenario.v1", seed=5, limit_s=300, systems=LOCAL,
                      map={"rows": list(barrier().rows)}, slots=[{"id": 1, "stock": list(RICH)}, {"id": 2}],
                      units=[dict(label=f"k{i}", owner=1, kind="knight", pos=[4.5 + i, 4.5]) for i in range(4)]
                      + [dict(label="v", owner=1, kind="villager", pos=[2.5, 36.5])])
        game = Session.scenario(config)
        own = game.observe(1).own
        game.step({1: [Order(u.id, "move", point=(34.5, 6.5)) for u in own[:4]], 2: []})
        game.step({1: [Order(own[4].id, "build", point=(4, 37), item="house")], 2: []}, ticks=8)
        script = ("import sys\nfrom sim import Order\nfrom sim.session import Session\n"
                  "g = Session.load(sys.argv[1], expected=sys.argv[2])\n"
                  "for _ in range(20): g.step({1: [], 2: []})\n"
                  "print(g._world.checksum(), g.checksum)\n")
        with TemporaryDirectory() as folder:
            path = Path(folder) / "game.json"
            signature = game.save(path)
            run = subprocess.run([sys.executable, "-B", "-c", script, str(path), signature], text=True,
                                 capture_output=True, cwd=Path(__file__).resolve().parents[2], timeout=120)
        self.assertEqual(run.returncode, 0, run.stderr)
        for _ in range(20):
            game.step({1: [], 2: []})
        self.assertEqual(run.stdout.split(), [game._world.checksum(), game.checksum])

    # ----- opting in ----------------------------------------------------------------
    def test_setting_is_explicit_and_validated(self):
        explicit = {"navigation": {"invalidation": "affected_v1"}}
        self.assertIsNotNone(World(Grid.plain(4, 4), [Slot(1)], systems=explicit).systems.navigation)
        for config in ({"invalidation": "affected"}, {"invalidation": None}, {"other": 1}, [], "affected_v1"):
            with self.subTest(config=config), self.assertRaises(ValueError):
                World(Grid.plain(4, 4), [Slot(1)], systems={"navigation": config})

    def test_other_systems_keep_the_whole_layer_key(self):
        for systems in (None, {"arrival": {}}):
            with self.subTest(systems=systems):
                w, u = lone(systems=systems)
                w.spawn(1, "house", (4, 20))
                w.step()
                self.assertEqual(u.path_goal[3], w.routes[1].revision)
                self.assertEqual(w.routes[1].revision, 1)


@unittest.skipUnless(LIBRARY, "set SIM_NATIVE_TEST_LIBRARY to your own release build")
class NativeInvalidationTests(InvalidationTests):
    def backend(self):
        return use_native(LIBRARY)


@unittest.skipUnless(LIBRARY, "set SIM_NATIVE_TEST_LIBRARY to your own release build")
class NativeAgreementTests(unittest.TestCase):
    def test_both_engines_agree_step_by_step(self):
        def play():
            w, ids, _ = army()
            sums = []
            for k in range(140):
                if k in (8, 12, 16, 30, 40):
                    w.spawn(1, "house", (k - 5., 37.) if k < 20 else (k - 14., 31.))
                if k == 70:
                    w.kill(w.units[max(w.units)], 0)
                w.step()
                sums.append(w.checksum())
            return sums, w.events
        with use_native(LIBRARY) as api:
            native = play()
            self.assertTrue(all(api.calls[k] for k in ("visible", "straight", "route", "advance")), api.calls)
        self.assertEqual(play(), native)


if __name__ == "__main__":
    unittest.main()
