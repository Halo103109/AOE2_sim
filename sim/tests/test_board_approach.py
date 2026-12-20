"""Regression tests for coastal transport boarding approach.

Verifies inland approach to reachable legal shore cells without premature
cancellation, four shore orientations including exact stop-distance centers,
horizontal mirror symmetry, unreachable opposite banks, departing/full ships,
crowded/busy shores, path reuse without per-tick full-map A*, and fog isolation.
"""
from __future__ import annotations

from math import floor
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.combat import can_fire
from sim.economy import audit


RULES = Rules.load()


def _issue_ok(case: unittest.TestCase, w: World, intents: dict) -> None:
    replies = w.issue(intents)
    case.assertFalse(any(reason for _, _, reason in replies), replies)


def _step_until(w: World, pred, *, max_ticks: int = 80) -> None:
    for _ in range(max_ticks):
        w.step()
        audit(w)
        if pred():
            return


class BoardApproachTests(unittest.TestCase):
    def test_defect3_and_four_shore_orientations_including_exact_stop_distance(self):
        # Exact Defect 3 repro: ship hugged to east coast of west island.
        w = World(Grid(["." * 12 + "~" * 8 + "." * 12] * 12), [Slot(1, age=3)], rules=RULES, hz=4, trace=True)
        ship = w.spawn(1, "transport", (12.25, 5.5))
        vil = w.spawn(1, "villager", (8.5, 5.5))
        _issue_ok(self, w, {1: [Order(vil, "board", ship)]})
        crossed_inland = False
        for _ in range(25):
            w.step()
            audit(w)
            u = w.units[vil]
            if not u.inside and floor(u.x) == 10:
                crossed_inland = True
                # Never boards directly from inland cell (10, 5).
                self.assertEqual(u.inside, 0)
            if u.inside == ship:
                break
        self.assertTrue(crossed_inland)
        self.assertEqual(w.units[vil].inside, ship)
        self.assertEqual(floor(w.units[vil].x), 11)
        self.assertEqual(w.counts["blocked"], 0)
        self.assertEqual(w.counts["boarded"], 1)

        # Four shore orientations: coastal center (integer stop edge) and shore center
        # at distance == stop (1.50 for villager), plus edge-only shore and knight (stop=1.63).
        ew = ["." * 12 + "~" * 8] * 12
        we = ["~" * 8 + "." * 12] * 12
        ns = ["." * 12] * 12 + ["~" * 12] * 8
        sn = ["~" * 12] * 8 + ["." * 12] * 12
        cases = (
            ("ew_tight", ew, (12.25, 5.5), "villager", (8.5, 5.5), (11, 5)),
            ("ew_center", ew, (12.5, 5.5), "villager", (8.5, 5.5), (11, 5)),
            ("ew_exact_stop", ew, (13.0, 5.5), "villager", (8.5, 5.5), (11, 5)),
            ("ew_edge_only", ew, (13.4, 5.5), "villager", (8.5, 5.5), (11, 5)),
            ("ew_knight", ew, (12.5, 5.5), "knight", (8.5, 5.5), (11, 5)),
            ("we_center", we, (7.5, 5.5), "villager", (11.5, 5.5), (8, 5)),
            ("we_exact_stop", we, (7.0, 5.5), "villager", (11.5, 5.5), (8, 5)),
            ("ns_center", ns, (5.5, 12.5), "villager", (5.5, 8.5), (5, 11)),
            ("ns_exact_stop", ns, (5.5, 13.0), "villager", (5.5, 8.5), (5, 11)),
            ("sn_center_coastal_landing", sn, (5.5, 7.5), "villager", (5.5, 9.5), (5, 8)),
            ("sn_exact_stop", sn, (5.5, 7.0), "villager", (5.5, 11.5), (5, 8)),
        )
        for name, rows, ship_pos, kind, unit_pos, shore_cell in cases:
            with self.subTest(case=name):
                w2 = World(Grid(rows), [Slot(1, age=3)], rules=RULES, hz=4, trace=True)
                s = w2.spawn(1, "transport", ship_pos)
                u = w2.spawn(1, kind, unit_pos)
                _issue_ok(self, w2, {1: [Order(u, "board", s)]})
                _step_until(w2, lambda: w2.units[u].inside == s or w2.units[u].order.verb == "idle", max_ticks=40)
                self.assertEqual(w2.units[u].inside, s)
                self.assertEqual((floor(w2.units[u].x), floor(w2.units[u].y)), shore_cell)
                self.assertEqual(w2.counts["blocked"], 0)

    def test_horizontal_mirror_symmetry_direct_and_detour(self):
        width = 24
        for mode, ship_x, wall_cell in (
            ("direct_tight", 12.25, None),
            ("direct_center", 12.5, None),
            ("detour_wall", 12.25, (11, 5)),
        ):
            with self.subTest(mode=mode):
                traces = []
                for facing in (1, -1):
                    rows = ["." * 12 + "~" * 12] * 12 if facing == 1 else ["~" * 12 + "." * 12] * 12
                    fx = (lambda x, f=facing: x if f == 1 else width - x)
                    w = World(Grid(rows), [Slot(1, age=3, facing=facing)], rules=RULES, hz=4, trace=True)
                    if wall_cell is not None:
                        w.spawn(1, "wall", (fx(wall_cell[0] + 0.5), wall_cell[1] + 0.5))
                    ship = w.spawn(1, "transport", (fx(ship_x), 5.5))
                    vil = w.spawn(1, "villager", (fx(8.5), 5.5))
                    _issue_ok(self, w, {1: [Order(vil, "board", ship)]})
                    path = []
                    for _ in range(35):
                        w.step()
                        audit(w)
                        u = w.units[vil]
                        path.append((round(fx(u.x), 6), round(u.y, 6), u.inside == ship))
                        if u.inside == ship:
                            break
                    self.assertEqual(w.units[vil].inside, ship)
                    self.assertEqual(w.counts["blocked"], 0)
                    traces.append((w.tick, path))
                self.assertEqual(traces[0], traces[1])

    def test_opposite_bank_sealed_coast_departing_and_full_ship(self):
        # 1. Opposite riverbank unreachable: both a 3-tile river (east bank only in _beach)
        # and a 2-tile river with ship hugged to east bank (west bank out of reach, east unreachable).
        for name, rows, ship_pos in (
            ("three_tile_river", ["." * 6 + "~" * 3 + "." * 6] * 10, (8.5, 4.5)),
            ("two_tile_east_hugged", ["." * 6 + "~" * 2 + "." * 6] * 10, (7.7, 4.5)),
        ):
            with self.subTest(opposite_bank=name):
                w_opp = World(Grid(rows), [Slot(1, age=3)], rules=RULES, hz=4, trace=True)
                ship_opp = w_opp.spawn(1, "transport", ship_pos)
                vil_opp = w_opp.spawn(1, "villager", (5.5, 4.5))
                _issue_ok(self, w_opp, {1: [Order(vil_opp, "board", ship_opp)]})
                _step_until(w_opp, lambda: w_opp.units[vil_opp].order.verb == "idle", max_ticks=10)
                self.assertEqual(w_opp.units[vil_opp].inside, 0)
                self.assertEqual(w_opp.units[vil_opp].order.verb, "idle")
                self.assertEqual(w_opp.counts["blocked"], 1)

        # 2. 1-tile river with west bank sealed by rock: ship touches east bank only,
        # west unit cannot board across rock/water even within separation <= 0.9.
        rows_sealed = ["." * 5 + "#" + "~" + "." * 6] * 10
        w_seal = World(Grid(rows_sealed), [Slot(1, age=3)], rules=RULES, hz=4, trace=True)
        ship_seal = w_seal.spawn(1, "transport", (6.25, 4.5))
        vil_seal = w_seal.spawn(1, "villager", (4.9, 4.5))
        _issue_ok(self, w_seal, {1: [Order(vil_seal, "board", ship_seal)]})
        _step_until(w_seal, lambda: w_seal.units[vil_seal].order.verb == "idle", max_ticks=10)
        self.assertEqual(w_seal.units[vil_seal].inside, 0)
        self.assertEqual(w_seal.counts["blocked"], 1)

        # 3. Ship moves away from shore while villager is approaching -> blocked, never boards across water.
        w_away = World(Grid(["." * 12 + "~" * 10] * 12), [Slot(1, age=3)], rules=RULES, hz=4, trace=True)
        ship_away = w_away.spawn(1, "transport", (12.25, 5.5))
        vil_away = w_away.spawn(1, "villager", (8.5, 5.5))
        _issue_ok(self, w_away, {1: [Order(vil_away, "board", ship_away)]})
        for _ in range(3):
            w_away.step()
            audit(w_away)
        _issue_ok(self, w_away, {1: [Order(ship_away, "move", point=(19.5, 5.5))]})
        _step_until(w_away, lambda: w_away.units[vil_away].order.verb == "idle", max_ticks=30)
        self.assertEqual(w_away.units[vil_away].inside, 0)
        self.assertEqual(w_away.units[vil_away].order.verb, "idle")
        self.assertEqual(w_away.counts["blocked"], 1)

        # 4. Ship parked at (13.9, 5.5): _beach contains (11, 5) via water (12, 5),
        # but separation > 0.9 everywhere in (11, 5) -> refuses cleanly.
        w_far = World(Grid(["." * 12 + "~" * 10] * 12), [Slot(1, age=3)], rules=RULES, hz=4, trace=True)
        ship_far = w_far.spawn(1, "transport", (13.9, 5.5))
        vil_far = w_far.spawn(1, "villager", (11.5, 5.5))
        _issue_ok(self, w_far, {1: [Order(vil_far, "board", ship_far)]})
        _step_until(w_far, lambda: w_far.units[vil_far].order.verb == "idle", max_ticks=10)
        self.assertEqual(w_far.units[vil_far].inside, 0)
        self.assertEqual(w_far.counts["blocked"], 1)

        # 5. Full ship: 6 villagers board capacity-5 transport from inland -> 5 board, 6th gets full.
        w_full = World(Grid(["." * 12 + "~" * 8] * 12), [Slot(1, age=3)], rules=RULES, hz=4, trace=True)
        ship_full = w_full.spawn(1, "transport", (12.25, 5.5))
        crew = [w_full.spawn(1, "villager", (8.5 - 0.3 * (i // 2), 5.2 + 0.6 * (i % 2))) for i in range(6)]
        _issue_ok(self, w_full, {1: [Order(u, "board", ship_full) for u in crew]})
        _step_until(w_full, lambda: all(w_full.units[u].order.verb == "idle" for u in crew), max_ticks=50)
        self.assertEqual(w_full.units[ship_full].capacity_used, 5)
        self.assertEqual(w_full.counts["boarded"], 5)
        self.assertEqual(w_full.counts["full"], 1)
        self.assertEqual(w_full.counts["blocked"], 0)
        self.assertEqual(sum(1 for u in crew if not w_full.units[u].inside), 1)

    def test_crowded_busy_shore_and_no_per_tick_route_scan(self):
        # Busy/crowded shore: stationary units pack (11, 5), inland units use open adjacent shore cell.
        w_busy = World(Grid(["." * 12 + "~" * 8] * 12), [Slot(1, age=3)], rules=RULES, hz=4, trace=True)
        ship = w_busy.spawn(1, "transport", (12.25, 5.5))
        for bx in (11.1, 11.5, 11.8):
            w_busy.spawn(1, "knight", (bx, 5.5))
        b1 = w_busy.spawn(1, "knight", (8.5, 5.5))
        b2 = w_busy.spawn(1, "villager", (8.0, 5.5))
        _issue_ok(self, w_busy, {1: [Order(b1, "board", ship), Order(b2, "board", ship)]})
        _step_until(w_busy, lambda: w_busy.units[b1].inside == ship and w_busy.units[b2].inside == ship, max_ticks=40)
        self.assertEqual((w_busy.units[b1].inside, w_busy.units[b2].inside), (ship, ship))
        self.assertEqual(w_busy.counts["blocked"], 0)

        # Wall detour caches path instead of running A* every tick; unobstructed path uses zero A*.
        rows = ["." * 12 + "~" * 8] * 12
        for y in range(4, 8):
            rows[y] = "." * 9 + "#" + "." * 2 + "~" * 8
        w_detour = World(Grid(rows), [Slot(1, age=3)], rules=RULES, hz=4, trace=True)
        ship_d = w_detour.spawn(1, "transport", (12.25, 5.5))
        vil_d = w_detour.spawn(1, "villager", (4.5, 5.5))
        route_grid = w_detour.routes[1]
        orig_route = route_grid.route
        calls = 0

        def counted_route(*args, **kwargs):
            nonlocal calls
            calls += 1
            return orig_route(*args, **kwargs)

        route_grid.route = counted_route
        _issue_ok(self, w_detour, {1: [Order(vil_d, "board", ship_d)]})
        _step_until(w_detour, lambda: w_detour.units[vil_d].inside == ship_d, max_ticks=80)
        self.assertEqual(w_detour.units[vil_d].inside, ship_d)
        self.assertEqual(w_detour.counts["blocked"], 0)
        self.assertGreater(w_detour.tick, 30)
        # Path is planned once on tick 1 and reused across the whole multi-tick detour.
        self.assertLessEqual(calls, 4)

    def test_fog_isolation_and_non_transport_semantics_unchanged(self):
        # Hidden enemy wall between inland unit and shore cannot steer movement before entering sight.
        rows = ["." * 18 + "~" * 8] * 12
        w_open = World(Grid(rows), [Slot(1, age=3), Slot(2, age=3)], rules=RULES, hz=4, trace=True)
        w_wall = World(Grid(rows), [Slot(1, age=3), Slot(2, age=3)], rules=RULES, hz=4, trace=True)
        for w in (w_open, w_wall):
            w.spawn(1, "transport", (18.25, 5.5))
            w.spawn(1, "villager", (1.5, 5.5))
        for y in range(3, 9):
            w_wall.spawn(2, "wall", (8.5, y + 0.5))
        # Confirm wall at x=8.5 is initially outside sight of both villager (sight=5) and transport (sight=7).
        self.assertEqual(w_open.observe(1), w_wall.observe(1))
        for w in (w_open, w_wall):
            own = {u.kind: u.id for u in w.observe(1).own}
            _issue_ok(self, w, {1: [Order(own["villager"], "board", own["transport"])]})
        for _ in range(8):
            w_open.step()
            w_wall.step()
            audit(w_open)
            audit(w_wall)
            self.assertEqual(w_open.observe(1), w_wall.observe(1))
        # After discovering the enemy wall in sight, villager detours around it and boards.
        own_w = {u.kind: u.id for u in w_wall.observe(1).own}
        _step_until(w_wall, lambda: w_wall.units[own_w["villager"]].inside == own_w["transport"], max_ticks=140)
        self.assertEqual(w_wall.units[own_w["villager"]].inside, own_w["transport"])
        self.assertEqual(w_wall.counts["blocked"], 0)

        # Sanity check: land garrison, land move, and ranged fire semantics remain unchanged.
        w_base = World(Grid.plain(24, 16), [Slot(1, age=3), Slot(2, age=3)], rules=RULES, hz=4, trace=True)
        tc = w_base.spawn(1, "town_center", (6, 8))
        v_garr = w_base.spawn(1, "villager", (2.5, 8.5))
        v_move = w_base.spawn(1, "villager", (10.5, 4.5))
        archer = w_base.spawn(1, "archer", (14.5, 10.5))
        foe = w_base.spawn(2, "villager", (18.5, 10.5))
        self.assertTrue(can_fire(w_base.units[archer], w_base.units[foe], w_base.spec(w_base.units[archer]), w_base.spec(w_base.units[foe])))
        _issue_ok(self, w_base, {1: [Order(v_garr, "board", tc), Order(v_move, "move", point=(12.5, 4.5))]})
        _step_until(w_base, lambda: w_base.units[v_garr].inside == tc and w_base.units[v_move].order.verb == "idle", max_ticks=30)
        self.assertEqual(w_base.units[v_garr].inside, tc)
        self.assertEqual(w_base.units[v_move].pos, (12.5, 4.5))


if __name__ == "__main__":
    unittest.main()
