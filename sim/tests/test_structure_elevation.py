"""Unit tests for symmetric integer-boundary elevation sampling in sim.battlefield.

Covers 2x2, 3x3, and 4x4 structures, 1x1 structures, mobile units on exact integer
coordinates and ordinary interior ground, map edges, legacy/plain grids, disabled
elevation, horizontal/vertical/both-axis mirror invariance, and full World combat
shooting/damage symmetry without modifying Grid navigation, spawning, or sight.
"""
from __future__ import annotations

import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.battlefield import Battlefield, _elevation_at


class _LegacyGrid:
    """Grid-like stand-in without an ``elevation`` attribute."""


class _InertGrid:
    """Grid-like stand-in whose ``elevation`` attribute is not callable."""

    elevation = None


def _mirror_heights(heights, *, flip_x: bool, flip_y: bool):
    rows = [list(reversed(row)) if flip_x else list(row) for row in heights]
    if flip_y:
        rows.reverse()
    return rows


def _mirror_point(point, width: int, height: int, *, flip_x: bool, flip_y: bool):
    x, y = point
    return (
        width - x if flip_x else x,
        height - y if flip_y else y,
    )


class StructureElevationSamplingTests(unittest.TestCase):
    def test_even_2x2_and_4x4_structure_centers_invariant_under_all_mirrors(self):
        width, height = 18, 16
        rows = ["." * width for _ in range(height)]
        heights = [[0] * width for _ in range(height)]

        # 2x2 farm at (10.0, 8.0) -> footprint {(9,7), (10,7), (9,8), (10,8)} -> mean 5/4 = 1.25
        heights[7][9] = 1
        heights[7][10] = 1
        heights[8][9] = 2
        heights[8][10] = 1

        # 4x4 castle at (6.0, 12.0) -> footprint x in 4..7, y in 10..13
        # Outer ring height = 3, central 2x2 cells {(5,11),(6,11),(5,12),(6,12)} = {0,1,2,3} -> mean 1.5
        for cy in range(10, 14):
            for cx in range(4, 8):
                heights[cy][cx] = 3
        heights[11][5] = 0
        heights[11][6] = 1
        heights[12][5] = 2
        heights[12][6] = 3

        # Corner 2x2 building at (1.0, 1.0) -> cells {(0,0),(1,0),(0,1),(1,1)} -> mean 1.75
        heights[0][0] = 0
        heights[0][1] = 2
        heights[1][0] = 3
        heights[1][1] = 2

        rules = Rules.load()
        cases = (
            ("farm", (10.0, 8.0), 1.25),
            ("castle", (6.0, 12.0), 1.5),
            ("house", (1.0, 1.0), 1.75),
        )
        for flip_x in (False, True):
            for flip_y in (False, True):
                m_heights = _mirror_heights(heights, flip_x=flip_x, flip_y=flip_y)
                grid = Grid(rows, heights=m_heights)
                w = World(grid, [Slot(1)], rules=rules)
                for kind, base_pos, expected in cases:
                    pos = _mirror_point(base_pos, width, height, flip_x=flip_x, flip_y=flip_y)
                    uid = w.spawn(1, kind, pos)
                    with self.subTest(kind=kind, flip_x=flip_x, flip_y=flip_y):
                        self.assertEqual(_elevation_at(w.grid, w.units[uid].pos), expected)

    def test_odd_1x1_and_3x3_structures_keep_single_center_cell(self):
        width, height = 16, 14
        rows = ["." * width for _ in range(height)]
        heights = [[3] * width for _ in range(height)]

        # 3x3 barracks centered at (5.5, 6.5) -> single center cell (5, 6) = 1, surrounded by 3s.
        heights[6][5] = 1
        # 1x1 wall centered at (11.5, 4.5) -> single cell (11, 4) = 2.
        heights[4][11] = 2

        rules = Rules.load()
        for flip_x in (False, True):
            for flip_y in (False, True):
                grid = Grid(rows, heights=_mirror_heights(heights, flip_x=flip_x, flip_y=flip_y))
                w = World(grid, [Slot(1)], rules=rules)
                b_pos = _mirror_point((5.5, 6.5), width, height, flip_x=flip_x, flip_y=flip_y)
                wall_pos = _mirror_point((11.5, 4.5), width, height, flip_x=flip_x, flip_y=flip_y)
                bid = w.spawn(1, "barracks", b_pos)
                wid = w.spawn(1, "wall", wall_pos)
                with self.subTest(flip_x=flip_x, flip_y=flip_y):
                    self.assertEqual(_elevation_at(w.grid, w.units[bid].pos), 1.0)
                    self.assertEqual(_elevation_at(w.grid, w.units[bid].pos), float(w.grid.elevation(w.units[bid].pos)))
                    self.assertEqual(_elevation_at(w.grid, w.units[wid].pos), 2.0)
                    self.assertEqual(_elevation_at(w.grid, w.units[wid].pos), float(w.grid.elevation(w.units[wid].pos)))

    def test_mobile_exact_integer_coordinates_and_ordinary_ground(self):
        width, height = 14, 12
        rows = ["." * width for _ in range(height)]
        heights = [[(x + 2 * y) % 4 for x in range(width)] for y in range(height)]

        # Check all four coordinate classes: exact int x, exact int y, both int, and interior float.
        points = (
            ((6.0, 4.35), (heights[4][5] + heights[4][6]) / 2.0),
            ((6.25, 4.0), (heights[3][6] + heights[4][6]) / 2.0),
            ((6.0, 4.0), (heights[3][5] + heights[3][6] + heights[4][5] + heights[4][6]) / 4.0),
            ((6.37, 4.82), float(heights[4][6])),
        )
        for flip_x in (False, True):
            for flip_y in (False, True):
                grid = Grid(rows, heights=_mirror_heights(heights, flip_x=flip_x, flip_y=flip_y))
                for pt, expected in points:
                    mpt = _mirror_point(pt, width, height, flip_x=flip_x, flip_y=flip_y)
                    with self.subTest(pt=pt, flip_x=flip_x, flip_y=flip_y):
                        self.assertEqual(_elevation_at(grid, mpt), expected)

        # Ordinary non-integer ground matches raw Grid.elevation exactly everywhere.
        base_grid = Grid(rows, heights=heights)
        for y in range(height):
            for x in range(width):
                pt = (x + 0.37, y + 0.73)
                self.assertEqual(_elevation_at(base_grid, pt), float(base_grid.elevation(pt)))

    def test_map_edges_and_out_of_bounds(self):
        # Opposite borders have distinct heights to catch any negative-index wraparound.
        heights = [
            [1, 0, 0, 3],
            [2, 0, 0, 3],
            [0, 1, 2, 3],
        ]
        grid = Grid(["." * 4 for _ in range(3)], heights=heights)

        # Left/top edges clamp to in-bounds cell(s) without wrapping to -1.
        self.assertEqual(_elevation_at(grid, (0.0, 0.0)), 1.0)
        self.assertEqual(_elevation_at(grid, (0.0, 1.5)), 2.0)
        self.assertEqual(_elevation_at(grid, (1.5, 0.0)), 0.0)
        self.assertEqual(_elevation_at(grid, (0.0, 1.0)), 1.5)  # avg of (0,0)=1 and (0,1)=2
        self.assertEqual(_elevation_at(grid, (3.0, 0.0)), 1.5)  # avg of (2,0)=0 and (3,0)=3
        self.assertEqual(_elevation_at(grid, (3.0, 2.5)), 2.5)  # avg of (2,2)=2 and (3,2)=3

        # 1x1 map handles exact (0, 0) and interior points cleanly.
        tiny = Grid(["."], heights=[[2]])
        self.assertEqual(_elevation_at(tiny, (0.0, 0.0)), 2.0)
        self.assertEqual(_elevation_at(tiny, (0.5, 0.5)), 2.0)

        # Out-of-bounds coordinates still raise ValueError via Grid.elevation.
        for bad in ((-0.1, 0.5), (4.0, 0.5), (0.5, -0.1), (0.5, 3.0)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                _elevation_at(grid, bad)

    def test_legacy_plain_and_disabled_elevation_unchanged(self):
        rules = Rules.load()
        bf_active = Battlefield({"elevation": {"high_multiplier": 1.25, "low_multiplier": 0.75}})
        w = World(Grid.plain(16, 16), [Slot(1), Slot(2)], rules=rules)
        k = w.spawn(1, "knight", (8.0, 8.0))
        f = w.spawn(2, "farm", (10.0, 8.0))

        # Plain Grid (no explicit heights) is 0 everywhere including exact integer boundaries.
        self.assertEqual(_elevation_at(w.grid, w.units[k].pos), 0.0)
        self.assertEqual(_elevation_at(w.grid, w.units[f].pos), 0.0)
        self.assertEqual(bf_active.adjust(w, w.units[k], w.units[f], 11), 11)

        # Legacy grids without callable elevation keep 0.0 default.
        for legacy in (_LegacyGrid(), _InertGrid()):
            with self.subTest(grid=type(legacy).__name__):
                self.assertEqual(_elevation_at(legacy, (10.0, 8.0)), 0.0)
                w.grid = legacy
                self.assertEqual(bf_active.adjust(w, w.units[k], w.units[f], 11), 11)

        # Disabled / neutral elevation rules leave damage untouched on sloped maps.
        heights = [[2 if x < 9 else 0 for x in range(16)] for _ in range(16)]
        sloped = World(Grid(["." * 16] * 16, heights=heights), [Slot(1), Slot(2)], rules=rules)
        sk = sloped.spawn(1, "knight", (7.5, 8.5))
        sf = sloped.spawn(2, "farm", (10.0, 8.0))
        for cfg in (None, {}, {"elevation": None}, {"elevation": {"high_multiplier": 1.0, "low_multiplier": 1.0}}):
            with self.subTest(cfg=cfg):
                bf = Battlefield(cfg)
                self.assertEqual(bf.adjust(sloped, sloped.units[sk], sloped.units[sf], 11), 11)

    def test_attacker_and_target_shooting_and_damage_mirror_in_world(self):
        """Both attacker and target use _elevation_at; shooting and damage mirror identically."""
        width, height = 22, 16
        rows = ["." * width for _ in range(height)]
        h_fwd = [[1] * width for _ in range(height)]
        # 2x2 tower at (6.0, 8.0) -> footprint {(5,7),(6,7),(5,8),(6,8)}: heights [2,1,2,2] -> mean 1.75
        h_fwd[7][5] = 2
        h_fwd[7][6] = 1
        h_fwd[8][5] = 2
        h_fwd[8][6] = 2
        # 2x2 enemy farm at (12.0, 8.0) -> footprint {(11,7),(12,7),(11,8),(12,8)}: heights [1,1,2,1] -> mean 1.25
        h_fwd[8][11] = 2
        # Mobile archer on exact integer x at (9.0, 4.5) -> cells (8,4)=2, (9,4)=1 -> mean 1.5
        h_fwd[4][8] = 2
        h_fwd[4][9] = 1

        h_rev = _mirror_heights(h_fwd, flip_x=True, flip_y=False)
        rules = Rules.load()
        systems = {"battlefield": {"elevation": {"high_multiplier": 1.15, "low_multiplier": 0.85}}}

        def run_skirmish(reverse: bool):
            grid = Grid(rows, heights=h_rev if reverse else h_fwd)
            slots = [
                Slot(1, None, facing=-1 if reverse else 1),
                Slot(2, None, facing=1 if reverse else -1),
            ]
            w = World(grid, slots, seed=17, rules=rules, hz=2, trace=True, systems=systems)
            px = lambda p: _mirror_point(p, width, height, flip_x=reverse, flip_y=False)
            tower = w.spawn(1, "tower", px((6.0, 8.0)))
            farm = w.spawn(2, "farm", px((12.0, 8.0)))
            archer = w.spawn(2, "archer", px((9.0, 4.5)))
            knight = w.spawn(1, "knight", px((10.5, 7.5)))  # height 1 at (10,7) -> downhill vs farm 1.25

            # Order tower -> farm (1.75 vs 1.25 -> high_multiplier),
            # archer -> tower (1.5 vs 1.75 -> low_multiplier),
            # knight -> farm (1.0 vs 1.25 -> low_multiplier).
            w.issue({
                1: (
                    Order(tower, "attack", w.contact_id(1, farm)),
                    Order(knight, "attack", w.contact_id(1, farm)),
                ),
                2: (
                    Order(archer, "attack", w.contact_id(2, tower)),
                ),
            })
            elevations = (
                _elevation_at(w.grid, w.units[tower].pos),
                _elevation_at(w.grid, w.units[farm].pos),
                _elevation_at(w.grid, w.units[archer].pos),
                _elevation_at(w.grid, w.units[knight].pos),
            )
            for _ in range(10):
                w.step()
            fires = [(e["tick"], e["actor"], e["target"]) for e in w.events if e["event"] == "fire"]
            damages = [
                (e["tick"], e["actor"], e["target"], e["damage"], round(e["hp"], 9))
                for e in w.events
                if e["event"] == "damage"
            ]
            hps = (
                round(w.units[tower].hp, 9),
                round(w.units[farm].hp, 9),
                round(w.units[archer].hp, 9),
            )
            return elevations, fires, damages, hps

        fwd = run_skirmish(False)
        rev = run_skirmish(True)
        self.assertEqual(fwd[0], (1.75, 1.25, 1.5, 1.0))
        self.assertEqual(fwd[0], rev[0])
        self.assertGreater(len(fwd[1]), 0)
        self.assertEqual(fwd[1], rev[1])
        self.assertGreater(len(fwd[2]), 0)
        self.assertEqual(fwd[2], rev[2])
        self.assertEqual(fwd[3], rev[3])

        # Verify equal averaged elevations from different tile layouts produce zero delta (unchanged damage).
        bf = Battlefield(systems["battlefield"])
        eq_heights = [[1] * 16 for _ in range(16)]
        eq_heights[7][4] = 2   # tower at (5.0, 8.0): {(4,7)=2, others=1} -> 1.25
        eq_heights[8][10] = 2  # farm at (10.0, 8.0): {(10,8)=2, others=1} -> 1.25
        for flip_x in (False, True):
            for flip_y in (False, True):
                g = Grid(["." * 16] * 16, heights=_mirror_heights(eq_heights, flip_x=flip_x, flip_y=flip_y))
                w = World(g, [Slot(1), Slot(2)], rules=rules)
                t = w.spawn(1, "tower", _mirror_point((5.0, 8.0), 16, 16, flip_x=flip_x, flip_y=flip_y))
                f = w.spawn(2, "farm", _mirror_point((10.0, 8.0), 16, 16, flip_x=flip_x, flip_y=flip_y))
                self.assertEqual(_elevation_at(w.grid, w.units[t].pos), 1.25)
                self.assertEqual(_elevation_at(w.grid, w.units[f].pos), 1.25)
                self.assertEqual(bf.adjust(w, w.units[t], w.units[f], 10), 10)

    def test_grid_navigation_spawning_and_visibility_unchanged(self):
        """Fixing Battlefield elevation sampling does not alter Grid.elevation, routing, landing, or sight."""
        heights = [[1] * 16 for _ in range(16)]
        heights[8][9] = 2
        grid = Grid(["." * 16] * 16, heights=heights)

        # Grid.elevation remains the raw floor-based single-cell lookup.
        self.assertEqual(grid.elevation((10.0, 8.0)), 1)
        self.assertEqual(_elevation_at(grid, (10.0, 8.0)), 1.25)

        # Passability, route, spawn landing (around), and visibility are unaffected by Battlefield elevation.
        plain = Grid.plain(16, 16)
        self.assertEqual(grid.open(9, 8, "land"), plain.open(9, 8, "land"))
        self.assertEqual(grid.buildable(9, 8, "land"), plain.buildable(9, 8, "land"))
        self.assertEqual(grid.allows((10.0, 8.0), "land"), plain.allows((10.0, 8.0), "land"))
        self.assertEqual(
            grid.route((2.5, 8.5), (13.5, 8.5), "land", 0.5),
            plain.route((2.5, 8.5), (13.5, 8.5), "land", 0.5),
        )
        self.assertEqual(
            grid.around((10.0, 8.0), 2.0, "land"),
            plain.around((10.0, 8.0), 2.0, "land"),
        )

        rules = Rules.load()
        systems = {"battlefield": {"elevation": {"high_multiplier": 1.15, "low_multiplier": 0.85}}}
        w_sloped = World(grid, [Slot(1), Slot(2)], rules=rules, systems=systems)
        w_flat = World(plain, [Slot(1), Slot(2)], rules=rules, systems=systems)
        for w in (w_sloped, w_flat):
            w.spawn(1, "archer", (4.5, 8.5))
            w.spawn(2, "farm", (10.0, 8.0))
        self.assertEqual(
            sorted(c.pos for c in w_sloped.observe(1).visible),
            sorted(c.pos for c in w_flat.observe(1).visible),
        )


if __name__ == "__main__":
    unittest.main()
