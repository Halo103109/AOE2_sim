"""Real-World integration tests for shallow siting, forest patch camps, and river shore detection."""
from __future__ import annotations

from math import dist, floor
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.islands import IslandGovernor, layout as island_layout
from sim.landscape import layout as landscape_layout
from sim.match import Match, openings
from sim.settlement import Decisions, Governor


RECOMMENDED_LANDSCAPE = {
    "enabled": True,
    "safe_radius": 6,
    "hills": {"count_per_seat": 2, "max_height": 3, "radius": 5, "cliffs": 1},
    "river": {"enabled": True, "width": 2, "fords": 3, "ford_width": 3, "meander": 3.0},
    "forests": {"groves_per_seat": 3, "min_size": 8, "max_size": 16, "wood_per_tree": 100},
    "minerals": {"gold_per_seat": 2, "stone_per_seat": 1, "cluster_size": 3},
}


def _book(**overrides):
    data = openings()
    data.update(overrides)
    return data


def _spawn_landscape_nodes(world, nodes):
    forest_cells = {}
    for kind, pos, amount, medium, blocks in nodes:
        nid = world.resource(kind, pos, amount, medium=medium)
        if blocks:
            forest_cells[nid] = (floor(pos[0]), floor(pos[1]))
    if forest_cells:
        world.grid.set_forest(forest_cells.values())
    return forest_cells


class ShallowSitingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = Rules.load()

    def test_site_excludes_shallows_preserves_passability_and_legacy_grid(self):
        # Land in rows 0..11, shallow ford strip on rows 12..13, deep water on rows 14..19.
        rows = ["." * 28] * 12 + ["=" * 28] * 2 + ["~" * 28] * 6
        grid = Grid(rows)
        book = _book(terrain_kind="coast")
        w = World(grid, [Slot(1, stock=(500, 500, 500, 500)), Slot(2)], seed=1, rules=self.rules, hz=4)
        w.spawn(1, "town_center", (14.0, 6.0))
        builder = w.spawn(1, "villager", (14.5, 12.5))  # standing right on '=' shallows!
        galley = w.spawn(1, "galley", (10.5, 12.5))     # ship also passes through '=' shallows!
        w.spawn(2, "town_center", (24.0, 6.0))

        gov = Governor(grid.rows, self.rules, book, "balanced", (14.0, 6.0), [(24.0, 6.0)], 100, 1)
        view = w.observe(1)
        dec = Decisions(gov, view)

        # Land building requested right over the '=' strip must avoid '=' and land purely on '.'.
        house_pos, _ = dec.site("house", (14.0, 12.5))
        self.assertIsNotNone(house_pos)
        house_cells = grid.footprint(house_pos, self.rules.types["house"].footprint)
        self.assertTrue(all(grid.rows[y][x] == "." for x, y in house_cells))
        self.assertTrue(all(grid.buildable(x, y, "land") for x, y in house_cells))

        # Water building (dock) requested near the '=' strip must sit purely on '~',
        # yet still accept '=' as passable adjacent land via grid.open(..., 'land').
        dock_pos, _ = dec.site("dock", (14.0, 14.5))
        self.assertIsNotNone(dock_pos)
        dock_cells = grid.footprint(dock_pos, self.rules.types["dock"].footprint)
        self.assertTrue(all(grid.rows[y][x] == "~" for x, y in dock_cells))
        self.assertTrue(all(grid.buildable(x, y, "water") for x, y in dock_cells))
        self.assertTrue(
            any(grid.rows[y - 1][x] == "=" for x, y in dock_cells if y > 0)
        )

        # Builder standing on '=' can actually build the chosen house site and ship can sail on '='.
        receipts = w.issue({
            1: [
                Order(builder, "build", point=house_pos, item="house"),
                Order(galley, "move", point=(16.5, 12.5)),
            ]
        })
        self.assertTrue(all(reason == "" for _, _, reason in receipts), receipts)
        w.advance(until=1.5)
        self.assertGreater(w.units[galley].x, 10.5)
        self.assertTrue(any(u.kind == "house" and u.pos == house_pos for u in w.units.values()))

        # Legacy Grid compatibility (old export script without Grid.buildable): falls back to grid.open.
        class LegacyGrid:
            def __init__(self, inner):
                self._inner = inner
                self.rows = inner.rows
                self.width = inner.width
                self.height = inner.height

            def open(self, x, y, medium):
                return self._inner.open(x, y, medium)

            def footprint(self, point, width):
                return self._inner.footprint(point, width)

        gov_legacy = Governor(grid.rows, self.rules, book, "balanced", (14.0, 6.0), [(24.0, 6.0)], 100, 1)
        gov_legacy.grid = LegacyGrid(grid)
        legacy_pos, _ = Decisions(gov_legacy, view).site("house", (14.0, 12.5))
        self.assertIsNotNone(legacy_pos)


class ForestCampSitingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = Rules.load()

    def _base_world(self, *, book=None, stock=(500, 500, 500, 500)):
        book = book or _book()
        grid = Grid.plain(44, 32)
        w = World(grid, [Slot(1, stock=stock, age=1), Slot(2, age=1)], seed=5, rules=self.rules, hz=2)
        w.spawn(1, "town_center", (10.0, 16.0))
        w.spawn(1, "lumber_camp", (14.0, 16.0))
        w.spawn(1, "mill", (6.0, 16.0))
        w.spawn(1, "house", (10.0, 10.0))
        w.spawn(1, "house", (10.0, 22.0))
        # Plenty of home food so recovery() does not preempt remote camp expansion with a farm.
        w.resource("food", (4.5, 16.5), 1000)
        w.spawn(2, "town_center", (38.0, 16.0))
        gov = Governor(grid.rows, self.rules, book, "balanced", (10.0, 16.0), [(38.0, 16.0)], 100, 1)
        return w, gov, book

    def test_remote_100_wood_grove_triggers_camp_once_and_does_not_repeat(self):
        w, gov, _ = self._base_world()
        # 4 adjacent trees of 100 wood each (each < min_remaining 220, total 400 >= 220),
        # placed > camp_distance (5) from the existing lumber_camp at (14, 16).
        grove_coords = [(25.5, 15.5), (26.5, 15.5), (25.5, 16.5), (26.5, 16.5)]
        tree_ids = [w.resource("wood", pos, 100) for pos in grove_coords]
        w.grid.set_forest([(floor(x), floor(y)) for x, y in grove_coords])
        chopper = w.spawn(1, "villager", (24.5, 15.5))
        builder = w.spawn(1, "villager", (23.5, 15.5))
        handle = w.resource_handle(1, tree_ids[0])
        self.assertIsNotNone(handle)
        w.issue({1: [Order(chopper, "gather", handle)]})

        # Step Governor decisions: it must order a remote lumber_camp near the grove.
        orders = gov(w.observe(1))
        build_camps = [o for o in orders if o.verb == "build" and o.item == "lumber_camp"]
        self.assertEqual(len(build_camps), 1, orders)
        camp_pos = build_camps[0].point
        self.assertLess(dist(camp_pos, grove_coords[0]), gov.book["tactics"]["camp_distance"])

        # Execute the order in the real World and verify no duplicate camp is built
        # either while the foundation is pending or after it completes.
        receipts = w.issue({1: build_camps})
        self.assertEqual(receipts[0][2], "")
        w.step()
        self.assertEqual(sum(1 for u in w.units.values() if u.owner == 1 and u.kind == "lumber_camp"), 2)

        for _ in range(12):
            next_orders = gov(w.observe(1))
            extra_builds = [o for o in next_orders if o.verb == "build" and o.item == "lumber_camp"]
            self.assertEqual(extra_builds, [], f"unexpected duplicate camp order at tick {w.tick}")
            w.issue({1: next_orders})
            w.step()

        self.assertEqual(sum(1 for u in w.units.values() if u.owner == 1 and u.kind == "lumber_camp"), 2)
        self.assertIn(builder, w.units)

    def test_unseen_fog_trees_are_never_counted_until_scouted(self):
        w, gov, _ = self._base_world()
        sight = self.rules.types["villager"].sight
        # Place 4 adjacent trees (400 total wood) along x = 25.5..28.5.
        # Position villagers so ONLY the first 2 trees (200 wood < 220) fall inside sight.
        near_trees = [w.resource("wood", (25.5, 16.5), 100), w.resource("wood", (26.5, 16.5), 100)]
        w.resource("wood", (27.5, 16.5), 100)
        w.resource("wood", (28.5, 16.5), 100)
        vx = 26.5 - sight + 0.25  # sees 25.5 and 26.5, does NOT see 27.5 or 28.5
        chopper = w.spawn(1, "villager", (vx, 16.5))
        w.spawn(1, "villager", (vx - 0.5, 17.5))

        view = w.observe(1)
        known_wood = [r for r in view.resources if r[1] == "wood"]
        self.assertEqual(len(known_wood), 2)
        self.assertEqual(sum(r[3] for r in known_wood), 200)

        handle = w.resource_handle(1, near_trees[0])
        w.issue({1: [Order(chopper, "gather", handle)]})

        # Even though 400 wood exists in the referee World, only 200 is observed -> no camp!
        orders = gov(w.observe(1))
        self.assertFalse(
            any(o.verb == "build" and o.item == "lumber_camp" for o in orders),
            orders,
        )

        # Now spawn a scout near the grove to reveal (27.5, 16.5) -> 300 known wood >= 220 -> camp ordered!
        w.spawn(1, "scout", (24.5, 16.5))
        view_after = w.observe(1)
        self.assertGreaterEqual(sum(r[3] for r in view_after.resources if r[1] == "wood"), 300)
        orders_after = gov(view_after)
        self.assertTrue(
            any(o.verb == "build" and o.item == "lumber_camp" for o in orders_after),
            orders_after,
        )

    def test_depleted_nodes_and_farms_are_excluded_from_patch_sum(self):
        # 1. Depleted trees neither contribute wood nor bridge separate live trees.
        w, gov, _ = self._base_world()
        t_left = w.resource("wood", (24.5, 16.5), 100)
        t_dead = w.resource("wood", (25.5, 16.5), 100)
        w.resource("wood", (26.5, 16.5), 100)
        w.resource("wood", (27.5, 16.5), 100)
        chopper = w.spawn(1, "villager", (24.5, 15.5))
        w.spawn(1, "scout", (26.5, 15.5))
        # Observe first, then deplete middle tree and observe depletion.
        w.observe(1)
        w.nodes[t_dead].amount = 0
        w._dirty = True
        handle = w.resource_handle(1, t_left)
        w.issue({1: [Order(chopper, "gather", handle)]})

        orders = gov(w.observe(1))
        self.assertFalse(
            any(o.verb == "build" and o.item == "lumber_camp" for o in orders),
            orders,
        )

        # 2. Adjacent farms (food) must not inflate a remote wild berry patch (100 food < 220).
        w2, gov2, _ = self._base_world()
        berry = w2.resource("food", (25.5, 16.5), 100)
        w2.spawn(1, "farm", (27.0, 16.0))
        w2.spawn(1, "farm", (27.0, 18.0))
        forager = w2.spawn(1, "villager", (24.5, 16.5))
        w2.spawn(1, "villager", (23.5, 16.5))
        b_handle = w2.resource_handle(1, berry)
        w2.issue({1: [Order(forager, "gather", b_handle)]})

        orders2 = gov2(w2.observe(1))
        self.assertFalse(
            any(o.verb == "build" and o.item == "mill" for o in orders2),
            orders2,
        )

    def test_dangerous_nodes_and_exposed_tower_zones_are_excluded(self):
        # 1. Visible hostile soldier within danger (6) makes part of grove unsafe -> remaining < 220.
        w, gov, _ = self._base_world()
        t0 = w.resource("wood", (24.5, 16.5), 100)
        w.resource("wood", (25.5, 16.5), 100)
        w.resource("wood", (26.5, 16.5), 100)
        w.resource("wood", (27.5, 16.5), 100)
        chopper = w.spawn(1, "villager", (23.5, 16.5))
        w.spawn(1, "scout", (27.5, 15.5))
        # Knight at (32.0, 16.5): dist to 27.5 is 4.5 (<6), to 26.5 is 5.5 (<6),
        # while 25.5 (6.5) and 24.5 (7.5) are safe (200 wood < 220).
        knight = w.spawn(2, "knight", (32.0, 16.5))
        w.issue({1: [Order(chopper, "gather", w.resource_handle(1, t0))]})

        orders = gov(w.observe(1))
        self.assertFalse(
            any(o.verb == "build" and o.item == "lumber_camp" for o in orders),
            orders,
        )

        # Removing the threat makes all 4 trees safe (400 >= 220) -> camp is ordered.
        w.kill(w.units[knight], 0)
        orders_safe = gov(w.observe(1))
        self.assertTrue(
            any(o.verb == "build" and o.item == "lumber_camp" for o in orders_safe),
            orders_safe,
        )

        # 2. Enemy tower exposure excludes covered trees when avoid_fire is enabled.
        cautious_book = _book(siting={"remember_structures": True, "avoid_fire": True})
        w2, gov2, _ = self._base_world(book=cautious_book)
        t_safe = w2.resource("wood", (24.5, 16.5), 100)
        w2.resource("wood", (25.5, 16.5), 100)
        w2.resource("wood", (26.5, 16.5), 100)
        w2.resource("wood", (27.5, 16.5), 100)
        chopper2 = w2.spawn(1, "villager", (23.5, 16.5))
        w2.spawn(1, "scout", (29.5, 15.5))
        # Enemy tower reach is 8, footprint 2 -> western edge at x=34.0 reaches down to x=26.0,
        # covering 26.5 and 27.5 while leaving 24.5 and 25.5 (200 wood < 220) safe.
        w2.spawn(2, "tower", (35.0, 16.0))
        w2.issue({1: [Order(chopper2, "gather", w2.resource_handle(1, t_safe))]})

        orders_tower = gov2(w2.observe(1))
        self.assertFalse(
            any(o.verb == "build" and o.item == "lumber_camp" for o in orders_tower),
            orders_tower,
        )

        # 3. A hostile soldier hidden in fog must never influence decisions (no fog leak).
        w3, gov3, _ = self._base_world()
        t_fog = w3.resource("wood", (24.5, 16.5), 100)
        w3.resource("wood", (25.5, 16.5), 100)
        w3.resource("wood", (26.5, 16.5), 100)
        w3.resource("wood", (27.5, 16.5), 100)
        chopper3 = w3.spawn(1, "villager", (24.5, 15.5))
        # Villager sight is 4..5; knight at (32.5, 16.5) is dist 8.06 from chopper3 (strictly in fog),
        # even though it is within danger=6 of trees at 27.5 and 26.5.
        w3.spawn(2, "knight", (32.5, 16.5))
        w3.issue({1: [Order(chopper3, "gather", w3.resource_handle(1, t_fog))]})
        view3 = w3.observe(1)
        self.assertEqual([v for v in view3.visible if v.owner == 2], [])
        self.assertGreaterEqual(sum(r[3] for r in view3.resources if r[1] == "wood"), 300)
        orders_fog = gov3(view3)
        self.assertTrue(
            any(o.verb == "build" and o.item == "lumber_camp" for o in orders_fog),
            orders_fog,
        )

    def test_real_landscape_grove_remote_camp_siting(self):
        book = _book(landscape=RECOMMENDED_LANDSCAPE, terrain_kind="open")
        cfg = Match(teams=(None, None), terrain="open")
        grid, homes, nodes = landscape_layout(cfg, False, book, seed=42)
        slots = [Slot(1, stock=(600, 600, 400, 300), age=1, facing=1), Slot(2, age=1, facing=-1)]
        w = World(grid, slots, seed=42, rules=self.rules, hz=2)
        home = homes[1]
        w.spawn(1, "town_center", home)
        w.spawn(1, "lumber_camp", (home[0] + 4, home[1]))
        w.spawn(1, "mill", (home[0] - 4, home[1]))
        w.spawn(1, "house", (home[0], home[1] - 4))
        w.resource("food", (home[0] - 4.5, home[1] + 1.5), 1000)
        w.spawn(2, "town_center", homes[2])
        forest_cells = _spawn_landscape_nodes(w, nodes)
        self.assertTrue(forest_cells)

        # Pick a remote forest tree that has an adjacent open land cell for a villager.
        camp_pos = (home[0] + 4, home[1])
        chosen = None
        for nid, cell in forest_cells.items():
            pos = w.nodes[nid].pos
            if dist(pos, camp_pos) < 8 or dist(pos, homes[2]) < 12:
                continue
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                nx, ny = cell[0] + dx, cell[1] + dy
                if w.grid.open(nx, ny, "land"):
                    chosen = (nid, pos, (nx + 0.5, ny + 0.5))
                    break
            if chosen:
                break
        self.assertIsNotNone(chosen, "expected a remote reachable landscape forest tree")
        nid, tree_pos, stand_pos = chosen

        chopper = w.spawn(1, "villager", stand_pos)
        w.spawn(1, "scout", stand_pos)
        w.issue({1: [Order(chopper, "gather", w.resource_handle(1, nid))]})

        gov = Governor(grid.rows, self.rules, book, "balanced", home, [homes[2]], cfg.cap, 1)
        orders = gov(w.observe(1))
        camp_orders = [o for o in orders if o.verb == "build" and o.item == "lumber_camp"]
        self.assertEqual(len(camp_orders), 1, orders)
        placed = camp_orders[0].point
        self.assertLess(dist(placed, tree_pos), book["tactics"]["camp_distance"])
        cells = w.grid.footprint(placed, self.rules.types["lumber_camp"].footprint)
        self.assertTrue(all(w.grid.buildable(x, y, "land") for x, y in cells))
        receipts = w.issue({1: camp_orders})
        self.assertEqual(receipts[0][2], "")


class RiverAndShoreCompatibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = Rules.load()

    def test_open_landscape_river_never_builds_dock_or_trains_ships(self):
        cfg = Match(teams=(None, None), terrain="open", hz=2, interval=2, limit_s=60)
        base_book = _book(landscape=RECOMMENDED_LANDSCAPE)
        found_row0_river = False

        for seed in (1, 7, 19, 42):
            grid, homes, nodes = landscape_layout(cfg, False, base_book, seed=seed)
            if "~" in grid.rows[0]:
                found_row0_river = True
            for terrain_kind in (None, "open"):
                book = dict(base_book)
                if terrain_kind is not None:
                    book["terrain_kind"] = terrain_kind
                gov = Governor(grid.rows, self.rules, book, "balanced", homes[1], [homes[2]], cfg.cap, 1)
                self.assertIsNone(gov.shore, f"seed={seed}, terrain_kind={terrain_kind}")

        self.assertTrue(found_row0_river, "expected at least one landscape seed with river on row 0")

        # Also check a synthetic mid-map horizontal river (not touching row 0) without terrain_kind.
        mid_rows = ["." * 36] * 16 + ["~" * 16 + "=" * 4 + "~" * 16] * 2 + ["." * 36] * 18
        gov_mid = Governor(mid_rows, self.rules, _book(), "balanced", (10.0, 10.0), [(26.0, 26.0)], 100, 1)
        self.assertIsNone(gov_mid.shore)

        # Run a real World on an open landscape river map in Age 2 with abundant stock:
        # Governor must never issue a dock build or any naval unit training order.
        grid, homes, nodes = landscape_layout(cfg, False, base_book, seed=42)
        slots = [
            Slot(1, stock=(1200, 1200, 800, 400), age=2, cap=100, facing=1),
            Slot(2, stock=(1200, 1200, 800, 400), age=2, cap=100, facing=-1),
        ]
        w = World(grid, slots, seed=42, rules=self.rules, hz=2, limit_s=40)
        for s_id, home in homes.items():
            w.spawn(s_id, "town_center", home)
            for dx in (-2.5, -1.5, -0.5, 0.5):
                w.spawn(s_id, "villager", (home[0] + dx, home[1] + 2.5))
        _spawn_landscape_nodes(w, nodes)

        naval_items = {"dock", "fishing_ship", "galley", "fire_ship", "cannon_galleon", "transport"}
        bots = {
            1: Governor(grid.rows, self.rules, base_book, "balanced", homes[1], [homes[2]], 100, 1),
            2: Governor(
                grid.rows, self.rules, dict(base_book, terrain_kind="open"),
                "balanced", homes[2], [homes[1]], 100, -1,
            ),
        }
        seen_orders = []
        for _ in range(15):
            intents = {}
            for s_id, bot in bots.items():
                ords = bot(w.observe(s_id))
                seen_orders.extend(ords)
                intents[s_id] = ords
            w.advance(intents, until=w.time + 2.0)

        bad = [o for o in seen_orders if o.item in naval_items]
        self.assertEqual(bad, [], f"unexpected naval orders on open river map: {bad}")

    def test_coast_and_islands_compatibility_and_terrain_kind_validation(self):
        # 1. Coast with and without terrain_kind="coast" keeps shore=20 and builds dock.
        cfg_coast = Match(teams=(None, None), terrain="coast", hz=2)
        book_coast = _book(landscape=RECOMMENDED_LANDSCAPE)
        grid_c, homes_c, _ = landscape_layout(cfg_coast, False, book_coast, seed=11)

        gov_default = Governor(grid_c.rows, self.rules, book_coast, "balanced", homes_c[1], [homes_c[2]], 100, 1)
        gov_explicit = Governor(
            grid_c.rows, self.rules, dict(book_coast, terrain_kind="coast"),
            "balanced", homes_c[1], [homes_c[2]], 100, 1,
        )
        self.assertEqual(gov_default.shore, 20)
        self.assertEqual(gov_explicit.shore, 20)

        # Real World coast run: Governor orders a dock when given resources.
        w_c = World(grid_c, [Slot(1, stock=(800, 800, 400, 200), age=1, facing=1), Slot(2, age=1)], rules=self.rules, hz=2)
        w_c.spawn(1, "town_center", homes_c[1])
        w_c.spawn(1, "lumber_camp", (homes_c[1][0] + 4, homes_c[1][1] - 4))
        w_c.spawn(1, "mill", (homes_c[1][0] - 4, homes_c[1][1] - 4))
        w_c.spawn(1, "house", (homes_c[1][0] - 4, homes_c[1][1] - 8))
        w_c.spawn(1, "house", (homes_c[1][0] + 4, homes_c[1][1] - 8))
        w_c.resource("food", (homes_c[1][0] - 4.5, homes_c[1][1] - 2.5), 1000)
        w_c.spawn(1, "villager", (homes_c[1][0], 19.5))
        w_c.spawn(2, "town_center", homes_c[2])
        coast_orders = gov_default(w_c.observe(1))
        self.assertTrue(
            any(o.verb == "build" and o.item == "dock" for o in coast_orders),
            coast_orders,
        )

        # 2. Islands: terrain_kind="islands" detects south shore (not row 0), matching IslandGovernor.
        grid_i, points_i = island_layout(2, 36, {})
        gov_isl = Governor(
            grid_i.rows, self.rules, _book(terrain_kind="islands"),
            "balanced", points_i[0], [points_i[1]], 100, 1,
        )
        igov = IslandGovernor(grid_i.rows, self.rules, _book(), "balanced", points_i[0], [points_i[1]], 100, 1)
        self.assertEqual(gov_isl.shore, igov.shore)
        self.assertGreater(gov_isl.shore, 0)

        # 3. Invalid terrain_kind values are rejected.
        for bad in ("river", "", 123, True):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    Governor(grid_c.rows, self.rules, _book(terrain_kind=bad), "balanced", homes_c[1], [homes_c[2]], 100, 1)

        # 4. Ship in fight() when shore is None does not crash.
        w_ship = World(Grid.plain(32, 32, water_y=16), [Slot(1, age=2), Slot(2, age=2)], rules=self.rules, hz=2)
        w_ship.spawn(1, "town_center", (8.0, 8.0))
        w_ship.spawn(1, "galley", (8.5, 22.5))
        w_ship.spawn(1, "galley", (10.5, 22.5))
        w_ship.spawn(2, "town_center", (24.0, 8.0))
        gov_open = Governor(
            w_ship.grid.rows, self.rules, _book(terrain_kind="open"),
            "balanced", (8.0, 8.0), [(24.0, 8.0)], 100, 1,
        )
        self.assertIsNone(gov_open.shore)
        orders_ship = gov_open(w_ship.observe(1))
        self.assertTrue(any(o.verb == "assault" for o in orders_ship), orders_ship)

    def test_camp_siting_and_river_shore_reflect_symmetrically(self):
        book = _book(landscape=RECOMMENDED_LANDSCAPE, terrain_kind="open")
        cfg = Match(teams=(None, None), terrain="open", hz=2)
        camp_points = []
        width = None
        for reverse in (False, True):
            grid, homes, nodes = landscape_layout(cfg, reverse, book, seed=7)
            width = grid.width
            facing = -1 if reverse else 1
            w = World(
                grid,
                [
                    Slot(1, stock=(600, 600, 300, 200), age=1, facing=facing),
                    Slot(2, age=1, facing=-facing),
                ],
                seed=7,
                rules=self.rules,
                hz=2,
            )
            home = homes[1]
            w.spawn(1, "town_center", home)
            w.spawn(1, "lumber_camp", (home[0] + facing * 4, home[1]))
            w.spawn(1, "mill", (home[0] - facing * 4, home[1]))
            w.spawn(1, "house", (home[0], home[1] - 4))
            w.resource("food", (home[0] - facing * 4.5, home[1] + 1.5), 1000)
            w.spawn(2, "town_center", homes[2])
            _spawn_landscape_nodes(w, nodes)

            # Place a mirrored 4-tree remote grove of 100 wood each (guaranteed clear & mirrored).
            gx = width - 26.5 if reverse else 26.5
            step = -1.0 if reverse else 1.0
            pts = [(gx, 10.5), (gx + step, 10.5), (gx, 11.5), (gx + step, 11.5)]
            if not all(w.grid.open(floor(x), floor(y), "land") for x, y in pts):
                continue
            tids = [w.resource("wood", p, 100) for p in pts]
            chopper = w.spawn(1, "villager", (gx - step, 10.5))
            w.spawn(1, "scout", (gx - step, 11.5))
            w.issue({1: [Order(chopper, "gather", w.resource_handle(1, tids[0]))]})

            gov = Governor(grid.rows, self.rules, book, "balanced", home, [homes[2]], cfg.cap, facing)
            self.assertIsNone(gov.shore)
            orders = gov(w.observe(1))
            camps = [o.point for o in orders if o.verb == "build" and o.item == "lumber_camp"]
            self.assertEqual(len(camps), 1, orders)
            camp_points.append(camps[0])

        self.assertEqual(len(camp_points), 2)
        (x0, y0), (x1, y1) = camp_points
        self.assertAlmostEqual(x0 + x1, width)
        self.assertAlmostEqual(y0, y1)


if __name__ == "__main__":
    unittest.main()
