"""Equivalence and cache-invalidation checks for Grid.navigation_mask and NativeAPI._mask."""
from __future__ import annotations

import unittest

from sim import Grid, Order, Slot, World
from sim.match import Match, openings, setup
from sim.native import NativeAPI


def _mask_api() -> NativeAPI:
    return NativeAPI("<pure-python>", None, dict.fromkeys(
        ("aoes_visible", "aoes_straight", "aoes_route", "aoes_advance")))


def _idx(grid: Grid, x: int, y: int) -> int:
    return y * grid.width + x


def _observe_all(w: World) -> None:
    for seat in w.players:
        w.observe(seat)


class MaskLayerTests(unittest.TestCase):
    def _assert_masks(self, api: NativeAPI, grid: Grid) -> dict[str, bytearray]:
        cached = {}
        for medium in ("land", "water"):
            expected = bytearray(grid.open(x, y, medium)
                                 for y in range(grid.height) for x in range(grid.width))
            direct = grid.navigation_mask(medium)
            self.assertIsInstance(direct, bytearray)
            self.assertEqual(direct, expected)
            buf, _ptr, nc, width, height = api._mask(grid, medium)
            self.assertEqual((nc, width, height), (grid.width * grid.height, grid.width, grid.height))
            self.assertEqual(buf, expected)
            self.assertIs(api._mask(grid, medium)[0], buf)
            cached[medium] = buf
        return cached

    def _gate_bits(self, api: NativeAPI, w: World, seat: int, cell: int) -> tuple[int, int]:
        return (self._assert_masks(api, w.routes[seat])["land"][cell],
                self._assert_masks(api, w.travel_grid(seat))["land"][cell])

    def test_terrain_heights_coast_shallows_narrow_and_structures(self):
        rows = ["..#...~~~~", "..#.#.~~~~", "..=.#.~~~~", "..#.#.=~~~", "..#...~~~~"]
        heights = [[(x + y) % 4 for x in range(10)] for y in range(5)]
        w = World(Grid(rows, heights), [Slot(1, stock=(0, 400, 0, 0))], seed=7, hz=2)
        w.spawn(1, "villager", (0.5, 2.5))
        w.spawn(1, "galley", (9.5, 0.5))
        _observe_all(w)
        api = _mask_api()

        base = self._assert_masks(api, w.grid)
        self._assert_masks(api, w.routes[1])
        for x, y, land, water in ((2, 2, 1, 1), (6, 3, 1, 1), (3, 2, 1, 0), (4, 2, 0, 0)):
            i = _idx(w.grid, x, y)
            self.assertEqual((base["land"][i], base["water"][i]), (land, water))

        uids = (w.spawn(1, "house", (1, 1)), w.spawn(1, "farm", (1, 4)), w.spawn(1, "dock", (7.5, 1.5)))
        _observe_all(w)
        built = self._assert_masks(api, w.grid)
        self._assert_masks(api, w.routes[1])
        self.assertIsNot(built["land"], base["land"])
        self.assertIsNot(built["water"], base["water"])
        for x, y, land, water in ((0, 0, 0, 0), (0, 3, 1, 0), (7, 1, 0, 0)):
            i = _idx(w.grid, x, y)
            self.assertEqual((built["land"][i], built["water"][i]), (land, water))

        for uid in uids:
            w.kill(w.units[uid], 0)
        _observe_all(w)
        restored = self._assert_masks(api, w.grid)
        self._assert_masks(api, w.routes[1])
        self.assertEqual((restored["land"], restored["water"]), (base["land"], base["water"]))

    def test_dynamic_forest_clear_and_walkable_farm_across_fog(self):
        grid = Grid.plain(24, 5)
        grid.set_forest([(5, 2)])
        w = World(grid, [Slot(1, stock=(0, 300, 0, 0)), Slot(3)], seed=11, hz=2)
        w.spawn(1, "mill", (3, 2))
        chopper = w.spawn(1, "villager", (6.5, 2.5))
        builder = w.spawn(1, "villager", (8.5, 1.5))
        scout = w.spawn(3, "scout", (11.5, 2.5))
        tree = w.resource("wood", (7.5, 2.5), 1, blocks=True)
        _observe_all(w)
        api = _mask_api()

        m0, r1_0 = self._assert_masks(api, w.grid)["land"], self._assert_masks(api, w.routes[1])["land"]
        self.assertEqual((m0[_idx(w.grid, 5, 2)], m0[_idx(w.grid, 7, 2)]), (0, 0))
        self.assertEqual(self._assert_masks(api, w.routes[3])["land"][_idx(w.grid, 7, 2)], 0)

        w.advance({3: [Order(scout, "move", point=(22.5, 2.5))]}, until=8)
        w.observe(3)
        rev3, buf3 = w.routes[3].revision, self._assert_masks(api, w.routes[3])["land"]

        w.advance({1: [Order(chopper, "gather", w.resource_handle(1, tree)),
                       Order(builder, "build", point=(10, 2), item="farm")]}, until=25)
        _observe_all(w)
        self.assertEqual((w.counts["tree_cleared"], w.constructed[1, "farm"]), (1, 1))
        m1, r1_1 = self._assert_masks(api, w.grid)["land"], self._assert_masks(api, w.routes[1])["land"]
        self.assertIsNot(m1, m0)
        self.assertIsNot(r1_1, r1_0)
        self.assertEqual((m1[_idx(w.grid, 5, 2)], m1[_idx(w.grid, 7, 2)]), (0, 1))
        self.assertEqual((r1_1[_idx(w.grid, 9, 1)], m1[_idx(w.grid, 9, 1)]), (1, 1))
        self.assertEqual(w.routes[3].revision, rev3)
        self.assertIs(api._mask(w.routes[3], "land")[0], buf3)
        self.assertEqual(buf3[_idx(w.grid, 7, 2)], 0)

        w.advance({3: [Order(scout, "move", point=(10.5, 2.5))]}, until=37)
        w.observe(3)
        self.assertGreater(w.routes[3].revision, rev3)
        r3_1 = self._assert_masks(api, w.routes[3])["land"]
        self.assertIsNot(r3_1, buf3)
        self.assertEqual(r3_1[_idx(w.grid, 7, 2)], 1)

    def test_gate_permissions_per_seat_fog_privacy_and_rescout(self):
        w = World(Grid.plain(26, 5), [Slot(1, 4), Slot(5, 4), Slot(9, 7)],
                  systems={"relations": {"gates": ["wall"]}}, seed=29, hz=2)
        for y in (0, 1, 3, 4):
            w.spawn(1, "wall", (8.5, y + 0.5))
        gate = w.spawn(1, "wall", (8.5, 2.5))
        partner = w.spawn(5, "scout", (10.5, 2.5))
        w.spawn(9, "villager", (6.5, 2.5))
        _observe_all(w)
        api, cell = _mask_api(), _idx(w.grid, 8, 2)

        self.assertEqual(self._assert_masks(api, w.grid)["land"][cell], 0)
        self.assertEqual((self._gate_bits(api, w, 1, cell), self._gate_bits(api, w, 5, cell),
                          self._gate_bits(api, w, 9, cell)), ((1, 1), (0, 0), (0, 0)))

        w.advance({1: [Order(gate, "gate_allow", 5)]}, until=1)
        _observe_all(w)
        self.assertEqual((self._gate_bits(api, w, 5, cell), self._gate_bits(api, w, 9, cell)), ((1, 1), (0, 0)))

        # Fogged revoke and fogged grant must stay invisible until partner re-scouts.
        for verb, stale, after, t0, t1, t2 in (
            ("gate_revoke", 1, 0, 11, 12, 22),
            ("gate_allow", 0, 1, 32, 33, 43),
        ):
            w.advance({5: [Order(partner, "move", point=(24.5, 2.5))]}, until=t0)
            w.observe(5)
            self.assertNotIn(gate, w.players[5].visible)
            rev0, buf0 = w.routes[5].revision, self._assert_masks(api, w.routes[5])["land"]
            w.advance({1: [Order(gate, verb, 5)]}, until=t1)
            w.observe(5)
            self.assertEqual(w.routes[5].revision, rev0)
            self.assertIs(api._mask(w.routes[5], "land")[0], buf0)
            self.assertEqual((buf0[cell], self._assert_masks(api, w.travel_grid(5))["land"][cell]), (stale, 0))

            w.advance({5: [Order(partner, "move", point=(10.5, 2.5))]}, until=t2)
            w.observe(5)
            self.assertIn(gate, w.players[5].visible)
            self.assertGreater(w.routes[5].revision, rev0)
            buf1 = self._assert_masks(api, w.routes[5])["land"]
            self.assertIsNot(buf1, buf0)
            self.assertEqual((buf1[cell], self._assert_masks(api, w.travel_grid(5))["land"][cell]), (after, after))

        w.advance({1: [Order(gate, "gate_lock")]}, until=44)
        _observe_all(w)
        self.assertEqual((self._gate_bits(api, w, 1, cell), self._gate_bits(api, w, 5, cell)), ((0, 0), (0, 0)))

    def test_same_revision_forked_worlds_isolate_masks(self):
        w = World(Grid.plain(16, 6), [Slot(1, 4), Slot(5, 4)],
                  systems={"relations": {"gates": ["wall"]}}, seed=19, hz=2)
        g1, g2 = w.spawn(1, "wall", (6.5, 1.5)), w.spawn(1, "wall", (6.5, 4.5))
        w.spawn(5, "scout", (8.5, 3.0))
        _observe_all(w)
        api = _mask_api()
        for grid in (w.grid, w.routes[1], w.routes[5], w.travel_grid(1), w.travel_grid(5)):
            self._assert_masks(api, grid)

        other = w.fork()
        w.advance({1: [Order(g1, "gate_allow", 5)]}, until=0.5)
        other.advance({1: [Order(g2, "gate_allow", 5)]}, until=0.5)
        _observe_all(w)
        _observe_all(other)

        c1, c2 = _idx(w.grid, 6, 1), _idx(w.grid, 6, 4)
        self.assertEqual(w.routes[5].revision, other.routes[5].revision)
        self.assertEqual((w.travel_grid(5).revision, other.travel_grid(5).revision), (w.grid.revision,) * 2)
        for layer, want in ((w.routes[5], (1, 0)), (w.travel_grid(5), (1, 0)),
                            (other.routes[5], (0, 1)), (other.travel_grid(5), (0, 1))):
            m = self._assert_masks(api, layer)["land"]
            self.assertEqual((m[c1], m[c2]), want)

        w.spawn(1, "house", (12, 2))
        other.spawn(1, "house", (12, 4))
        _observe_all(w)
        _observe_all(other)
        self.assertEqual((w.grid.revision, w.routes[1].revision), (other.grid.revision, other.routes[1].revision))
        p1, p2 = _idx(w.grid, 11, 1), _idx(w.grid, 11, 3)
        self.assertEqual((self._assert_masks(api, w.grid)["land"][p1], self._assert_masks(api, w.grid)["land"][p2]), (0, 1))
        self.assertEqual((self._assert_masks(api, other.grid)["land"][p1], self._assert_masks(api, other.grid)["land"][p2]), (1, 0))
        self.assertEqual((self._assert_masks(api, w.routes[1])["land"][p1], self._assert_masks(api, other.routes[1])["land"][p1]), (0, 1))

    def test_generated_terrain_seeds_match_navigation_mask(self):
        api, book = _mask_api(), openings()
        book["landscape"] = dict(hills={"count_per_seat": 1, "max_height": 3}, river={"enabled": True},
                                 minerals={"gold_per_seat": 1}, forests={"groves_per_seat": 1, "wood_per_tree": 40})
        for terrain in ("open", "coast"):
            for seed in (11, 29):
                w, _ = setup(Match(teams=(1, 2), terrain=terrain, spacing=26, limit_s=6, hz=2), seed=seed, book=book)
                w.advance(until=2)
                _observe_all(w)
                masks = self._assert_masks(api, w.grid)
                for seat in w.players:
                    self._assert_masks(api, w.routes[seat])
                    self._assert_masks(api, w.travel_grid(seat))
                if terrain == "open":
                    fords = [_idx(w.grid, x, y) for y, r in enumerate(w.grid.rows) for x, c in enumerate(r) if c == "="]
                    self.assertTrue(fords and all(masks["land"][i] == 1 and masks["water"][i] == 1 for i in fords))


if __name__ == "__main__":
    unittest.main()
