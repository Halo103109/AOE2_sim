"""Regression tests for navigable water dropoff routing and local barrier checks.

Covers cross-land delivery prevention (isthmus & 1-tile peninsula), unreachable
closer dock avoidance, multi-orientation & 2x2/3x3/shallows geometry, visibility
isolation vs physical local checks, path caching (no per-tick full-map scan),
mirror symmetry, and cargo preservation when no dock is reachable.
"""
from __future__ import annotations

from math import floor
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.economy import audit
from sim.rules import Spec


def _dock_rules(*, dock_footprint: int = 2, boat_radius: float = 0.25, sight: float = 10.0) -> Rules:
    return Rules(
        f"synthetic-dock-access-f{dock_footprint}",
        specs=[
            Spec(
                "dock",
                hp=200,
                sight=sight,
                medium="water",
                footprint=dock_footprint,
                pop=0,
                group="building",
                cost=(0, 20, 0, 0),
                seconds=1.0,
                accepts=("food",),
            ),
            Spec(
                "sea_wall",
                hp=150,
                sight=2.0,
                medium="water",
                footprint=1,
                pop=0,
                group="building",
                cost=(0, 5, 0, 0),
                seconds=0.5,
            ),
            Spec(
                "boat",
                hp=40,
                speed=2.0,
                sight=sight,
                medium="water",
                radius=boat_radius,
                group="ship",
                producer="dock",
                gathers=("food",),
                capacity=6,
            ),
            Spec(
                "builder",
                hp=32,
                speed=2.0,
                sight=sight,
                medium="land",
                radius=0.25,
                group="worker",
                gathers=("food",),
                capacity=5,
            ),
        ],
        rates={"food": 2.0, "wood": 1.0, "gold": 1.0, "stone": 1.0},
    )


def _deliveries(w: World, actor: int | None = None) -> list[dict]:
    return [
        ev
        for ev in w.events
        if ev["event"] == "delivery" and (actor is None or ev["actor"] == actor)
    ]


class DockAccessTests(unittest.TestCase):
    def _issue_ok(self, w: World, intents: dict) -> None:
        replies = w.issue(intents)
        self.assertFalse(any(reason for _, _, reason in replies), replies)

    def _step_checked(self, w: World, ticks: int, *, boat_ids: tuple[int, ...] = ()) -> None:
        for _ in range(ticks):
            w.step()
            audit(w)
            for bid in boat_ids:
                if bid in w.units:
                    self.assertTrue(w.grid.allows(w.units[bid].pos, "water"))

    def test_defect1_regression_isthmus_blocks_cross_land_delivery_and_preserves_cargo(self):
        rules = _dock_rules(dock_footprint=2, boat_radius=0.25, sight=8.0)
        w = World(Grid(["~~~~~.~~~~~~"] * 10), [Slot(1)], rules=rules, hz=4, limit_s=100)
        w.spawn(1, "dock", (7.0, 5.0))  # x=[6,8), y=[4,6), east of x=5 land isthmus
        boat = w.spawn(1, "boat", (3.5, 5.0))
        fish = w.resource("food", (2.5, 5.0), 6, medium="water")
        self._issue_ok(w, {1: [Order(boat, "gather", w.resource_handle(1, fish))]})

        self._step_checked(w, 30, boat_ids=(boat,))
        self.assertEqual(w.counts["delivery"], 0)
        self.assertEqual(w.players[1].stock[0], 0)
        self.assertEqual(w.units[boat].cargo, 6)
        self.assertTrue(w.units[boat].returning)
        self.assertLess(w.units[boat].x, 5.0)
        self.assertEqual(w.counts["blocked"], 1)

    def test_defect1_regression_single_tile_peninsula_forces_water_detour(self):
        rules = _dock_rules(dock_footprint=2, boat_radius=0.25, sight=8.0)
        rows = ["~~~~~.~~~~~~"] * 8 + ["~~~~~~~~~~~~"] * 2
        w = World(Grid(rows), [Slot(1)], rules=rules, hz=4, limit_s=100)
        dock = w.spawn(1, "dock", (7.0, 5.0))
        boat = w.spawn(1, "boat", (3.5, 5.0))
        fish = w.resource("food", (2.5, 5.0), 6, medium="water")
        self._issue_ok(w, {1: [Order(boat, "gather", w.resource_handle(1, fish))]})

        max_y = 0.0
        for _ in range(100):
            w.step()
            audit(w)
            self.assertTrue(w.grid.allows(w.units[boat].pos, "water"))
            max_y = max(max_y, w.units[boat].y)
            if w.units[boat].order.verb == "idle":
                break
        else:
            self.fail("boat did not finish detour delivery around 1-tile peninsula")

        self.assertGreater(max_y, 8.0)
        dels = _deliveries(w, boat)
        self.assertEqual(len(dels), 1)
        self.assertEqual(dels[0]["target"], dock)
        self.assertEqual(dels[0]["amount"], 6)
        self.assertEqual(w.players[1].stock[0], 6)
        self.assertEqual(w.units[boat].cargo, 0)
        detour_tick = dels[0]["tick"]

        # Same coordinates on open water must deliver strictly faster.
        w_open = World(Grid.plain(12, 10, water_y=0), [Slot(1)], rules=rules, hz=4, limit_s=100)
        w_open.spawn(1, "dock", (7.0, 5.0))
        boat_open = w_open.spawn(1, "boat", (3.5, 5.0))
        fish_open = w_open.resource("food", (2.5, 5.0), 6, medium="water")
        self._issue_ok(w_open, {1: [Order(boat_open, "gather", w_open.resource_handle(1, fish_open))]})
        for _ in range(100):
            w_open.step()
            audit(w_open)
            if w_open.units[boat_open].order.verb == "idle":
                break
        self.assertEqual(len(_deliveries(w_open, boat_open)), 1)
        self.assertGreater(detour_tick, _deliveries(w_open, boat_open)[0]["tick"])

    def test_defect2_regression_unreachable_closer_dock_does_not_lock_boat(self):
        rules = _dock_rules(dock_footprint=2, boat_radius=0.25, sight=10.0)
        w = World(Grid(["~~~~~~~~..~~~~~~"] * 12), [Slot(1)], rules=rules, hz=4, limit_s=100)
        w.spawn(1, "dock", (11.0, 5.0))  # closer in Euclidean distance, unreachable across x=8,9
        reachable = w.spawn(1, "dock", (1.0, 5.0))  # on left edge x=[0,2), reachable in same water
        boat = w.spawn(1, "boat", (6.5, 5.0))
        fish = w.resource("food", (7.5, 5.0), 6, medium="water")
        self._issue_ok(w, {1: [Order(boat, "gather", w.resource_handle(1, fish))]})

        self._step_checked(w, 80, boat_ids=(boat,))
        dels = _deliveries(w, boat)
        self.assertEqual(len(dels), 1)
        self.assertEqual(dels[0]["target"], reachable)
        self.assertEqual(w.players[1].stock[0], 6)
        self.assertEqual(w.units[boat].cargo, 0)
        self.assertEqual(w.counts["blocked"], 0)

    def test_all_cardinal_orientations_and_diagonal_corner_pinch(self):
        rules = _dock_rules(dock_footprint=2, boat_radius=0.25, sight=10.0)

        # 1-tile land barrier blocking delivery in all four cardinal dock orientations.
        cardinal_cases = [
            ("dock_east", ["~~~~~.~~~~~~"] * 10, (7.0, 5.0), (4.5, 5.0), (3.5, 5.0)),
            ("dock_west", ["~~~~~~.~~~~~"] * 10, (5.0, 5.0), (7.5, 5.0), (8.5, 5.0)),
            ("dock_south", ["~~~~~~~~~~"] * 5 + [".........."] + ["~~~~~~~~~~"] * 6, (5.0, 7.0), (5.0, 4.5), (5.0, 3.5)),
            ("dock_north", ["~~~~~~~~~~"] * 6 + [".........."] + ["~~~~~~~~~~"] * 5, (5.0, 5.0), (5.0, 7.5), (5.0, 8.5)),
        ]
        for label, rows, dock_pos, boat_pos, fish_pos in cardinal_cases:
            with self.subTest(case=label):
                w = World(Grid(rows), [Slot(1)], rules=rules, hz=4, limit_s=100)
                w.spawn(1, "dock", dock_pos)
                boat = w.spawn(1, "boat", boat_pos)
                fish = w.resource("food", fish_pos, 6, medium="water")
                self._issue_ok(w, {1: [Order(boat, "gather", w.resource_handle(1, fish))]})
                self._step_checked(w, 30, boat_ids=(boat,))
                self.assertEqual(w.counts["delivery"], 0, label)
                self.assertEqual(w.units[boat].cargo, 6, label)
                self.assertEqual(w.counts["blocked"], 1, label)

        # Diagonal land pinch enclosing a dock inside a corner must not allow corner-cut delivery.
        # Dock at (7, 5) -> x={6,7}, y={4,5}; enclosed by land on N, E, S, W except SW water (5,6)
        # pinched diagonally by (5,5)='.' and (6,6)='.'.
        pinch_rows = [
            "~~~~~~~~~~",
            "~~~~~~~~~~",
            "~~~~~~~~~~",
            "~~~~~~..~~",  # y=3: (6,3),(7,3) land
            "~~~~~.~~.~",  # y=4: (5,4),(8,4) land; (6,4),(7,4) dock
            "~~~~~.~~.~",  # y=5: (5,5),(8,5) land; (6,5),(7,5) dock
            "~~~~~~..~~",  # y=6: (6,6),(7,6) land; (5,6) is water diagonally touching (6,5)
            "~~~~~~~~~~",
        ]
        w_pinch = World(Grid(pinch_rows), [Slot(1)], rules=rules, hz=4, limit_s=100)
        w_pinch.spawn(1, "dock", (7.0, 5.0))
        boat_p = w_pinch.spawn(1, "boat", (5.5, 6.5))
        fish_p = w_pinch.resource("food", (5.2, 6.5), 6, medium="water")
        self._issue_ok(w_pinch, {1: [Order(boat_p, "gather", w_pinch.resource_handle(1, fish_p))]})
        self._step_checked(w_pinch, 30, boat_ids=(boat_p,))
        self.assertEqual(w_pinch.counts["delivery"], 0)
        self.assertEqual(w_pinch.units[boat_p].cargo, 6)
        self.assertEqual(w_pinch.counts["blocked"], 1)

    def test_three_by_three_dock_and_shallows_passage_and_delivery(self):
        # Standard 3x3 dock with fishing_ship (radius=0.4) across 1-tile land vs shallow water '='.
        std = Rules.load()
        rows_isthmus = ["~~~~~.~~~~~~~"] * 10
        w_block = World(Grid(rows_isthmus), [Slot(1)], rules=std, hz=4, limit_s=100)
        w_block.spawn(1, "dock", (7.5, 5.5))  # 3x3: x=[6,9), y=[4,7)
        ship_b = w_block.spawn(1, "fishing_ship", (3.5, 5.5))
        fish_b = w_block.resource("food", (3.5, 5.5), 5, medium="water")
        self._issue_ok(w_block, {1: [Order(ship_b, "gather", w_block.resource_handle(1, fish_b))]})
        self._step_checked(w_block, 80, boat_ids=(ship_b,))
        self.assertEqual(w_block.counts["delivery"], 0)
        self.assertEqual(w_block.units[ship_b].cargo, 5)
        self.assertEqual(w_block.counts["blocked"], 1)

        # Replacing x=5 with a 1-tile land peninsula except a shallow-water '=' channel at y=8
        # plus '=' berth tiles adjacent to the 3x3 dock must allow detour and delivery.
        rows_shallow = [
            "~~~~~.~~~~~~~",
            "~~~~~.~~~~~~~",
            "~~~~~.~~~~~~~",
            "~~~~~.~~~~~~~",
            "~~~~~.~~~=~~~",  # y=4
            "~~~~~.~~~=~~~",  # y=5
            "~~~~~.~~~=~~~",  # y=6
            "~~~~~.===~~~~",  # y=7: shallow water berths along south edge of dock (6..8, 7)
            "~~~~~====~~~~",  # y=8: shallow crossing past tip of peninsula
            "~~~~~~~~~~~~~",
        ]
        w_sh = World(Grid(rows_shallow), [Slot(1)], rules=std, hz=4, limit_s=200)
        dock_sh = w_sh.spawn(1, "dock", (7.5, 5.5))
        ship_sh = w_sh.spawn(1, "fishing_ship", (3.5, 5.5))
        fish_sh = w_sh.resource("food", (2.5, 5.5), 5, medium="water")
        self._issue_ok(w_sh, {1: [Order(ship_sh, "gather", w_sh.resource_handle(1, fish_sh))]})

        crossed_shallows = False
        for _ in range(180):
            w_sh.step()
            audit(w_sh)
            u = w_sh.units[ship_sh]
            if w_sh.grid.rows[floor(u.y)][floor(u.x)] == "=":
                crossed_shallows = True
            if u.order.verb == "idle":
                break
        else:
            self.fail("3x3 dock ship did not deliver via shallow water detour")
        self.assertTrue(crossed_shallows)
        dels = _deliveries(w_sh, ship_sh)
        self.assertEqual(len(dels), 1)
        self.assertEqual(dels[0]["target"], dock_sh)
        self.assertEqual(w_sh.players[1].stock[0], 5)

    def test_strait_dock_serves_each_water_side_without_cross_dock_lockout(self):
        # Dock sits in a 2-tile strait separating west water (x<=3) and east water (x>=6).
        rows = ["~~~~..~~~~"] * 4 + ["~~~~~~~~~~"] * 2 + ["~~~~..~~~~"] * 4
        rules = _dock_rules(dock_footprint=2, boat_radius=0.25, sight=10.0)
        w = World(Grid(rows), [Slot(1)], rules=rules, hz=4, limit_s=100)
        dock = w.spawn(1, "dock", (5.0, 5.0))  # x={4,5}, y={4,5}
        west_boat = w.spawn(1, "boat", (2.5, 5.0))
        east_boat = w.spawn(1, "boat", (7.5, 5.0))
        west_fish = w.resource("food", (1.5, 5.0), 6, medium="water")
        east_fish = w.resource("food", (8.5, 5.0), 6, medium="water")
        self._issue_ok(
            w,
            {
                1: [
                    Order(west_boat, "gather", w.resource_handle(1, west_fish)),
                    Order(east_boat, "gather", w.resource_handle(1, east_fish)),
                ]
            },
        )
        self._step_checked(w, 60, boat_ids=(west_boat, east_boat))
        self.assertEqual(w.players[1].stock[0], 12)
        self.assertEqual([e["target"] for e in _deliveries(w)], [dock, dock])

    def test_near_dock_destroyed_redirects_and_recovery_delivers_held_cargo(self):
        rules = _dock_rules(dock_footprint=2, boat_radius=0.25, sight=12.0)
        # Map: x=0..11 left sea, x=12..13 land isthmus, x=14..17 right isolated sea.
        rows = ["~~~~~~~~~~~~..~~~~"] * 12
        w = World(Grid(rows), [Slot(1, stock=(0, 100, 0, 0))], rules=rules, hz=4, limit_s=150)
        w.spawn(1, "dock", (16.0, 6.0))          # unreachable across isthmus
        near_dock = w.spawn(1, "dock", (10.0, 6.0))  # reachable near dock
        far_dock = w.spawn(1, "dock", (2.0, 6.0))    # reachable far dock
        boat = w.spawn(1, "boat", (9.5, 9.0))
        fish = w.resource("food", (9.5, 10.0), 6, medium="water")
        self._issue_ok(w, {1: [Order(boat, "gather", w.resource_handle(1, fish))]})

        # Wait until boat is full and returning toward near_dock, then destroy near_dock.
        for _ in range(40):
            w.step()
            audit(w)
            if w.units[boat].returning:
                break
        self.assertTrue(w.units[boat].returning)
        self.assertEqual(w.units[boat].cargo, 6)
        w.kill(w.units[near_dock], 0)

        # Boat must ignore the unreachable dock at x=16 and deliver to far_dock at x=2.
        self._step_checked(w, 80, boat_ids=(boat,))
        dels = _deliveries(w, boat)
        self.assertEqual(len(dels), 1)
        self.assertEqual(dels[0]["target"], far_dock)
        self.assertEqual(w.players[1].stock[0], 6)

        # Second check: only unreachable dock remains -> hold cargo, then build a reachable dock.
        rows2 = ["~~~~~.~~~~~~"] * 10
        w2 = World(Grid(rows2), [Slot(1, stock=(0, 100, 0, 0))], rules=rules, hz=4, limit_s=150)
        w2.spawn(1, "dock", (7.0, 5.0))  # unreachable
        builder = w2.spawn(1, "builder", (5.5, 2.5))
        boat2 = w2.spawn(1, "boat", (3.5, 5.0))
        fish2 = w2.resource("food", (2.5, 5.0), 6, medium="water")
        self._issue_ok(w2, {1: [Order(boat2, "gather", w2.resource_handle(1, fish2))]})
        self._step_checked(w2, 25, boat_ids=(boat2,))
        self.assertEqual(w2.counts["delivery"], 0)
        self.assertEqual(w2.units[boat2].cargo, 6)
        self.assertEqual(w2.counts["blocked"], 1)

        # Builder constructs a new reachable dock on the west shoreline (x=[3,5), y=[1,3)).
        self._issue_ok(w2, {1: [Order(builder, "build", point=(4.0, 2.0), item="dock")]})
        new_dock = max(w2.units)
        self._step_checked(w2, 50, boat_ids=(boat2,))
        dels2 = _deliveries(w2, boat2)
        self.assertEqual(len(dels2), 1)
        self.assertEqual(dels2[0]["target"], new_dock)
        self.assertEqual(w2.players[1].stock[0], 6)
        self.assertEqual(w2.units[boat2].cargo, 0)

    def test_visibility_isolation_and_real_local_barrier_check(self):
        # Part A: Planning must use only seat-known obstacles (no fog-of-war leak).
        # Narrow 1-tile strait at x=14, y=5 connects west water to east dock (18, 5);
        # west fallback dock is at (1, 5) (farther from boat at x=10.5 than east dock).
        # Seat 1 has sight=3 so (14.5, 5.5) starts in fog from boat and both docks.
        rules_fog = _dock_rules(dock_footprint=2, boat_radius=0.25, sight=3.0)
        rows = ["~~~~~~~~~~~~~~.~~~~~~~"] * 5 + ["~~~~~~~~~~~~~~~~~~~~~~"] + ["~~~~~~~~~~~~~~.~~~~~~~"] * 5
        w_clear = World(Grid(rows), [Slot(1), Slot(2)], rules=rules_fog, hz=4, limit_s=150)
        w_block = World(Grid(rows), [Slot(1), Slot(2)], rules=rules_fog, hz=4, limit_s=150)

        for world in (w_clear, w_block):
            world.spawn(1, "dock", (18.0, 5.0))  # closer east dock through strait (dist 7.5)
            world.spawn(1, "dock", (1.0, 5.0))   # farther west fallback dock (dist 9.5)
            b = world.spawn(1, "boat", (10.5, 5.0))
            f = world.resource("food", (10.5, 4.2), 6, medium="water")
            self._issue_ok(world, {1: [Order(b, "gather", world.resource_handle(1, f))]})

        # Place an unseen enemy water building plugging the strait at (14.5, 5.5) ONLY in w_block.
        w_block.spawn(2, "sea_wall", (14.5, 5.5))
        boat_c = next(u.id for u in w_clear.units.values() if u.kind == "boat")
        boat_b = next(u.id for u in w_block.units.values() if u.kind == "boat")
        west_dock_b = next(
            u.id for u in w_block.units.values() if u.kind == "dock" and u.x < 5.0
        )

        # Until the boat comes within sight of (14.5, 5.5), both worlds must be identical for seat 1.
        saw_wall = False
        for _ in range(60):
            if w_block.observe(1).visible:
                saw_wall = True
                break
            self.assertEqual(w_clear.observe(1), w_block.observe(1))
            self.assertEqual(w_clear.units[boat_c].pos, w_block.units[boat_b].pos)
            w_clear.step()
            w_block.step()
            audit(w_clear)
            audit(w_block)

        self.assertTrue(saw_wall, "boat should sail toward the strait before seeing the blockade")
        # Once the blockade is seen, w_block must divert and deliver to the west dock.
        self._step_checked(w_block, 100, boat_ids=(boat_b,))
        dels_b = _deliveries(w_block, boat_b)
        self.assertEqual(len(dels_b), 1)
        self.assertEqual(dels_b[0]["target"], west_dock_b)
        self.assertEqual(w_block.players[1].stock[0], 6)

        # Part B: Real physical local barrier prevents delivery even before routes refreshes.
        # Only (5, 5) is open water across the x=5 isthmus, and an unseen enemy sea_wall plugs it.
        rules_tiny = _dock_rules(dock_footprint=2, boat_radius=0.25, sight=0.5)
        rows_gap = ["~~~~~.~~~~"] * 5 + ["~~~~~~~~~~"] + ["~~~~~.~~~~"] * 4
        w_real = World(Grid(rows_gap), [Slot(1), Slot(2)], rules=rules_tiny, hz=4, limit_s=50)
        w_real.spawn(1, "dock", (7.0, 5.0))       # x=[6,8), y=[4,6)
        w_real.spawn(2, "sea_wall", (5.5, 5.5))   # physically blocks (5, 5), unseen by sight=0.5
        boat_r = w_real.spawn(1, "boat", (4.95, 5.0))  # separation=0.80 <= 0.85!
        fish_r = w_real.resource("food", (4.95, 5.0), 6, medium="water")
        self._issue_ok(w_real, {1: [Order(boat_r, "gather", w_real.resource_handle(1, fish_r))]})
        self.assertTrue(w_real.routes[1].open(5, 5, "water"))
        self.assertFalse(w_real.travel_grid(1).open(5, 5, "water"))

        self._step_checked(w_real, 20, boat_ids=(boat_r,))
        # Must NEVER deliver across the unseen physical obstacle at (5, 5).
        self.assertEqual(w_real.counts["delivery"], 0)
        self.assertEqual(w_real.units[boat_r].cargo, 6)

        # Part C: Same-tick foundation placed on the berth cell blocks delivery on that tick,
        # then routes refreshes and the boat detours around it to deliver.
        rules_st = _dock_rules(dock_footprint=2, boat_radius=0.25, sight=8.0)
        rows_st = ["~~~~~~~~~~"] * 4 + ["~~~~~.~~~~"] + ["~~~~~~~~~~"] * 5  # (5,4) land for shoreline
        w_st = World(Grid(rows_st), [Slot(1, stock=(0, 50, 0, 0))], rules=rules_st, hz=4, limit_s=80)
        dock_st = w_st.spawn(1, "dock", (7.0, 5.0))  # x=[6,8), y=[4,6)
        builder_st = w_st.spawn(1, "builder", (5.5, 4.5))
        boat_st = w_st.spawn(1, "boat", (4.95, 5.0))  # separation=0.80 <= 0.85, cell (4,5)
        fish_st = w_st.resource("food", (4.95, 5.0), 6, medium="water")
        self._issue_ok(w_st, {1: [Order(boat_st, "gather", w_st.resource_handle(1, fish_st))]})
        # Step until boat collects all 6 fish (returning becomes True on next tick).
        for _ in range(20):
            if w_st.units[boat_st].cargo == 6:
                break
            w_st.step()
            audit(w_st)
        self.assertEqual(w_st.units[boat_st].cargo, 6)
        self.assertEqual(w_st.counts["delivery"], 0)
        # On the exact tick boat would deliver across (5,5), place a sea_wall foundation at (5.5, 5.5).
        w_st.step({1: [Order(builder_st, "build", point=(5.5, 5.5), item="sea_wall")]})
        audit(w_st)
        self.assertEqual(w_st.counts["foundation"], 1)
        self.assertEqual(w_st.counts["delivery"], 0)
        self.assertEqual(w_st.units[boat_st].cargo, 6)
        # Subsequent ticks refresh routes and let the boat sail around (5,5) to south berth (6,6).
        self._step_checked(w_st, 40, boat_ids=(boat_st,))
        dels_st = _deliveries(w_st, boat_st)
        self.assertEqual(len(dels_st), 1)
        self.assertEqual(dels_st[0]["target"], dock_st)
        self.assertEqual(w_st.players[1].stock[0], 6)

    def test_no_per_tick_full_map_route_scanning(self):
        rules = _dock_rules(dock_footprint=2, boat_radius=0.25, sight=10.0)

        def count_routes(world: World) -> list[int]:
            calls = [0]
            grid = world.routes[1]
            orig = grid.route

            def wrapped(*args, **kwargs):
                calls[0] += 1
                return orig(*args, **kwargs)

            grid.route = wrapped
            return calls

        # Case 1: Open water delivery -> 0 A* route calls.
        w_open = World(Grid.plain(14, 10, water_y=0), [Slot(1)], rules=rules, hz=4, limit_s=100)
        w_open.spawn(1, "dock", (3.0, 5.0))
        b_open = w_open.spawn(1, "boat", (9.5, 5.0))
        f_open = w_open.resource("food", (10.5, 5.0), 6, medium="water")
        self._issue_ok(w_open, {1: [Order(b_open, "gather", w_open.resource_handle(1, f_open))]})
        calls_open = count_routes(w_open)
        self._step_checked(w_open, 50, boat_ids=(b_open,))
        self.assertEqual(w_open.players[1].stock[0], 6)
        self.assertEqual(calls_open[0], 0)

        # Case 2: Unreachable isthmus over 40 ticks -> exactly 1 A* route call total.
        w_iso = World(Grid(["~~~~~.~~~~~~"] * 10), [Slot(1)], rules=rules, hz=4, limit_s=100)
        w_iso.spawn(1, "dock", (7.0, 5.0))
        b_iso = w_iso.spawn(1, "boat", (3.5, 5.0))
        f_iso = w_iso.resource("food", (2.5, 5.0), 6, medium="water")
        self._issue_ok(w_iso, {1: [Order(b_iso, "gather", w_iso.resource_handle(1, f_iso))]})
        calls_iso = count_routes(w_iso)
        self._step_checked(w_iso, 40, boat_ids=(b_iso,))
        self.assertEqual(w_iso.counts["delivery"], 0)
        self.assertEqual(calls_iso[0], 1)

        # Case 3: 1-tile peninsula detour over 60 ticks -> cached path, <= 3 A* calls total.
        w_pen = World(Grid(["~~~~~.~~~~~~"] * 8 + ["~~~~~~~~~~~~"] * 2), [Slot(1)], rules=rules, hz=4, limit_s=100)
        w_pen.spawn(1, "dock", (7.0, 5.0))
        b_pen = w_pen.spawn(1, "boat", (3.5, 5.0))
        f_pen = w_pen.resource("food", (2.5, 5.0), 6, medium="water")
        self._issue_ok(w_pen, {1: [Order(b_pen, "gather", w_pen.resource_handle(1, f_pen))]})
        calls_pen = count_routes(w_pen)
        self._step_checked(w_pen, 60, boat_ids=(b_pen,))
        self.assertEqual(w_pen.players[1].stock[0], 6)
        self.assertLessEqual(calls_pen[0], 3)

    def test_horizontal_mirror_symmetry_for_peninsula_and_equidistant_docks(self):
        rules = _dock_rules(dock_footprint=2, boat_radius=0.25, sight=12.0)

        # Sub-case A: Mirrored 1-tile peninsula detour.
        base_rows = ["~~~~~.~~~~~~"] * 8 + ["~~~~~~~~~~~~"] * 2
        width = len(base_rows[0])
        traces = []
        for sign in (1, -1):
            rows = base_rows if sign == 1 else [r[::-1] for r in base_rows]
            mx = (lambda x: x) if sign == 1 else (lambda x: width - x)
            w = World(Grid(rows), [Slot(1, facing=sign)], rules=rules, hz=4, limit_s=100)
            w.spawn(1, "dock", (mx(7.0), 5.0))
            boat = w.spawn(1, "boat", (mx(3.5), 5.0))
            fish = w.resource("food", (mx(2.5), 5.0), 6, medium="water")
            self._issue_ok(w, {1: [Order(boat, "gather", w.resource_handle(1, fish))]})
            path = []
            for _ in range(90):
                w.step()
                audit(w)
                path.append((round(mx(w.units[boat].x), 6), round(w.units[boat].y, 6)))
            self.assertEqual(w.players[1].stock[0], 6)
            traces.append((path, _deliveries(w, boat)[0]["tick"]))
        self.assertEqual(traces[0], traces[1])

        # Sub-case B: Equidistant dual docks behind a symmetric central peninsula.
        # Boat starts at x=6.0 (shifted by facing into mirrored cell), two docks at x=2 and x=10.
        sym_rows = ["~~~~~~~~~~~~"] * 3 + ["~~~~....~~~~"] + ["~~~~~~~~~~~~"] * 6
        w_sym = len(sym_rows[0])
        dual_traces = []
        for sign in (1, -1):
            mx = (lambda x: x) if sign == 1 else (lambda x: w_sym - x)
            w = World(Grid(sym_rows), [Slot(1, facing=sign)], rules=rules, hz=4, limit_s=100)
            w.spawn(1, "dock", (mx(2.0), 2.0))
            w.spawn(1, "dock", (mx(10.0), 2.0))
            boat = w.spawn(1, "boat", (mx(5.5), 5.5))
            fish = w.resource("food", (mx(5.5), 6.5), 6, medium="water")
            self._issue_ok(w, {1: [Order(boat, "gather", w.resource_handle(1, fish))]})
            path = []
            for _ in range(80):
                w.step()
                audit(w)
                path.append((round(mx(w.units[boat].x), 6), round(w.units[boat].y, 6)))
            self.assertEqual(w.players[1].stock[0], 6)
            dels = _deliveries(w, boat)
            self.assertEqual(len(dels), 1)
            dual_traces.append((path, dels[0]["tick"], round(mx(w.units[dels[0]["target"]].x), 6)))
        self.assertEqual(dual_traces[0], dual_traces[1])

        # Sub-case C: Mirrored Bug 2 (unreachable closer dock vs reachable farther dock).
        bug2_rows = ["~~~~~~~~..~~~~~~"] * 12
        w2_len = len(bug2_rows[0])
        bug2_traces = []
        for sign in (1, -1):
            rows = bug2_rows if sign == 1 else [r[::-1] for r in bug2_rows]
            mx = (lambda x: x) if sign == 1 else (lambda x: w2_len - x)
            w = World(Grid(rows), [Slot(1, facing=sign)], rules=rules, hz=4, limit_s=100)
            w.spawn(1, "dock", (mx(11.0), 5.0))
            w.spawn(1, "dock", (mx(1.0), 5.0))
            boat = w.spawn(1, "boat", (mx(6.5), 5.0))
            fish = w.resource("food", (mx(7.5), 5.0), 6, medium="water")
            self._issue_ok(w, {1: [Order(boat, "gather", w.resource_handle(1, fish))]})
            path = []
            for _ in range(80):
                w.step()
                audit(w)
                path.append((round(mx(w.units[boat].x), 6), round(w.units[boat].y, 6)))
            self.assertEqual(w.players[1].stock[0], 6)
            bug2_traces.append((path, _deliveries(w, boat)[0]["tick"], w.counts["blocked"]))
        self.assertEqual(bug2_traces[0], bug2_traces[1])


if __name__ == "__main__":
    unittest.main()
