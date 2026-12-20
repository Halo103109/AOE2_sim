"""Unit and integration tests for Grid terrain extensions and sim.landscape."""
from collections import deque
from itertools import combinations
import json
from math import floor
from pathlib import Path
import re
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.economy import audit
from sim.islands import IslandGovernor, component
from sim.landscape import layout
from sim.map import CARDINAL
from sim.match import Match, _layout, openings
from sim.settlement import Governor

RECOMMENDED_LANDSCAPE = {
    "enabled": True,
    "safe_radius": 6,
    "hills": {
        "count_per_seat": 2,
        "max_height": 3,
        "radius": 5,
        "cliffs": 1,
    },
    "river": {
        "enabled": True,
        "width": 2,
        "fords": 3,
        "ford_width": 3,
        "meander": 3.0,
    },
    "forests": {
        "groves_per_seat": 3,
        "min_size": 8,
        "max_size": 16,
        "wood_per_tree": 120,
    },
    "minerals": {
        "gold_per_seat": 2,
        "stone_per_seat": 1,
        "cluster_size": 3,
        "gold_amount": 800,
        "stone_amount": 350,
    },
}


def _reachable(grid, start_cell, medium):
    if not grid.open(start_cell[0], start_cell[1], medium):
        return set()
    seen = {start_cell}
    queue = deque([start_cell])
    while queue:
        x, y = queue.popleft()
        for dx, dy in CARDINAL:
            nx, ny = x + dx, y + dy
            if (nx, ny) not in seen and grid.open(nx, ny, medium):
                seen.add((nx, ny))
                queue.append((nx, ny))
    return seen


def _find_dock_site(grid, home, shore_y, dock_spec):
    hx, _ = home
    for dx in range(-4, 5):
        center = (hx + dx + 0.5, shore_y + 1.5)
        try:
            tiles = grid.footprint(center, dock_spec.footprint)
        except ValueError:
            continue
        if all(grid.buildable(x, y, "water") for x, y in tiles) and any(
            grid.open(x + ox, y + oy, "land") for x, y in tiles for ox, oy in CARDINAL
        ):
            return center
    return None


class GridTerrainTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = Rules.load()

    def test_heights_default_immutability_and_elevation(self):
        plain = Grid(["...", ".~."])
        self.assertEqual(plain.heights, ((0, 0, 0), (0, 0, 0)))
        self.assertEqual(plain.elevation((1.9, 0.2)), 0)
        self.assertEqual(plain.forest, frozenset())

        raw = [[0, 1, 2], [0, 3, 1]]
        grid = Grid(["...", ".~."], heights=raw)
        raw[0][0] = 99
        self.assertEqual(grid.heights, ((0, 1, 2), (0, 3, 1)))
        self.assertEqual(grid.elevation((0.1, 0.9)), 0)
        self.assertEqual(grid.elevation((1.5, 1.5)), 3)
        self.assertEqual(grid.elevation((2.99, 0.01)), 2)
        with self.assertRaises(TypeError):
            grid.heights[0][0] = 5

    def test_shallows_allow_land_and_water_travel_but_forbid_building(self):
        rows = [
            "....~~....",
            "....~~....",
            "....==....",
            "....==....",
            "....~~....",
            "....~~....",
        ]
        grid = Grid(rows)
        for medium in ("land", "water"):
            self.assertTrue(grid.open(4, 2, medium))
            self.assertTrue(grid.allows((4.5, 2.5), medium))
            self.assertFalse(grid.buildable(4, 2, medium))

        self.assertTrue(grid.straight((1.5, 2.5), (8.5, 2.5), "land"))
        self.assertTrue(grid.straight((4.5, 0.5), (4.5, 5.5), "water"))
        self.assertTrue(grid.route((1.5, 0.5), (8.5, 5.5), "land", 0))
        self.assertTrue(grid.route((4.5, 0.5), (5.5, 5.5), "water", 0))

        # Cannot place land or water buildings overlapping '=' tiles.
        with self.assertRaises(ValueError):
            grid.place((4.5, 2.5), self.rules.types["wall"], 1)
        with self.assertRaises(ValueError):
            grid.place((5.0, 3.0), self.rules.types["house"], 2)
        with self.assertRaises(ValueError):
            grid.place((4.5, 2.5), self.rules.types["dock"], 3)
        self.assertEqual(grid.solid, {})

        # Verify in a live World: land unit crosses horizontally, ship sails vertically.
        w = World(grid, [Slot(1), Slot(2)], rules=self.rules, hz=4)
        rider = w.spawn(1, "knight", (1.5, 2.5))
        ship = w.spawn(2, "galley", (4.5, 0.5))
        with self.assertRaises(ValueError):
            w.spawn(1, "wall", (4.5, 2.5))
        with self.assertRaises(ValueError):
            w.spawn(2, "dock", (4.5, 2.5))
        w.advance({1: [Order(rider, "move", point=(8.5, 2.5))]}, until=10)
        self.assertEqual(w.units[rider].pos, (8.5, 2.5))
        w.advance({2: [Order(ship, "move", point=(4.5, 5.5))]}, until=18)
        self.assertEqual(w.units[ship].pos, (4.5, 5.5))
        audit(w)

    def test_set_forest_replaces_increments_revision_and_preserves_solid_walkable(self):
        grid = Grid.plain(10, 6)
        house = self.rules.types["house"]
        farm = self.rules.types["farm"]
        grid.place((2, 2), house, 101)
        grid.place((5, 2), farm, 102)
        grid.walkable.add(102)
        solid_before = dict(grid.solid)
        walkable_before = set(grid.walkable)
        rev0 = grid.revision

        grid.set_forest([(7, 0), (7, 1), (7, 2)])
        self.assertEqual(grid.revision, rev0 + 1)
        self.assertEqual(grid.forest, frozenset({(7, 0), (7, 1), (7, 2)}))
        self.assertEqual(grid.solid, solid_before)
        self.assertEqual(grid.walkable, walkable_before)
        self.assertFalse(grid.open(7, 1, "land"))
        self.assertTrue(grid.open(5, 2, "land"))

        # Identical set does not bump revision.
        grid.set_forest({(7, 2), (7, 0), (7, 1)})
        self.assertEqual(grid.revision, rev0 + 1)

        # Replacing removes previous cells and adds new ones.
        grid.set_forest([(8, 4)])
        self.assertEqual(grid.revision, rev0 + 2)
        self.assertTrue(grid.open(7, 1, "land"))
        self.assertFalse(grid.open(8, 4, "land"))
        self.assertEqual(grid.solid, solid_before)
        self.assertEqual(grid.walkable, walkable_before)

        # Clearing forest leaves structures intact and removable.
        grid.set_forest(set())
        self.assertEqual(grid.revision, rev0 + 3)
        self.assertEqual(grid.solid, solid_before)
        self.assertEqual(grid.walkable, walkable_before)
        grid.remove((5, 2), farm)
        self.assertNotIn(102, grid.walkable)

    def test_world_dynamic_forest_chop_opens_route_and_build_space(self):
        grid = Grid.plain(14, 5)
        w = World(grid, [Slot(1, stock=(0, 200, 0, 0))], rules=self.rules, hz=4)
        w.spawn(1, "town_center", (2, 2))
        worker = w.spawn(1, "villager", (5.5, 2.5))
        knight = w.spawn(1, "knight", (4.5, 3.5))

        # Register forest wood nodes BEFORE set_forest (matching main-controller contract).
        wall_cells = [(7, y) for y in range(5)]
        tree_nodes = {}
        for x, y in wall_cells:
            tree_nodes[x, y] = w.resource("wood", (x + 0.5, y + 0.5), 4, medium="land")

        w.grid.set_forest(wall_cells)
        w.routes[1].set_forest(wall_cells)

        # Knight is blocked by the full forest wall; wall tile cannot hold a building.
        with self.assertRaises(ValueError):
            w.spawn(1, "wall", (7.5, 2.5))
        w.advance({1: [Order(knight, "move", point=(11.5, 2.5))]}, until=4)
        self.assertEqual(w.counts["blocked"], 1)
        self.assertLess(w.units[knight].x, 7.0)

        # Villager chops the middle tree until depleted.
        gap_node = tree_nodes[7, 2]
        handle = w.resource_handle(1, gap_node)
        self.assertIsNotNone(handle)
        w.issue({1: [Order(worker, "gather", handle)]})
        for _ in range(120):
            w.step()
            if w.nodes[gap_node].amount == 0:
                break
        self.assertEqual(w.nodes[gap_node].amount, 0)

        # Sync dynamic forest layer after depletion: knight retries and crosses.
        remaining = [cell for cell, nid in tree_nodes.items() if w.nodes[nid].amount > 0]
        w.grid.set_forest(remaining)
        w.routes[1].set_forest(remaining)

        w.advance(until=w.time + 20)
        self.assertEqual(w.units[knight].pos, (11.5, 2.5))
        # Cleared tile is now buildable once unoccupied.
        w.spawn(1, "wall", (7.5, 2.5))
        audit(w)

    def test_grid_invalid_inputs(self):
        for bad_rows in ([], [""], ["..", "."], ["..X"], [123]):
            with self.assertRaises(ValueError):
                Grid(bad_rows)

        base = ["..~", "..="]
        for bad_heights in (
            [[0, 0]],
            [[0, 0], [0, 0]],
            [[0, -1, 0], [0, 0, 0]],
            [[0, 1.5, 0], [0, 0, 0]],
            [[0, True, 0], [0, 0, 0]],
            "000000",
            ["000", "000"],
            123,
        ):
            with self.assertRaises(ValueError):
                Grid(base, heights=bad_heights)

        g = Grid(base, heights=[[0, 1, 0], [0, 2, 0]])
        for bad_pt in ((-0.1, 0), (3, 0), (0, 2), (float("nan"), 0), (True, 0), (1,)):
            with self.assertRaises(ValueError):
                g.elevation(bad_pt)

        for bad_forest in (
            [(-1, 0)],
            [(3, 0)],
            [(0, 2)],
            [(1.5, 0)],
            [(True, 0)],
            [(1,)],
            [(2, 0)],  # water '~'
            [(2, 1)],  # shallows '='
            "01",
            {(0, 0): 1},
            123,
        ):
            with self.assertRaises(ValueError):
                g.set_forest(bad_forest)

        cliff = Grid([".#."])
        with self.assertRaises(ValueError):
            cliff.set_forest([(1, 0)])


class LandscapeGeneratorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = Rules.load()
        cls.base_book = openings()

    def book(self, landscape=None, **extra):
        doc = dict(self.base_book)
        doc.update(extra)
        if landscape is not None:
            doc["landscape"] = landscape
        return doc

    def test_no_config_preserves_original_layout_without_nodes(self):
        for terrain in ("open", "coast", "islands"):
            cfg = Match(teams=(None, None, None), terrain=terrain, rotation=1)
            for reverse in (False, True):
                expected_grid, expected_homes = _layout(cfg, reverse, self.base_book)
                for book in (
                    None,
                    {},
                    self.base_book,
                    self.book({}),
                    self.book({"enabled": False, "hills": {"count": 4}}),
                ):
                    grid, homes, nodes = layout(cfg, reverse, book, seed=7)
                    self.assertEqual(grid.rows, expected_grid.rows)
                    self.assertEqual(
                        grid.heights,
                        tuple((0,) * grid.width for _ in range(grid.height)),
                    )
                    self.assertEqual(grid.forest, frozenset())
                    self.assertEqual(grid.revision, 0)
                    self.assertEqual(homes, expected_homes)
                    self.assertEqual(nodes, ())

    def test_determinism_and_seed_diversity(self):
        cfg = Match(teams=(None, None), terrain="open")
        book = self.book(RECOMMENDED_LANDSCAPE)
        a = layout(cfg, False, book, seed=42)
        b = layout(cfg, False, book, seed=42)
        self.assertEqual(a[0].rows, b[0].rows)
        self.assertEqual(a[0].heights, b[0].heights)
        self.assertEqual(a[1], b[1])
        self.assertEqual(a[2], b[2])

        c = layout(cfg, False, book, seed=43)
        self.assertNotEqual((a[0].rows, a[0].heights, a[2]), (c[0].rows, c[0].heights, c[2]))
        self.assertNotEqual(a[0].heights, c[0].heights)
        self.assertNotEqual(a[2], c[2])

    def test_exact_spatial_left_right_mirroring_across_terrains_and_seats(self):
        book = self.book(RECOMMENDED_LANDSCAPE)
        cases = [
            ("open", 2, 0, 11),
            ("open", 3, 1, 12),
            ("open", 5, 2, 13),
            ("open", 8, 3, 14),
            ("coast", 2, 0, 21),
            ("coast", 3, 1, 22),
            ("coast", 5, 2, 23),
            ("islands", 2, 0, 31),
            ("islands", 3, 1, 32),
            ("islands", 5, 2, 33),
        ]
        for terrain, seats, rotation, seed in cases:
            with self.subTest(terrain=terrain, seats=seats, rotation=rotation, seed=seed):
                cfg = Match(teams=(None,) * seats, terrain=terrain, rotation=rotation)
                g_fwd, h_fwd, n_fwd = layout(cfg, False, book, seed=seed)
                g_rev, h_rev, n_rev = layout(cfg, True, book, seed=seed)
                width = g_fwd.width
                self.assertEqual((g_fwd.width, g_fwd.height), (g_rev.width, g_rev.height))
                self.assertEqual(g_fwd.forest, frozenset())
                self.assertEqual(g_rev.forest, frozenset())
                self.assertEqual(g_fwd.revision, 0)
                self.assertEqual(g_rev.revision, 0)

                # Tile and elevation reflection.
                self.assertEqual(g_rev.rows, tuple(r[::-1] for r in g_fwd.rows))
                self.assertEqual(
                    g_rev.heights, tuple(tuple(reversed(r)) for r in g_fwd.heights)
                )
                for seat in h_fwd:
                    self.assertEqual(h_fwd[seat][0] + h_rev[seat][0], width)
                    self.assertEqual(h_fwd[seat][1], h_rev[seat][1])

                # Exact paired node ordering and reflection (including forest & minerals).
                self.assertEqual(len(n_fwd), len(n_rev))
                self.assertGreater(len(n_fwd), 0)
                for a, b in zip(n_fwd, n_rev):
                    self.assertEqual((a[0], a[2], a[3], a[4]), (b[0], b[2], b[3], b[4]))
                    self.assertEqual(a[1][0] + b[1][0], width)
                    self.assertEqual(a[1][1], b[1][1])
                    self.assertEqual(g_fwd.elevation(a[1]), g_rev.elevation(b[1]))

                # Mirror connectivity with forests applied.
                fwd_forest = {(floor(x), floor(y)) for _, (x, y), _, _, blk in n_fwd if blk}
                rev_forest = {(floor(x), floor(y)) for _, (x, y), _, _, blk in n_rev if blk}
                self.assertEqual(
                    {(width - 1 - x, y) for x, y in fwd_forest},
                    rev_forest,
                )
                g_fwd.set_forest(fwd_forest)
                g_rev.set_forest(rev_forest)
                if terrain != "islands":
                    s1, s2 = h_fwd[1], h_fwd[2]
                    r1, r2 = h_rev[1], h_rev[2]
                    self.assertTrue(g_fwd.route((s1[0] + 0.5, s1[1] + 0.5), (s2[0] + 0.5, s2[1] + 0.5), "land", 0))
                    self.assertTrue(g_rev.route((r1[0] + 0.5, r1[1] + 0.5), (r2[0] + 0.5, r2[1] + 0.5), "land", 0))

    def _verify_spawns_and_sites(self, cfg, grid, homes, nodes, book, reverse=False):
        slots = [
            Slot(
                i,
                team,
                stock=book["stock"],
                cap=cfg.cap,
                facing=1 if (homes[i][0] < grid.width / 2 or (homes[i][0] == grid.width / 2 and not reverse)) else -1,
            )
            for i, team in enumerate(cfg.teams, 1)
        ]
        w = World(grid, slots, seed=5, rules=self.rules, hz=cfg.hz)

        # Verify all landscape nodes can be registered BEFORE set_forest without overlap.
        seen_cells = set()
        forest_cells = set()
        mineral_cells = set()
        for entry in nodes:
            self.assertEqual(len(entry), 5)
            kind, pos, amount, medium, blocks = entry
            self.assertIn(kind, ("food", "wood", "gold", "stone"))
            self.assertIs(type(blocks), bool)
            self.assertGreaterEqual(amount, 1)
            self.assertTrue(grid.contains(pos))
            self.assertTrue(grid.allows(pos, medium))
            cell = (floor(pos[0]), floor(pos[1]))
            self.assertNotIn(cell, seen_cells)
            seen_cells.add(cell)
            w.resource(kind, pos, amount, medium=medium)
            if blocks:
                forest_cells.add(cell)
            else:
                mineral_cells.add(cell)

        # Verify all starting bases, units, and starting sites across all offsets (-1, 0, 1).
        shift_water = 0
        if cfg.terrain == "islands":
            from sim.islands import DEFAULT_SHORE_DISTANCE

            shift_water = book.get("islands", {}).get("shore_distance", DEFAULT_SHORE_DISTANCE) - DEFAULT_SHORE_DISTANCE

        for slot in slots:
            hx, hy = homes[slot.id]
            orient = slot.facing
            w.spawn(slot.id, book["base"], (hx, hy))
            for name, dx, dy in book["start"]:
                w.spawn(slot.id, name, (hx + orient * dx, hy + dy))
            for row in book["sites"]:
                kind, dx, dy, amount, *media = row
                medium = media[0] if media else "land"
                if medium == "water" and cfg.terrain == "open":
                    continue
                dy_eff = dy + shift_water if medium == "water" else dy
                for shift in ((-1, 0, 1) if abs(dx) >= 5 else (0,)):
                    pos = (hx + orient * (dx + shift), hy + dy_eff)
                    cell = (floor(pos[0]), floor(pos[1]))
                    self.assertNotIn(cell, forest_cells)
                    self.assertNotIn(cell, mineral_cells)
                    self.assertEqual(grid.rows[cell[1]][cell[0]], "." if medium == "land" else "~")
                w.resource(kind, (hx + orient * dx, hy + dy_eff), amount, medium=medium)

        # Apply forest on world grid and seat route layers.
        w.grid.set_forest(forest_cells)
        for layer in w.routes.values():
            layer.set_forest(forest_cells)
        return w, forest_cells, mineral_cells

    def test_open_2_3_5_8_seats_river_hills_forests_minerals_and_reachability(self):
        book = self.book(RECOMMENDED_LANDSCAPE)
        for seats in (2, 3, 5, 8):
            with self.subTest(seats=seats):
                cfg = Match(teams=(None,) * seats, terrain="open")
                grid, homes, nodes = layout(cfg, False, book, seed=100 + seats)
                self.assertEqual(grid.forest, frozenset())

                # River with both water '~' and shallow '=' crossings.
                flat_tiles = "".join(grid.rows)
                self.assertIn("~", flat_tiles)
                self.assertIn("=", flat_tiles)

                # River waterway ('~' + '=') is a single connected water network.
                water_cells = {
                    (x, y)
                    for y in range(grid.height)
                    for x in range(grid.width)
                    if grid.rows[y][x] in ("~", "=")
                }
                first_water = next(iter(water_cells))
                self.assertEqual(_reachable(grid, first_water, "water"), water_cells)

                # Irregular hills present; safe opening zones stay flat (elevation 0).
                max_h = max(max(row) for row in grid.heights)
                self.assertGreaterEqual(max_h, 2)
                for hx, hy in homes.values():
                    self.assertEqual(grid.elevation((hx + 0.5, hy + 0.5)), 0)

                # Choppable forest wood nodes and neutral gold/stone nodes exist.
                forest_nodes = [n for n in nodes if n[4]]
                gold_nodes = [n for n in nodes if n[0] == "gold" and not n[4]]
                stone_nodes = [n for n in nodes if n[0] == "stone" and not n[4]]
                self.assertGreater(len(forest_nodes), 0)
                self.assertGreater(len(gold_nodes), 0)
                self.assertGreater(len(stone_nodes), 0)

                # Full World spawn/resource check + land connectivity WITH forests active.
                w, forest_cells, mineral_cells = self._verify_spawns_and_sites(cfg, grid, homes, nodes, book)
                check_grid = Grid(grid.rows, heights=grid.heights)
                check_grid.set_forest(forest_cells)
                root = (homes[1][0], homes[1][1])
                reached = _reachable(check_grid, root, "land")
                for hx, hy in homes.values():
                    self.assertIn((hx, hy), reached)
                for cell in mineral_cells:
                    self.assertIn(cell, reached)

                # Step world briefly and audit invariants.
                w.advance(until=4)
                audit(w)

    def test_coast_2_3_5_8_seats_dock_siting_and_connectivity(self):
        book = self.book(RECOMMENDED_LANDSCAPE)
        dock_spec = self.rules.types["dock"]
        for seats in (2, 3, 5, 8):
            with self.subTest(seats=seats):
                cfg = Match(teams=(None,) * seats, terrain="coast")
                grid, homes, nodes = layout(cfg, False, book, seed=200 + seats)
                shore_y = next(y for y, row in enumerate(grid.rows) if "~" in row)
                self.assertEqual(shore_y, 20)

                w, forest_cells, mineral_cells = self._verify_spawns_and_sites(cfg, grid, homes, nodes, book)
                check_grid = Grid(grid.rows, heights=grid.heights)
                check_grid.set_forest(forest_cells)
                reached_land = _reachable(check_grid, homes[1], "land")
                for seat, home in homes.items():
                    self.assertIn(home, reached_land)
                    dock_pos = _find_dock_site(check_grid, home, shore_y, dock_spec)
                    self.assertIsNotNone(dock_pos, f"no dock site for seat {seat}")
                for cell in mineral_cells:
                    self.assertIn(cell, reached_land)

                # Water network is connected across all docks and water sites.
                water_root = (homes[1][0], shore_y + 1)
                reached_water = _reachable(check_grid, water_root, "water")
                for home in homes.values():
                    self.assertIn((home[0], shore_y + 1), reached_water)

                # Governor initializes and produces valid orders without crashing.
                rivals = [pos for s, pos in homes.items() if s != 1]
                gov = Governor(grid.rows, self.rules, book, "balanced", homes[1], rivals, cfg.cap, 1)
                orders = gov(w.observe(1))
                w.advance({1: orders}, until=3)
                audit(w)

    def test_islands_2_3_5_8_seats_separation_water_network_and_landing(self):
        book = self.book(RECOMMENDED_LANDSCAPE)
        dock_spec = self.rules.types["dock"]
        for seats in (2, 3, 5, 8):
            with self.subTest(seats=seats):
                cfg = Match(teams=(None,) * seats, terrain="islands")
                grid, homes, nodes = layout(cfg, False, book, seed=300 + seats)

                # Never bridge islands with '=' shallows.
                self.assertNotIn("=", "".join(grid.rows))

                # Each home sits on a strictly disjoint island with intact south shore.
                islands = [component(grid, home) for home in homes.values()]
                self.assertTrue(all(a.isdisjoint(b) for a, b in combinations(islands, 2)))
                shores = {max(y for _, y in land) + 1 for land in islands}
                self.assertEqual(len(shores), 1)
                shore_y = shores.pop()

                w, forest_cells, mineral_cells = self._verify_spawns_and_sites(cfg, grid, homes, nodes, book)
                check_grid = Grid(grid.rows, heights=grid.heights)
                check_grid.set_forest(forest_cells)

                # Every island keeps open dock siting, open landing beaches, and local connectivity.
                all_island_reached = set()
                for seat, home in homes.items():
                    reached = _reachable(check_grid, home, "land")
                    all_island_reached |= reached
                    # Disjoint even with forests/passability check.
                    for other_seat, other_home in homes.items():
                        if other_seat != seat:
                            self.assertNotIn(other_home, reached)
                    dock_pos = _find_dock_site(check_grid, home, shore_y, dock_spec)
                    self.assertIsNotNone(dock_pos, f"no dock site on island {seat}")
                    # At least several landing beach cells reachable from home.
                    beaches = [
                        (x, shore_y - 1)
                        for x, y in reached
                        if y == shore_y - 1 and check_grid.open(x, shore_y, "water")
                    ]
                    self.assertGreaterEqual(len(beaches), 5)

                for cell in mineral_cells:
                    self.assertIn(cell, all_island_reached)

                # Single connected water network linking all islands.
                water_cells = {
                    (x, y)
                    for y in range(grid.height)
                    for x in range(grid.width)
                    if grid.rows[y][x] == "~"
                }
                self.assertEqual(_reachable(check_grid, (0, 0), "water"), water_cells)

                # IslandGovernor initializes cleanly and steps without error.
                rivals = [pos for s, pos in homes.items() if s != 1]
                gov = IslandGovernor(grid.rows, self.rules, book, "balanced", homes[1], rivals, cfg.cap, 1)
                orders = gov(w.observe(1))
                w.advance({1: orders}, until=3)
                audit(w)

    def test_recommended_json_doc_matches_and_supports_asymmetric_teams_and_custom_islands(self):
        doc = Path(__file__).resolve().parents[1].joinpath("landscape.md").read_text(encoding="utf8")
        match = re.search(r"```json\s*(\{.*?\})\s*```", doc, re.DOTALL)
        self.assertIsNotNone(match)
        parsed = json.loads(match.group(1))
        self.assertEqual(parsed["landscape"], RECOMMENDED_LANDSCAPE)

        # Asymmetric 2v1 and 2v2v1 teams across open/coast/islands.
        book = self.book(parsed["landscape"])
        for teams in ((1, 1, 2), (1, 1, 2, 2, 3)):
            for terrain in ("open", "coast", "islands"):
                cfg = Match(teams=teams, terrain=terrain)
                g_fwd, h_fwd, n_fwd = layout(cfg, False, book, seed=55)
                g_rev, h_rev, n_rev = layout(cfg, True, book, seed=55)
                self.assertEqual(len(h_fwd), len(teams))
                self.assertEqual(g_rev.rows, tuple(r[::-1] for r in g_fwd.rows))
                self.assertEqual(g_rev.heights, tuple(tuple(reversed(r)) for r in g_fwd.heights))
                self.assertEqual(len(n_fwd), len(n_rev))

        # Custom inland island geometry preserves shore_distance water site alignment.
        custom_book = self.book(
            parsed["landscape"],
            islands={"half_width": 14, "depth": 24, "shore_distance": 9},
        )
        cfg = Match(teams=(1, 1, 2), terrain="islands", spacing=40)
        grid, homes, nodes = layout(cfg, False, custom_book, seed=77)
        w, _, _ = self._verify_spawns_and_sites(cfg, grid, homes, nodes, custom_book)
        w.advance(until=3)
        audit(w)

    def test_generated_open_river_fords_allow_both_land_crossing_and_ship_navigation(self):
        book = self.book(RECOMMENDED_LANDSCAPE)
        cfg = Match(teams=(None, None), terrain="open")
        grid, homes, nodes = layout(cfg, False, book, seed=7)
        forest_cells = {(floor(x), floor(y)) for _, (x, y), _, _, blk in nodes if blk}

        w = World(grid, [Slot(1), Slot(2)], rules=self.rules, hz=4)
        for kind, pos, amount, medium, _ in nodes:
            w.resource(kind, pos, amount, medium=medium)
        w.grid.set_forest(forest_cells)
        for layer in w.routes.values():
            layer.set_forest(forest_cells)

        # Land unit navigates from home 1 to home 2 across the river ford.
        start_land = (homes[1][0] + 0.5, homes[1][1] + 0.5)
        end_land = (homes[2][0] + 0.5, homes[2][1] + 0.5)
        path_land = w.grid.route(start_land, end_land, "land", 0)
        self.assertTrue(path_land)
        self.assertTrue(any(w.grid.rows[floor(y)][floor(x)] == "=" for x, y in path_land))
        scout = w.spawn(1, "scout", start_land)
        w.advance({1: [Order(scout, "move", point=end_land)]}, until=60)
        self.assertEqual(w.units[scout].pos, end_land)

        # Water unit sails along the river through at least one '=' ford.
        river_water = [
            (x, y)
            for y in range(grid.height)
            for x in range(grid.width)
            if grid.rows[y][x] == "~"
        ]
        self.assertGreaterEqual(len(river_water), 2)
        ship_start = (river_water[0][0] + 0.5, river_water[0][1] + 0.5)
        ship_end = (river_water[-1][0] + 0.5, river_water[-1][1] + 0.5)
        path_water = w.grid.route(ship_start, ship_end, "water", 0)
        self.assertTrue(path_water)
        self.assertTrue(any(w.grid.rows[floor(y)][floor(x)] == "=" for x, y in path_water))
        ship = w.spawn(2, "galley", ship_start)
        w.advance({2: [Order(ship, "move", point=ship_end)]}, until=140)
        self.assertEqual(w.units[ship].pos, ship_end)
        audit(w)

    def test_crowded_config_terminates_without_infinite_loops(self):
        crowded = {
            "safe_radius": 5,
            "hills": {"count": 40, "max_height": 4, "radius": 4, "cliffs": 20},
            "river": {"enabled": True, "width": 3, "fords": 5, "ford_width": 2, "meander": 4.0},
            "forests": {"groves": 60, "min_size": 10, "max_size": 25, "wood_per_tree": 100},
            "minerals": {"gold_clusters": 40, "stone_clusters": 40, "cluster_size": 4},
        }
        book = self.book(crowded)
        for terrain in ("open", "coast", "islands"):
            cfg = Match(teams=(None, None), terrain=terrain, spacing=25)
            grid, homes, nodes = layout(cfg, False, book, seed=999)
            forest_cells = {(floor(x), floor(y)) for _, (x, y), _, _, blk in nodes if blk}
            check_grid = Grid(grid.rows, heights=grid.heights)
            check_grid.set_forest(forest_cells)
            if terrain != "islands":
                self.assertIn(homes[2], _reachable(check_grid, homes[1], "land"))
            else:
                self.assertNotIn(homes[2], _reachable(check_grid, homes[1], "land"))

    def test_invalid_landscape_configs_rejected(self):
        cfg = Match()
        with self.assertRaises(ValueError):
            layout("not-a-match", False, self.base_book, 0)
        with self.assertRaises(ValueError):
            layout(cfg, 1, self.base_book, 0)
        with self.assertRaises(ValueError):
            layout(cfg, False, "not-a-dict", 0)
        for bad_seed in (-1, 1.5, True, "0"):
            with self.assertRaises(ValueError):
                layout(cfg, False, self.base_book, bad_seed)

        bad_landscapes = [
            "hills",
            [1, 2],
            {"unknown": 1},
            {"enabled": 1},
            {"safe_radius": 2},
            {"safe_radius": True},
            {"hills": "yes"},
            {"hills": {"bogus": 1}},
            {"hills": {"count": 2, "count_per_seat": 1}},
            {"hills": {"radius": 1}},
            {"hills": {"max_height": -1}},
            {"hills": {"cliffs": 1.5}},
            {"river": {"enabled": "yes"}},
            {"river": {"width": 0}},
            {"river": {"width": 9}},
            {"river": {"fords": 0}},
            {"river": {"ford_width": 0}},
            {"river": {"meander": -1}},
            {"river": {"meander": float("nan")}},
            {"river": {"extra": 1}},
            {"forests": {"groves": 2, "groves_per_seat": 1}},
            {"forests": {"min_size": 12, "max_size": 8}},
            {"forests": {"wood_per_tree": 0}},
            {"minerals": {"gold_clusters": 1, "gold_per_seat": 1}},
            {"minerals": {"stone_clusters": 1, "stone_per_seat": 1}},
            {"minerals": {"cluster_size": 0}},
            {"minerals": {"gold_amount": 0}},
            {"minerals": {"stone_amount": -5}},
        ]
        for bad in bad_landscapes:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    layout(cfg, False, self.book(bad), seed=0)


if __name__ == "__main__":
    unittest.main()
