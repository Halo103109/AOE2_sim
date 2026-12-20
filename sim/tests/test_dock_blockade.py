"""Dock blockade production, spawn exit, population, and ledger reconciliation tests."""
from __future__ import annotations

import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.accounting import summarize
from sim.economy import audit
from sim.rules import Spec


def _audit_world(tc: unittest.TestCase, w: World) -> dict:
    """Verify double-entry engine audit and full event-level accounting."""
    audit(w)
    report = summarize(w)
    tc.assertTrue(report["reconciliation"]["ok"], report["reconciliation"])
    return report


def _pocket_grid(width: int, height: int, water_cells: set[tuple[int, int]],
                 shallows: set[tuple[int, int]] = frozenset()) -> Grid:
    rows = []
    for y in range(height):
        row = []
        for x in range(width):
            if (x, y) in shallows:
                row.append("=")
            elif (x, y) in water_cells:
                row.append("~")
            else:
                row.append(".")
        rows.append("".join(row))
    return Grid(rows)


def _rect(x0: int, x1: int, y0: int, y1: int) -> set[tuple[int, int]]:
    return {(x, y) for y in range(y0, y1 + 1) for x in range(x0, x1 + 1)}


class DockBlockadeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = Rules.load()

    def test_terrain_landlocked_dock_never_spawns_on_land_multi_queue_cancel_and_destroy(self):
        """A dock completely enclosed by land holds finished ships without spawning on land,
        freezes trailing jobs, refunds cleanly on cancel while stalled, and records all paid
        costs as interrupted (never refunded) if destroyed while waiting."""
        # 3x3 water pocket surrounded by >=3 tiles of open land on all sides.
        grid = _pocket_grid(11, 11, _rect(4, 6, 4, 6))
        slots = [
            Slot(1, stock=(500, 500, 500, 0), age=2),
            Slot(2, stock=(200, 200, 200, 0), age=2),
        ]
        w = World(grid, slots, rules=self.rules, hz=4, limit_s=240, trace=True)
        w.spawn(1, "house", (1.0, 1.0))  # housing limit=5
        dock = w.spawn(1, "dock", (5.5, 5.5), hp=25)
        raider = w.spawn(2, "knight", (8.5, 5.5))

        # Queue 3 ships: galley (90w, 30g, 45s), fishing_ship (75w, 40s), transport (125w, 46s).
        for ship in ("galley", "fishing_ship", "transport"):
            self.assertEqual(w.issue({1: [Order(dock, "train", item=ship)]}), ((1, dock, ""),))

        p1 = w.players[1]
        self.assertEqual(p1.stock, [500, 210, 470, 0])
        self.assertEqual((p1.pop, p1.reserved), (0, 3))
        self.assertEqual(w.counts["queued"], 3)
        self.assertEqual(w.produced, {})

        # Advance 50s (200 ticks > 45s galley duration): galley stalls at 0 ticks; trailing jobs do not tick.
        for _ in range(200):
            w.step()
        self.assertEqual(
            [(j.item, j.ticks) for j in w.units[dock].queue],
            [("galley", 0), ("fishing_ship", 160), ("transport", 184)],
        )
        self.assertEqual(w.produced, {})
        self.assertEqual(w.counts["trained"], 0)
        self.assertEqual((p1.pop, p1.reserved), (0, 3))
        self.assertFalse(any(u.owner == 1 and not w.spec(u).footprint for u in w.units.values()))
        rep_stalled = _audit_world(self, w)
        self.assertEqual(
            rep_stalled["players"]["1"]["economy"]["queued_active"],
            {"food": 0, "wood": 290, "gold": 30, "stone": 0, "total": 320},
        )

        # Branch A: cancel stalled head (galley), let fishing_ship tick, cancel it too.
        w_cancel = w.fork()
        self.assertEqual(w_cancel.issue({1: [Order(dock, "cancel")]}), ((1, dock, ""),))
        self.assertEqual(w_cancel.players[1].stock, [500, 300, 500, 0])
        self.assertEqual(w_cancel.players[1].reserved, 2)
        self.assertEqual([(j.item, j.ticks) for j in w_cancel.units[dock].queue],
                         [("fishing_ship", 160), ("transport", 184)])
        for _ in range(20):
            w_cancel.step()
        self.assertEqual([(j.item, j.ticks) for j in w_cancel.units[dock].queue],
                         [("fishing_ship", 140), ("transport", 184)])
        self.assertEqual(w_cancel.issue({1: [Order(dock, "cancel")]}), ((1, dock, ""),))
        self.assertEqual(w_cancel.players[1].stock, [500, 375, 500, 0])
        self.assertEqual(w_cancel.players[1].reserved, 1)
        self.assertEqual(w_cancel.produced, {})
        rep_cancel = _audit_world(self, w_cancel)
        p1_c = rep_cancel["players"]["1"]
        self.assertEqual(p1_c["economy"]["refund"], {"food": 0, "wood": 165, "gold": 30, "stone": 0, "total": 195})
        self.assertEqual(p1_c["economy"]["cancellations"]["count"], 2)
        self.assertEqual(p1_c["economy"]["queued_active"], {"food": 0, "wood": 125, "gold": 0, "stone": 0, "total": 125})

        # Branch B: destroy the dock while 1 ship is stalled at 0 ticks and 2 more wait behind it.
        w_dead = w.fork()
        dock_handle = w_dead.contact_id(2, dock)
        self.assertIsNotNone(dock_handle)
        self.assertEqual(w_dead.issue({2: [Order(raider, "attack", dock_handle)]}), ((2, raider, ""),))
        for _ in range(40):
            w_dead.step()
            if dock not in w_dead.units:
                break
        self.assertNotIn(dock, w_dead.units)
        for _ in range(10):
            w_dead.step()

        self.assertEqual(w_dead.players[1].stock, [500, 210, 470, 0])
        self.assertEqual((w_dead.players[1].pop, w_dead.players[1].reserved), (0, 0))
        self.assertEqual(w_dead.produced, {})
        self.assertEqual(dict(w_dead.losses), {(1, "dock"): 1})
        self.assertEqual(w_dead.counts["interrupted"], 3)
        rep_dead = _audit_world(self, w_dead)
        p1_d = rep_dead["players"]["1"]
        self.assertEqual(p1_d["economy"]["interrupted"], {"food": 0, "wood": 290, "gold": 30, "stone": 0, "total": 320})
        self.assertEqual(p1_d["economy"]["event_totals"]["interrupted"], p1_d["economy"]["interrupted"])
        self.assertEqual(p1_d["economy"]["refund"]["total"], 0)
        self.assertEqual(p1_d["economy"]["queued_active"]["total"], 0)

    def test_enemy_dock_and_own_foundation_blockade_vs_legal_unblock_control(self):
        """Both an enemy dock and an own unfinished dock foundation seal water exits;
        removing the blocking structure legally releases stalled ships with clean accounting."""
        # 6x3 water lagoon (x=3..8, y=4..6) surrounded by >=3 tiles of land on all sides.
        grid = _pocket_grid(12, 11, _rect(3, 8, 4, 6))
        slots = [
            Slot(1, stock=(500, 600, 500, 0), age=2),
            Slot(2, stock=(200, 200, 200, 0), age=2),
        ]

        # Open control: same lagoon without a blocking structure spawns on exact schedule.
        w_open = World(grid, slots, rules=self.rules, hz=4, limit_s=240, trace=True)
        w_open.spawn(1, "house", (1.0, 1.0))
        open_dock = w_open.spawn(1, "dock", (4.5, 5.5))
        w_open.issue({1: [Order(open_dock, "train", item="fishing_ship")]})
        w_open.issue({1: [Order(open_dock, "train", item="galley")]})
        for _ in range(160):
            w_open.step()
        self.assertEqual(w_open.produced[1, "fishing_ship"], 1)
        self.assertEqual(w_open.players[1].reserved, 1)
        _audit_world(self, w_open)

        # Subcase A: enemy dock fills the right 3x3 half; destroying it in combat frees water on that tick.
        w_enemy = World(grid, slots, rules=self.rules, hz=4, limit_s=240, trace=True)
        w_enemy.spawn(1, "house", (1.0, 1.0))
        my_dock = w_enemy.spawn(1, "dock", (4.5, 5.5))
        enemy_dock = w_enemy.spawn(2, "dock", (7.5, 5.5), hp=20)
        knight = w_enemy.spawn(1, "knight", (10.5, 5.5))

        w_enemy.issue({1: [Order(my_dock, "train", item="fishing_ship")]})
        w_enemy.issue({1: [Order(my_dock, "train", item="galley")]})
        for _ in range(170):
            w_enemy.step()
        self.assertEqual(w_enemy.produced, {})
        self.assertEqual([(j.item, j.ticks) for j in w_enemy.units[my_dock].queue],
                         [("fishing_ship", 0), ("galley", 180)])
        self.assertEqual((w_enemy.players[1].pop, w_enemy.players[1].reserved), (1, 2))

        handle = w_enemy.contact_id(1, enemy_dock)
        self.assertEqual(w_enemy.issue({1: [Order(knight, "attack", handle)]}), ((1, knight, ""),))
        death_tick = spawn_tick = None
        for _ in range(40):
            w_enemy.step()
            if death_tick is None and enemy_dock not in w_enemy.units:
                death_tick = w_enemy.tick
            if spawn_tick is None and w_enemy.produced[1, "fishing_ship"] == 1:
                spawn_tick = w_enemy.tick
                break
        self.assertIsNotNone(death_tick)
        self.assertEqual(spawn_tick, death_tick)
        fship = next(u for u in w_enemy.units.values() if u.owner == 1 and u.kind == "fishing_ship")
        self.assertEqual(fship.pos, (6.5, 5.5))
        self.assertTrue(w_enemy.grid.allows(fship.pos, "water"))
        self.assertEqual((w_enemy.players[1].pop, w_enemy.players[1].reserved), (2, 1))

        # Trailing galley completes exactly 45s (180 ticks) after fishing_ship spawned, on a distinct tile.
        for _ in range(180):
            w_enemy.step()
        self.assertEqual(w_enemy.produced[1, "galley"], 1)
        galley = next(u for u in w_enemy.units.values() if u.owner == 1 and u.kind == "galley")
        self.assertNotEqual(galley.pos, fship.pos)
        self.assertTrue(w_enemy.grid.allows(galley.pos, "water"))
        self.assertEqual((w_enemy.players[1].pop, w_enemy.players[1].reserved), (3, 0))
        _audit_world(self, w_enemy)

        # Subcase B: own unfinished dock foundation blocks exits; cancel_build legally unblocks.
        w_own = World(grid, slots, rules=self.rules, systems={"construction": {}}, hz=4, limit_s=240, trace=True)
        w_own.spawn(1, "house", (1.0, 1.0))
        dock_own = w_own.spawn(1, "dock", (4.5, 5.5))
        vil = w_own.spawn(1, "villager", (9.5, 5.5))
        self.assertEqual(
            w_own.issue({1: [Order(vil, "build", point=(7.5, 5.5), item="dock")]}),
            ((1, vil, ""),),
        )
        foundation = next(u.id for u in w_own.units.values() if u.kind == "dock" and u.id != dock_own)
        self.assertGreater(w_own.units[foundation].builders_needed, 0)
        self.assertEqual(
            w_own.issue({1: [Order(vil, "idle"), Order(dock_own, "train", item="fishing_ship")]}),
            ((1, vil, ""), (1, dock_own, "")),
        )
        for _ in range(170):
            w_own.step()
        self.assertEqual(w_own.produced, {})
        self.assertEqual([(j.item, j.ticks) for j in w_own.units[dock_own].queue], [("fishing_ship", 0)])

        self.assertEqual(w_own.issue({1: [Order(foundation, "cancel_build")]}), ((1, foundation, ""),))
        w_own.step()
        self.assertNotIn(foundation, w_own.units)
        self.assertEqual(w_own.produced[1, "fishing_ship"], 1)
        self.assertEqual(w_own.players[1].reserved, 0)
        ship_own = next(u for u in w_own.units.values() if u.kind == "fishing_ship")
        self.assertEqual(ship_own.pos, (6.5, 5.5))
        rep_own = _audit_world(self, w_own)
        self.assertEqual(rep_own["players"]["1"]["economy"]["refund"]["wood"], 150)

    def test_enemy_occupancy_shallows_and_no_same_tile_stacking(self):
        """Occupied exit tiles (enemy ship, enemy land unit on shallows, or another newly
        spawned ship) never stack two ships on one tile."""
        slots = [
            Slot(1, stock=(400, 600, 400, 0), age=2),
            Slot(2, stock=(200, 200, 200, 0), age=2),
        ]

        # Part A: enemy land unit standing on the sole shallow '=' exit blocks spawning;
        # walking off frees the tile, and a 2nd ship stalls rather than stacking onto ship #1.
        grid_a = _pocket_grid(10, 9, _rect(3, 5, 3, 5), shallows={(6, 4)})
        wa = World(grid_a, slots, rules=self.rules, hz=4, limit_s=240, trace=True)
        wa.spawn(1, "house", (1.0, 1.0))
        dock_a = wa.spawn(1, "dock", (4.5, 4.5))
        blocker_v = wa.spawn(2, "villager", (6.5, 4.5))
        wa.issue({1: [Order(dock_a, "train", item="fishing_ship")]})
        wa.issue({1: [Order(dock_a, "train", item="fishing_ship")]})
        for _ in range(165):
            wa.step()
        self.assertEqual(wa.produced, {})
        self.assertEqual(wa.units[dock_a].queue[0].ticks, 0)

        wa.issue({2: [Order(blocker_v, "move", point=(8.5, 4.5))]})
        for _ in range(15):
            wa.step()
            if wa.produced[1, "fishing_ship"] == 1:
                break
        self.assertEqual(wa.produced[1, "fishing_ship"], 1)
        ship1 = next(u for u in wa.units.values() if u.kind == "fishing_ship")
        self.assertEqual(ship1.pos, (6.5, 4.5))
        # Leave ship #1 idle on (6.5, 4.5) while ship #2 finishes training -> must stall, never stack.
        for _ in range(170):
            wa.step()
        self.assertEqual(wa.produced[1, "fishing_ship"], 1)
        self.assertEqual([(j.item, j.ticks) for j in wa.units[dock_a].queue], [("fishing_ship", 0)])
        self.assertEqual((wa.players[1].pop, wa.players[1].reserved), (1, 1))
        _audit_world(self, wa)

        # Part B: two docks sharing one water tile finishing on the exact same tick do not stack.
        grid_b = _pocket_grid(9, 9, _rect(1, 3, 3, 5) | _rect(5, 7, 3, 5) | {(4, 4)})
        wb = World(grid_b, slots, rules=self.rules, hz=4, limit_s=200, trace=True)
        wb.spawn(1, "house", (1.0, 1.0))
        d1 = wb.spawn(1, "dock", (2.5, 4.5))
        d2 = wb.spawn(1, "dock", (6.5, 4.5))
        wb.issue({1: [Order(d1, "train", item="fishing_ship"), Order(d2, "train", item="fishing_ship")]})
        for _ in range(165):
            wb.step()
        self.assertEqual(wb.produced[1, "fishing_ship"], 1)
        self.assertEqual(len(wb.units[d1].queue), 0)
        self.assertEqual([(j.item, j.ticks) for j in wb.units[d2].queue], [("fishing_ship", 0)])
        self.assertEqual((wb.players[1].pop, wb.players[1].reserved), (1, 1))
        _audit_world(self, wb)

        # Part C: enemy ship blocking the sole adjacent water tile; sinking it releases stalled galley.
        grid_c = _pocket_grid(10, 9, _rect(2, 4, 3, 5) | {(5, 4)})
        wc = World(grid_c, slots, rules=self.rules, hz=4, limit_s=240, trace=True)
        wc.spawn(1, "house", (1.0, 1.0))
        dock_c = wc.spawn(1, "dock", (3.5, 4.5))
        enemy_ship = wc.spawn(2, "fishing_ship", (5.5, 4.5), hp=10)
        archer = wc.spawn(1, "archer", (5.5, 2.5))
        wc.issue({1: [Order(dock_c, "train", item="galley")]})
        for _ in range(185):
            wc.step()
        self.assertEqual(wc.produced, {})
        self.assertEqual(wc.units[dock_c].queue[0].ticks, 0)

        enemy_handle = wc.contact_id(1, enemy_ship)
        self.assertEqual(wc.issue({1: [Order(archer, "attack", enemy_handle)]}), ((1, archer, ""),))
        sink_tick = launch_tick = None
        for _ in range(40):
            wc.step()
            if sink_tick is None and enemy_ship not in wc.units:
                sink_tick = wc.tick
            if launch_tick is None and wc.produced[1, "galley"] == 1:
                launch_tick = wc.tick
                break
        self.assertIsNotNone(sink_tick)
        self.assertEqual(launch_tick, sink_tick)
        galley_c = next(u for u in wc.units.values() if u.owner == 1 and u.kind == "galley")
        self.assertEqual(galley_c.pos, (5.5, 4.5))
        _audit_world(self, wc)

    def test_enemy_weapon_range_alone_does_not_block_spawning(self):
        """An enemy warship covering the dock's only spawn tile in weapon range does not block
        production; the ship spawns on time and then takes real combat fire."""
        grid = _pocket_grid(13, 9, _rect(2, 4, 3, 5) | {(x, 4) for x in range(5, 12)})
        slots = [
            Slot(1, stock=(400, 400, 400, 0), age=2),
            Slot(2, stock=(200, 200, 200, 0), age=2),
        ]
        w = World(grid, slots, rules=self.rules, hz=4, limit_s=200, trace=True)
        w.spawn(1, "house", (1.0, 1.0))
        dock = w.spawn(1, "dock", (3.5, 4.5))
        # Outside dock reach (sep=5.05 > 5.0) and spawn radius (d=7.0 > 4.0), inside galley reach of (5.5, 4.5) (sep=4.15 <= 5.0).
        guard_ship = w.spawn(2, "galley", (10.5, 4.5))
        self.assertEqual(
            w.issue({1: [Order(dock, "train", item="fishing_ship")], 2: [Order(guard_ship, "guard")]}),
            ((1, dock, ""), (2, guard_ship, "")),
        )
        for _ in range(180):
            w.step()
        trained = [e for e in w.events if e["event"] == "trained"]
        self.assertEqual(len(trained), 1)
        self.assertEqual(trained[0]["tick"], 160)
        self.assertEqual(w.produced[1, "fishing_ship"], 1)
        self.assertEqual(w.players[1].reserved, 0)
        ship = next(u for u in w.units.values() if u.owner == 1 and u.kind == "fishing_ship")
        self.assertEqual(ship.pos, (5.5, 4.5))
        self.assertGreaterEqual(w.counts["fire"], 1)
        self.assertGreaterEqual(w.counts["damage"], 1)
        self.assertLess(ship.hp, w.spec(ship).hp)
        _audit_world(self, w)

    def test_construction_cancel_job_by_index_while_head_stalled_and_destroy_remainder(self):
        """Under the construction subsystem, cancelling a trailing queued ship by index leaves
        the stalled head intact and reconciles refund vs interrupted losses when destroyed."""
        grid = _pocket_grid(11, 11, _rect(4, 6, 4, 6))
        slots = [
            Slot(1, stock=(500, 500, 500, 0), age=2),
            Slot(2, stock=(200, 200, 200, 0), age=2),
        ]
        w = World(grid, slots, rules=self.rules, systems={"construction": {}}, hz=4, limit_s=240, trace=True)
        w.spawn(1, "house", (1.0, 1.0))
        dock = w.spawn(1, "dock", (5.5, 5.5), hp=25)
        raider = w.spawn(2, "knight", (8.5, 5.5))
        for ship in ("galley", "fishing_ship", "transport"):
            self.assertEqual(w.issue({1: [Order(dock, "train", item=ship)]}), ((1, dock, ""),))
        for _ in range(190):
            w.step()

        # Cancel index 1 (fishing_ship, 75w) while index 0 (galley) stays stalled at 0 ticks.
        self.assertEqual(w.issue({1: [Order(dock, "cancel_job", target=1)]}), ((1, dock, ""),))
        self.assertEqual([(j.item, j.ticks) for j in w.units[dock].queue],
                         [("galley", 0), ("transport", 184)])
        self.assertEqual(w.players[1].stock, [500, 285, 470, 0])
        self.assertEqual(w.players[1].reserved, 2)

        # Destroy the dock: remaining galley (90w, 30g) + transport (125w) become interrupted loss.
        handle = w.contact_id(2, dock)
        self.assertEqual(w.issue({2: [Order(raider, "attack", handle)]}), ((2, raider, ""),))
        for _ in range(40):
            w.step()
            if dock not in w.units:
                break
        self.assertNotIn(dock, w.units)
        self.assertEqual(w.players[1].reserved, 0)
        self.assertEqual(w.produced, {})
        rep = _audit_world(self, w)
        p1 = rep["players"]["1"]["economy"]
        self.assertEqual(p1["refund"], {"food": 0, "wood": 75, "gold": 0, "stone": 0, "total": 75})
        self.assertEqual(p1["interrupted"], {"food": 0, "wood": 215, "gold": 30, "stone": 0, "total": 245})
        self.assertEqual(p1["queued_active"]["total"], 0)

    def test_defect1_no_cross_barrier_or_diagonal_spawn_vs_legal_and_reopen_controls(self):
        """Defect 1 regression: water production never jumps 1-2 tile land/rock barriers or
        spawns on diagonal-only corners; opening a cardinal water/shallow berth launches cleanly."""
        # 1-tile and 2-tile land ('.') and rock ('#') barriers separating dock from isolated east sea.
        for barrier in (".", "#"):
            for wall_w in (1, 2):
                with self.subTest(barrier=barrier, wall_w=wall_w):
                    rows = [
                        "".join(
                            "~" if (1 <= x <= 3 and 3 <= y <= 5) or x >= 4 + wall_w
                            else (barrier if 4 <= x < 4 + wall_w else ".")
                            for x in range(12)
                        )
                        for y in range(9)
                    ]
                    w = World(Grid(rows), [Slot(1, stock=(0, 500, 500, 0), age=2)],
                              rules=self.rules, hz=4, limit_s=100, trace=True)
                    w.spawn(1, "house", (1.0, 1.0))
                    dock = w.spawn(1, "dock", (2.5, 4.5))
                    self.assertEqual(w.issue({1: [Order(dock, "train", item="fishing_ship")]}), ((1, dock, ""),))
                    for _ in range(165):
                        w.step()
                    self.assertEqual(w.produced, {})
                    self.assertEqual([(j.item, j.ticks) for j in w.units[dock].queue], [("fishing_ship", 0)])
                    self.assertEqual((w.players[1].pop, w.players[1].reserved), (0, 1))
                    _audit_world(self, w)

        # Diagonal-corner-only open water around a 3x3 dock must NOT accept spawns.
        diag_grid = _pocket_grid(11, 11, _rect(4, 6, 4, 6) | {(3, 3), (7, 3), (3, 7), (7, 7)})
        w_diag = World(diag_grid, [Slot(1, stock=(0, 500, 500, 0), age=2)],
                       rules=self.rules, hz=4, limit_s=100, trace=True)
        w_diag.spawn(1, "house", (1.0, 1.0))
        dock_d = w_diag.spawn(1, "dock", (5.5, 5.5))
        w_diag.issue({1: [Order(dock_d, "train", item="fishing_ship")]})
        for _ in range(165):
            w_diag.step()
        self.assertEqual(w_diag.produced, {})
        self.assertEqual(w_diag.units[dock_d].queue[0].ticks, 0)
        _audit_world(self, w_diag)

        # Legal controls: a single cardinal water '~' or shallow '=' berth launches at tick 160.
        for label, extra_w, extra_s in (
            ("cardinal_water", {(4, 4)}, frozenset()),
            ("cardinal_shallow", frozenset(), {(4, 4)}),
        ):
            with self.subTest(control=label):
                grid = _pocket_grid(10, 9, _rect(1, 3, 3, 5) | _rect(5, 9, 0, 8) | extra_w,
                                    shallows=extra_s)
                w_ok = World(grid, [Slot(1, stock=(0, 500, 500, 0), age=2)],
                             rules=self.rules, hz=4, limit_s=100, trace=True)
                w_ok.spawn(1, "house", (1.0, 1.0))
                dock_ok = w_ok.spawn(1, "dock", (2.5, 4.5))
                w_ok.issue({1: [Order(dock_ok, "train", item="fishing_ship")]})
                for _ in range(160):
                    w_ok.step()
                self.assertEqual(w_ok.produced[1, "fishing_ship"], 1)
                ship = next(u for u in w_ok.units.values() if u.kind == "fishing_ship")
                self.assertEqual(ship.pos, (4.5, 4.5))
                _audit_world(self, w_ok)

    def test_defect2_enemy_ship_ring_blockade_reopen_facing_order_and_2x2_dock(self):
        """Defect 2 regression: 1-ring and 2-ring enemy ship blockades stall spawning (moving a
        diagonal corner blocker does not unblock, moving a cardinal blocker does); unobstructed
        order matches Grid.around for facing=1/-1 and supports both 2x2 and 3x3 water buildings."""
        # Part A: 1-ring and 2-ring enemy ship blockades around 3x3 dock.
        rows = ["." * 13] * 2 + ["~" * 13] * 11
        for ring in (1, 2):
            with self.subTest(ring=ring):
                w = World(Grid(rows), [Slot(1, stock=(0, 500, 500, 0), age=2), Slot(2)],
                          rules=self.rules, hz=4, limit_s=120, trace=True)
                w.spawn(1, "house", (2.0, 1.0))
                dock = w.spawn(1, "dock", (6.5, 7.5))  # footprint x=5..7, y=6..8
                blockers = {}
                for y in range(6 - ring, 9 + ring):
                    for x in range(5 - ring, 8 + ring):
                        if not (5 <= x <= 7 and 6 <= y <= 8):
                            blockers[(x, y)] = w.spawn(2, "fishing_ship", (x + 0.5, y + 0.5))
                w.issue({1: [Order(dock, "train", item="fishing_ship")]})
                for _ in range(165):
                    w.step()
                self.assertEqual(w.produced, {})
                self.assertEqual([(j.item, j.ticks) for j in w.units[dock].queue], [("fishing_ship", 0)])
                self.assertEqual((w.players[1].pop, w.players[1].reserved), (0, 1))
                _audit_world(self, w)

                if ring == 1:
                    # Freeing a diagonal corner (4, 5) must NOT release the stalled ship.
                    w.issue({2: [Order(blockers[(4, 5)], "move", point=(2.5, 3.5))]})
                    for _ in range(12):
                        w.step()
                    self.assertEqual(w.produced, {})
                    self.assertEqual(w.units[dock].queue[0].ticks, 0)

                    # Freeing a cardinal berth (8, 7) releases the stalled ship onto (8.5, 7.5).
                    w.issue({2: [Order(blockers[(8, 7)], "move", point=(11.5, 7.5))]})
                    for _ in range(12):
                        w.step()
                        if w.produced[1, "fishing_ship"] == 1:
                            break
                    self.assertEqual(w.produced[1, "fishing_ship"], 1)
                    ship = next(u for u in w.units.values() if u.owner == 1 and u.kind == "fishing_ship")
                    self.assertEqual(ship.pos, (8.5, 7.5))
                    _audit_world(self, w)

        # Part B: Unobstructed 3x3 open-water spawn order preserves Grid.around for facing=1 and -1.
        for facing, expected_first4 in (
            (1, [(3.5, 5.5), (5.5, 3.5), (5.5, 7.5), (7.5, 5.5)]),
            (-1, [(7.5, 5.5), (5.5, 3.5), (5.5, 7.5), (3.5, 5.5)]),
        ):
            with self.subTest(footprint=3, facing=facing):
                w = World(Grid.plain(11, 11, water_y=2),
                          [Slot(1, stock=(0, 1000, 0, 0), age=2, facing=facing)],
                          rules=self.rules, hz=4, limit_s=240, trace=True)
                w.spawn(1, "house", (1.0, 1.0))
                dock = w.spawn(1, "dock", (5.5, 5.5))
                for _ in range(4):
                    w.issue({1: [Order(dock, "train", item="fishing_ship")]})
                for _ in range(640):
                    w.step()
                trained_pos = [w.units[e["target"]].pos for e in w.events if e["event"] == "trained"]
                self.assertEqual(trained_pos, expected_first4)
                _audit_world(self, w)

        # Part C: 2x2 water dock compatibility (8 cardinal berths filled in facing order, 9th stalls).
        mini_rules = Rules(
            "synthetic-2x2-dock",
            specs=[
                Spec("dock2", hp=400, sight=8, medium="water", footprint=2, pop=0,
                     housing=15, garrison=5, cost=(0, 50, 0, 0), seconds=1.0),
                Spec("boat", hp=40, speed=1.2, sight=6, medium="water", radius=0.35,
                     pop=1, group="ship", producer="dock2", cost=(0, 10, 0, 0), seconds=0.5),
            ],
        )
        for facing in (1, -1):
            with self.subTest(footprint=2, facing=facing):
                w2 = World(Grid.plain(10, 10, water_y=0),
                           [Slot(1, stock=(0, 500, 0, 0), facing=facing)],
                           rules=mini_rules, hz=4, limit_s=60, trace=True)
                dock2 = w2.spawn(1, "dock2", (5.0, 5.0))  # footprint x=4..5, y=4..5
                expected_8 = w2.grid.around((5.0, 5.0), 3.5, "water", facing=facing)[:8]
                # Train 5 + 4 ships: first 8 occupy the 8 cardinal berths, 9th must stall.
                for batch in (5, 4):
                    for _ in range(batch):
                        self.assertEqual(w2.issue({1: [Order(dock2, "train", item="boat")]}), ((1, dock2, ""),))
                    for _ in range(15):
                        w2.step()
                trained_pos = [w2.units[e["target"]].pos for e in w2.events if e["event"] == "trained"]
                self.assertEqual(trained_pos, expected_8)
                self.assertEqual(len(w2.units[dock2].queue), 1)
                self.assertEqual(w2.units[dock2].queue[0].ticks, 0)
                self.assertEqual((w2.players[1].pop, w2.players[1].reserved), (8, 1))
                _audit_world(self, w2)

        # 2x2 dock also refuses to spawn, unload, or board across a 1-tile land barrier.
        rows_2x2 = [
            "".join("~" if (2 <= x <= 3 and 3 <= y <= 4) or (x == 1 and y == 3) or x >= 5 else "."
                    for x in range(8))
            for y in range(8)
        ]
        w2b = World(Grid(rows_2x2), [Slot(1, stock=(0, 200, 0, 0)), Slot(2)],
                    rules=mini_rules, hz=4, limit_s=60, trace=True)
        dock2b = w2b.spawn(1, "dock2", (3.0, 4.0))  # footprint x=2..3, y=3..4; land wall at x=4
        far_boat = w2b.spawn(1, "boat", (5.5, 3.5))
        near_boat = w2b.spawn(1, "boat", (1.5, 3.5))
        w2b.issue({1: [Order(far_boat, "board", dock2b), Order(near_boat, "board", dock2b)]})
        for _ in range(6):
            w2b.step()
        self.assertEqual(w2b.units[far_boat].inside, 0)
        self.assertEqual(w2b.units[near_boat].inside, dock2b)
        self.assertEqual(w2b.counts["blocked"], 1)
        w2b.spawn(2, "boat", (1.5, 3.5))  # seal sole west berth
        self.assertEqual(w2b.issue({1: [Order(dock2b, "unload")]}), ((1, dock2b, "no_landing"),))
        self.assertEqual(w2b.units[near_boat].inside, dock2b)
        w2b.issue({1: [Order(dock2b, "train", item="boat")]})
        for _ in range(6):
            w2b.step()
        self.assertEqual(w2b.produced, {})
        self.assertEqual(w2b.units[dock2b].queue[0].ticks, 0)
        _audit_world(self, w2b)

    def test_defect3_dock_board_and_unload_barriers_reopen_detour_and_offset(self):
        """Defect 3 regression: ships cannot board or unload across 1-tile land/rock barriers or
        diagonal pinches, detour around peninsulas, wake up when a channel reopens, honor unload
        point offsets within adjacent berths, and eject onto freed dock tiles if destroyed."""
        # Part A: Exact Defect 3 repro — cross-land unload and cross-land board both refused.
        rows = [
            "".join("~" if (1 <= x <= 3 and 3 <= y <= 5) or (x == 0 and y == 4) or x >= 5 else "."
                    for x in range(10))
            for y in range(9)
        ]
        w = World(Grid(rows), [Slot(1, age=2), Slot(2, age=2)], rules=self.rules, hz=4, limit_s=100, trace=True)
        dock = w.spawn(1, "dock", (2.5, 4.5))
        west_ship = w.spawn(1, "fishing_ship", (0.5, 4.5))
        east_ship_far = w.spawn(1, "fishing_ship", (5.5, 4.5))
        east_ship_close = w.spawn(1, "fishing_ship", (5.05, 4.5))  # separation=0.65 <= 0.9 across x=4 land
        self.assertEqual(
            w.issue({1: [
                Order(west_ship, "board", dock),
                Order(east_ship_far, "board", dock),
                Order(east_ship_close, "board", dock),
            ]}),
            ((1, west_ship, ""), (1, east_ship_far, ""), (1, east_ship_close, "")),
        )
        for _ in range(8):
            w.step()
        self.assertEqual(w.units[west_ship].inside, dock)
        self.assertEqual(w.units[east_ship_far].inside, 0)
        self.assertEqual(w.units[east_ship_close].inside, 0)
        self.assertEqual(w.units[dock].capacity_used, 1)
        self.assertEqual(w.counts["blocked"], 2)

        # Seal west berth (0, 4) with enemy ship -> unload (default or offset east) must refuse.
        blocker = w.spawn(2, "fishing_ship", (0.5, 4.5))
        self.assertEqual(w.issue({1: [Order(dock, "unload")]}), ((1, dock, "no_landing"),))
        self.assertEqual(w.issue({1: [Order(dock, "unload", point=(4.5, 4.5))]}), ((1, dock, "no_landing"),))
        self.assertEqual(w.units[west_ship].inside, dock)

        # Fork A1: destroying the sealed dock ejects garrisoned ship onto freed dock water, never across x=4.
        w_sink = w.fork()
        w_sink.kill(w_sink.units[dock], 0)
        self.assertEqual(w_sink.units[west_ship].inside, 0)
        self.assertEqual(w_sink.units[west_ship].pos, (2.5, 4.5))
        _audit_world(self, w_sink)

        # Reopen west berth (enemy leaves) -> unload succeeds onto (0.5, 4.5).
        w.kill(w.units[blocker], 0)
        self.assertEqual(w.issue({1: [Order(dock, "unload")]}), ((1, dock, ""),))
        self.assertEqual(w.units[west_ship].inside, 0)
        self.assertEqual(w.units[west_ship].pos, (0.5, 4.5))
        _audit_world(self, w)

        # Part B: 1-tile rock barrier and diagonal corner pinch both refuse boarding.
        pinch_rows = [
            "~~~~~~~~~",
            "~~~~~~~~~",
            "~~~###~~~",  # y=2: rock north of dock
            "~~#~~~#~~",  # y=3..5: dock x=3..5, y=3..5; rock at x=2 and x=6
            "~~#~~~#~~",
            "~~#~~~#~~",
            "~~~###~~~",  # y=6: rock south of dock; (2,2) is open water diagonally pinched
            "~~~~~~~~~",
        ]
        w_p = World(Grid(pinch_rows), [Slot(1, age=2)], rules=self.rules, hz=4, limit_s=60, trace=True)
        dock_p = w_p.spawn(1, "dock", (4.5, 4.5))
        diag_ship = w_p.spawn(1, "fishing_ship", (2.5, 2.5))
        rock_ship = w_p.spawn(1, "fishing_ship", (7.5, 4.5))
        w_p.issue({1: [Order(diag_ship, "board", dock_p), Order(rock_ship, "board", dock_p)]})
        for _ in range(10):
            w_p.step()
        self.assertEqual(w_p.units[diag_ship].inside, 0)
        self.assertEqual(w_p.units[rock_ship].inside, 0)
        self.assertEqual(w_p.units[dock_p].capacity_used, 0)
        _audit_world(self, w_p)

        # Part C: Peninsula detour boarding & channel reopen after destroying blocking enemy dock.
        pen_rows = [
            "~~~~.~~~~~",
            "~~~~.~~~~~",
            "~~~~.~~~~~",
            "~~~~.~~~~~",
            "~~~~.~~~~~",
            "~~~~.~~~~~",
            "~~~~~~~~~~",  # open channel at y=6..7 around x=4 peninsula
            "~~~~~~~~~~",
        ]
        w_pen = World(Grid(pen_rows), [Slot(1, age=2)], rules=self.rules, hz=4, limit_s=100, trace=True)
        dock_pen = w_pen.spawn(1, "dock", (2.5, 3.5))  # x=1..3, y=2..4
        detour_ship = w_pen.spawn(1, "fishing_ship", (5.5, 3.5))
        w_pen.issue({1: [Order(detour_ship, "board", dock_pen)]})
        max_y = 0.0
        for _ in range(80):
            w_pen.step()
            if detour_ship in w_pen.units and not w_pen.units[detour_ship].inside:
                max_y = max(max_y, w_pen.units[detour_ship].y)
            if w_pen.units[detour_ship].inside == dock_pen:
                break
        self.assertEqual(w_pen.units[detour_ship].inside, dock_pen)
        self.assertGreater(max_y, 6.0)
        _audit_world(self, w_pen)

        # Channel sealed by an enemy dock blocks boarding; killing the enemy dock reopens it.
        chan_rows = ["." * 12] * 3 + ["." + "~" * 10 + "."] * 3 + ["." * 12] * 3
        w_ch = World(Grid(chan_rows), [Slot(1, age=2), Slot(2, age=2)], rules=self.rules, hz=4, limit_s=100, trace=True)
        dock_ch = w_ch.spawn(1, "dock", (2.5, 4.5))
        plug_dock = w_ch.spawn(2, "dock", (5.5, 4.5))  # plugs x=4..6, y=3..5
        wait_ship = w_ch.spawn(1, "fishing_ship", (8.5, 4.5))
        w_ch.issue({1: [Order(wait_ship, "board", dock_ch)]})
        for _ in range(10):
            w_ch.step()
        self.assertEqual(w_ch.units[wait_ship].inside, 0)
        self.assertEqual(w_ch.counts["blocked"], 1)
        w_ch.kill(w_ch.units[plug_dock], 0)
        for _ in range(40):
            w_ch.step()
            if w_ch.units[wait_ship].inside == dock_ch:
                break
        self.assertEqual(w_ch.units[wait_ship].inside, dock_ch)
        _audit_world(self, w_ch)

        # Part D: Unload target offset and facing orientation with sequential multi-ship berths.
        for facing, default_pos, offset_pt, expected_offset in (
            (1, (3.5, 5.5), (7.5, 5.5), [(7.5, 5.5), (7.5, 4.5)]),
            (-1, (7.5, 5.5), (3.5, 5.5), [(3.5, 5.5), (3.5, 4.5)]),
        ):
            with self.subTest(unload_facing=facing):
                w_off = World(Grid.plain(11, 11, water_y=0), [Slot(1, age=2, facing=facing)],
                              rules=self.rules, hz=4, limit_s=60, trace=True)
                dk = w_off.spawn(1, "dock", (5.5, 5.5))
                s1 = w_off.spawn(1, "fishing_ship", (3.5, 5.5))
                s2 = w_off.spawn(1, "fishing_ship", (7.5, 5.5))
                w_off.issue({1: [Order(s1, "board", dk), Order(s2, "board", dk)]})
                w_off.step()
                self.assertEqual(w_off.units[dk].capacity_used, 2)

                # Default unload (no point) respects facing on the closest cardinal berth.
                w_def = w_off.fork()
                self.assertEqual(w_def.issue({1: [Order(dk, "unload")]}), ((1, dk, ""),))
                self.assertEqual(w_def.units[s1].pos, default_pos)
                self.assertNotEqual(w_def.units[s2].pos, default_pos)
                _audit_world(self, w_def)

                # Offset unload places both ships sequentially on the requested side's cardinal berths.
                self.assertEqual(w_off.issue({1: [Order(dk, "unload", point=offset_pt)]}), ((1, dk, ""),))
                self.assertEqual([w_off.units[s1].pos, w_off.units[s2].pos], expected_offset)
                _audit_world(self, w_off)

        # Offset unload aimed toward a 1-tile land wall still filters out isolated ocean cells
        # and uses only legal cardinal berths within the offset search radius.
        rows_off_wall = [
            "".join("~" if (1 <= x <= 3 and 3 <= y <= 5) or (x == 3 and y == 2) or x >= 5 else "."
                    for x in range(9))
            for y in range(8)
        ]
        w_ow = World(Grid(rows_off_wall), [Slot(1, age=2)], rules=self.rules, hz=4, limit_s=60, trace=True)
        dk_ow = w_ow.spawn(1, "dock", (2.5, 4.5))  # only legal berth is north-east (3, 2)
        sh_ow = w_ow.spawn(1, "fishing_ship", (3.5, 2.5))
        w_ow.issue({1: [Order(sh_ow, "board", dk_ow)]})
        w_ow.step()
        self.assertEqual(w_ow.units[sh_ow].inside, dk_ow)
        # Offset east to (4.5, 4.5): isolated ocean (5.5, 4.5) is closer (d=1.0) than (3.5, 2.5) (d=2.236),
        # but must be rejected so the ship unloads onto legal berth (3.5, 2.5).
        self.assertEqual(w_ow.issue({1: [Order(dk_ow, "unload", point=(4.5, 4.5))]}), ((1, dk_ow, ""),))
        self.assertEqual(w_ow.units[sh_ow].pos, (3.5, 2.5))
        _audit_world(self, w_ow)


if __name__ == "__main__":
    unittest.main()
