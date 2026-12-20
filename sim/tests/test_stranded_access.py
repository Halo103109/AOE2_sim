"""Tests for reachable land/water dropoff auditing in end_stranded_gatherers."""
from __future__ import annotations

import json
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.accounting import SCHEMA, summarize
from sim.economy import audit

RULES = Rules.load()


def _issue_ok(tc: unittest.TestCase, w: World, intents: dict[int, list[Order]]) -> None:
    receipts = w.issue(intents)
    bad = [row for row in receipts if row[2]]
    tc.assertEqual(bad, [], f"unexpected rejected orders: {bad}")


def _step_until(tc: unittest.TestCase, w: World, predicate, limit: int = 240) -> None:
    for _ in range(limit):
        if predicate():
            return
        w.step()
    tc.fail(f"condition not reached within {limit} ticks (tick={w.tick})")


def _summarize_readonly(tc: unittest.TestCase, w: World) -> dict:
    """Assert summarize() is pure, read-only, JSON-clean, and matches partial=True on stranded fields."""
    audit(w)
    dirty_before = w._dirty
    events_before = len(w.events)
    phys_before = {k: id(v) for k, v in w.passage.physical.items()}
    routes_before = {
        pid: (g.revision, dict(g.solid), set(g.forest), set(g.walkable))
        for pid, g in w.routes.items()
    }
    snap = w.snapshot()
    snap_checksum = snap.checksum()

    report = summarize(w)
    partial = summarize(w, partial=True)

    tc.assertEqual(w._dirty, dirty_before)
    tc.assertEqual(len(w.events), events_before)
    tc.assertEqual({k: id(v) for k, v in w.passage.physical.items()}, phys_before)
    for pid, before in routes_before.items():
        g = w.routes[pid]
        tc.assertEqual((g.revision, dict(g.solid), set(g.forest), set(g.walkable)), before)
    tc.assertEqual(snap.checksum(), snap_checksum)

    decoded = json.loads(json.dumps(report, allow_nan=False))
    tc.assertEqual(decoded["schema"], SCHEMA)
    tc.assertTrue(decoded["reconciliation"]["ok"], decoded["reconciliation"]["errors"])
    for pid in decoded["players"]:
        stuck_full = decoded["players"][pid]["idle_and_stuck"]
        stuck_part = partial["players"][pid]["idle_and_stuck"]
        tc.assertEqual(stuck_full["end_stranded_gatherers"], stuck_part["end_stranded_gatherers"])
        tc.assertEqual(stuck_full["end_stranded_gatherer_ids"], stuck_part["end_stranded_gatherer_ids"])
    return decoded


class StrandedAccessTests(unittest.TestCase):
    def test_cross_island_team_seat_isolation_foundation_and_crew_exclusion(self):
        """Cross-island own depot, teammate local depot, and unfinished local foundation
        must still mark a returning gatherer stranded; boarded crew must not be flagged."""
        rows = ["." * 10 + "~" * 4 + "." * 14] * 10 + ["~" * 28] * 4
        w = World(
            Grid(rows),
            [
                Slot(3, team=1, age=3, stock=(200, 300, 0, 0)),
                Slot(9, team=1, age=3, stock=(200, 300, 0, 0)),
            ],
            rules=RULES,
            seed=11,
            hz=4,
            limit_s=300,
            trace=True,
        )
        # Seat 3 has a TC only on west island, plus a wrong-kind mining camp and unfinished lumber camp on east island.
        w.spawn(3, "town_center", (6, 5))
        w.spawn(3, "mining_camp", (25, 3))
        camp_site = w.spawn(3, "lumber_camp", (22, 8), hp=1, foundation=True)
        e_builder = w.spawn(3, "villager", (20.5, 8.5))
        ship = w.spawn(3, "transport", (10.5, 5.5))
        v3 = w.spawn(3, "villager", (9.5, 4.5))
        w_tree = w.resource("wood", (9.5, 3.5), 30)
        e_gold = w.resource("gold", (15.5, 6.5), 30)

        # Teammate seat 9 has a completed lumber camp on east island and its own returning villager.
        w.spawn(9, "lumber_camp", (25, 7))
        v9 = w.spawn(9, "villager", (17.5, 7.5))
        e_tree = w.resource("wood", (16.5, 7.5), 30)

        _issue_ok(self, w, {3: [Order(v3, "gather", w.resource_handle(3, w_tree))]})
        _step_until(self, w, lambda: w.units[v3].cargo >= 4)
        _issue_ok(self, w, {3: [Order(v3, "board", ship)]})
        _step_until(self, w, lambda: w.units[v3].inside == ship)

        # Mid-voyage passenger aboard transport ship carries wood but must not be flagged stranded.
        _issue_ok(self, w, {3: [Order(ship, "move", point=(13.5, 5.5))]})
        w.step()
        mid_report = _summarize_readonly(self, w)
        self.assertEqual(mid_report["players"]["3"]["idle_and_stuck"]["end_stranded_gatherers"], 0)
        self.assertEqual(mid_report["players"]["3"]["idle_and_stuck"]["end_stranded_gatherer_ids"], [])
        self.assertEqual(mid_report["players"]["3"]["carriers"]["currently_inside"], 1)

        _step_until(self, w, lambda: w.units[ship].order.verb == "idle")
        _issue_ok(self, w, {3: [Order(ship, "unload", point=(14.5, 5.5))]})
        w.step()

        # Seat 3 villager switches to east gold (triggers wood return); seat 9 villager harvests east wood until returning.
        _issue_ok(
            self,
            w,
            {
                3: [Order(v3, "gather", w.resource_handle(3, e_gold))],
                9: [Order(v9, "gather", w.resource_handle(9, e_tree))],
            },
        )
        _step_until(self, w, lambda: w.units[v3].returning and w.units[v9].returning and w.units[v9].cargo > 0)

        stranded_snap = w.snapshot()
        stranded_cs = stranded_snap.checksum()
        report = _summarize_readonly(self, w)
        self.assertEqual(report["players"]["3"]["idle_and_stuck"]["end_stranded_gatherers"], 1)
        self.assertEqual(report["players"]["3"]["idle_and_stuck"]["end_stranded_gatherer_ids"], [v3])
        self.assertEqual(report["players"]["9"]["idle_and_stuck"]["end_stranded_gatherers"], 0)
        self.assertEqual(report["players"]["9"]["idle_and_stuck"]["end_stranded_gatherer_ids"], [])
        self.assertEqual(report["teams"]["team:1"]["idle_and_stuck"]["end_stranded_gatherers"], 1)

        # Finishing seat 3's east lumber camp restores a reachable own wood depot on the forked branch.
        recovered = stranded_snap.fork()
        _issue_ok(self, recovered, {3: [Order(e_builder, "finish", camp_site)]})
        _step_until(self, recovered, lambda: recovered.units[camp_site].builders_needed == 0)
        self.assertTrue(recovered.units[v3].returning and recovered.units[v3].cargo > 0)
        rec_report = _summarize_readonly(self, recovered)
        self.assertEqual(rec_report["players"]["3"]["idle_and_stuck"]["end_stranded_gatherers"], 0)
        self.assertEqual(rec_report["players"]["3"]["idle_and_stuck"]["end_stranded_gatherer_ids"], [])
        self.assertEqual(stranded_snap.checksum(), stranded_cs)

    def test_water_land_separated_dock_no_land_crossing_and_shallow_detour(self):
        """A fishing ship separated from its only dock by 1 land tile (or facing a landlocked dock)
        is stranded even if a land mill exists; a shallow channel detour makes it reachable."""
        # 1-tile land strip at x=5 separates west water (0..4) from east water (6..11); land strip at y=0..1 hosts a mill.
        rows = [
            ".." + "." * 3 + "." + "~" * 6,
            ".." + "." * 3 + "." + "~" * 6,
            "~" * 5 + "." + "~" * 6,
            "~" * 5 + "." + "~" * 6,
            "~" * 5 + "." + "~" * 6,
            "~" * 5 + "." + "~" * 6,
            "~" * 5 + "." + "~" * 6,
            "~" * 5 + "." + "~" * 6,
        ]
        w = World(Grid(rows), [Slot(1, age=2)], rules=RULES, seed=7, hz=4, limit_s=180, trace=True)
        w.spawn(1, "mill", (1, 1))  # Land food depot must not satisfy a water fishing ship.
        w.spawn(1, "dock", (7.5, 4.5))  # Footprint x=6..8, y=3..5; x=5 is land.
        boat = w.spawn(1, "fishing_ship", (3.5, 4.5))
        fish = w.resource("food", (3.5, 5.5), 40, medium="water")

        _issue_ok(self, w, {1: [Order(boat, "gather", w.resource_handle(1, fish))]})
        _step_until(self, w, lambda: w.units[boat].returning and w.units[boat].cargo > 0)
        for _ in range(12):
            w.step()
        # No land crossing delivery occurred; fishing ship remains stranded with cargo intact.
        self.assertEqual(w.players[1].totals.get("delivered", [0] * 4)[0], 0)
        self.assertGreater(w.units[boat].cargo, 0)
        report = _summarize_readonly(self, w)
        self.assertEqual(report["players"]["1"]["idle_and_stuck"]["end_stranded_gatherers"], 1)
        self.assertEqual(report["players"]["1"]["idle_and_stuck"]["end_stranded_gatherer_ids"], [boat])

        # Opening a single shallow ('=') channel at the bottom row enables a water detour around the land barrier.
        detour_rows = list(rows)
        detour_rows[-1] = "~" * 5 + "=" + "~" * 6
        w_detour = World(Grid(detour_rows), [Slot(1, age=2)], rules=RULES, seed=7, hz=4, limit_s=180, trace=True)
        w_detour.spawn(1, "dock", (7.5, 4.5))
        boat_d = w_detour.spawn(1, "fishing_ship", (3.5, 4.5))
        fish_d = w_detour.resource("food", (3.5, 5.5), 40, medium="water")

        _issue_ok(self, w_detour, {1: [Order(boat_d, "gather", w_detour.resource_handle(1, fish_d))]})
        _step_until(self, w_detour, lambda: w_detour.units[boat_d].returning and w_detour.units[boat_d].cargo > 0)
        detour_report = _summarize_readonly(self, w_detour)
        self.assertEqual(detour_report["players"]["1"]["idle_and_stuck"]["end_stranded_gatherers"], 0)
        self.assertEqual(detour_report["players"]["1"]["idle_and_stuck"]["end_stranded_gatherer_ids"], [])

        # Completely landlocked dock (zero open adjacent water berths) also reports stranded.
        pocket_rows = [
            "~" * 4 + "." * 7,
            "~" * 4 + "." * 7,
            "~" * 4 + "." * 2 + "~~~" + "." * 2,
            "~" * 4 + "." * 2 + "~~~" + "." * 2,
            "~" * 4 + "." * 2 + "~~~" + "." * 2,
            "~" * 4 + "." * 7,
            "~" * 4 + "." * 7,
        ]
        w_lock = World(Grid(pocket_rows), [Slot(1, age=2)], rules=RULES, seed=9, hz=4, limit_s=180, trace=True)
        w_lock.spawn(1, "dock", (7.5, 3.5))
        boat_l = w_lock.spawn(1, "fishing_ship", (2.5, 3.5))
        fish_l = w_lock.resource("food", (2.5, 4.5), 40, medium="water")
        _issue_ok(self, w_lock, {1: [Order(boat_l, "gather", w_lock.resource_handle(1, fish_l))]})
        _step_until(self, w_lock, lambda: w_lock.units[boat_l].returning and w_lock.units[boat_l].cargo > 0)
        lock_report = _summarize_readonly(self, w_lock)
        self.assertEqual(lock_report["players"]["1"]["idle_and_stuck"]["end_stranded_gatherers"], 1)
        self.assertEqual(lock_report["players"]["1"]["idle_and_stuck"]["end_stranded_gatherer_ids"], [boat_l])

    def test_river_bridge_gate_permissions_lock_unlock_and_walled_detour(self):
        """Permitted river-bridge gates and shallow crossings are reachable per seat;
        locking/revoking gates or fully walling a depot flags stranded, and restoring access clears it."""
        # River at x=7..8 with a 1-tile shallow bridge ('=') at y=3; seat 3 places a gate at bridgehead (6.5, 3.5).
        rows = [
            "......." + "~~" + ".......",
            "......." + "~~" + ".......",
            "......." + "~~" + ".......",
            "......." + "==" + ".......",
            "......." + "~~" + ".......",
            "......." + "~~" + ".......",
            "......." + "~~" + ".......",
        ]
        w = World(
            Grid(rows),
            [Slot(3, team=1, age=2), Slot(9, team=1, age=2)],
            rules=RULES,
            seed=13,
            hz=4,
            limit_s=180,
            trace=True,
            systems={"relations": {"gates": ["wall"]}},
        )
        # Seal the west bridgehead with walls above/below (6, 3) and a controllable gate at (6, 3).
        w.spawn(3, "wall", (6.5, 2.5))
        w.spawn(3, "wall", (6.5, 4.5))
        w.spawn(3, "wall", (5.5, 2.5))
        w.spawn(3, "wall", (5.5, 4.5))
        w.spawn(3, "wall", (6.5, 0.5))
        w.spawn(3, "wall", (6.5, 1.5))
        w.spawn(3, "wall", (6.5, 5.5))
        w.spawn(3, "wall", (6.5, 6.5))
        gate = w.spawn(3, "wall", (6.5, 3.5))

        # Both seats have their own completed lumber camp on the east bank, and returners on the west bank.
        w.spawn(3, "lumber_camp", (13, 2))
        w.spawn(9, "lumber_camp", (13, 5))
        v3 = w.spawn(3, "villager", (1.5, 1.5))
        v9 = w.spawn(9, "villager", (1.5, 5.5))
        t3 = w.resource("wood", (1.5, 2.5), 10)
        t9 = w.resource("wood", (1.5, 4.5), 10)

        # Lock gate first so neither villager crosses before both reach returning state.
        _issue_ok(
            self,
            w,
            {
                3: [Order(gate, "gate_lock"), Order(v3, "gather", w.resource_handle(3, t3))],
                9: [Order(v9, "gather", w.resource_handle(9, t9))],
            },
        )
        _step_until(self, w, lambda: w.units[v3].returning and w.units[v9].returning)

        # 1. Locked gate: both seats stranded.
        rep_locked = _summarize_readonly(self, w)
        self.assertEqual(rep_locked["players"]["3"]["idle_and_stuck"]["end_stranded_gatherers"], 1)
        self.assertEqual(rep_locked["players"]["3"]["idle_and_stuck"]["end_stranded_gatherer_ids"], [v3])
        self.assertEqual(rep_locked["players"]["9"]["idle_and_stuck"]["end_stranded_gatherers"], 1)
        self.assertEqual(rep_locked["players"]["9"]["idle_and_stuck"]["end_stranded_gatherer_ids"], [v9])

        # 2. Unlock gate: owner seat 3 passes, teammate seat 9 still denied until gate_allow.
        _issue_ok(self, w, {3: [Order(gate, "gate_unlock")]})
        w.step()
        self.assertTrue(w._dirty)
        rep_owner_only = _summarize_readonly(self, w)
        self.assertEqual(rep_owner_only["players"]["3"]["idle_and_stuck"]["end_stranded_gatherers"], 0)
        self.assertEqual(rep_owner_only["players"]["9"]["idle_and_stuck"]["end_stranded_gatherers"], 1)
        self.assertEqual(rep_owner_only["players"]["9"]["idle_and_stuck"]["end_stranded_gatherer_ids"], [v9])

        # 3. Grant ally seat 9 gate_allow: immediately reachable on post-step dirty world without observe().
        _issue_ok(self, w, {3: [Order(gate, "gate_allow", 9)]})
        w.step()
        self.assertTrue(w._dirty)
        rep_allowed = _summarize_readonly(self, w)
        self.assertEqual(rep_allowed["players"]["3"]["idle_and_stuck"]["end_stranded_gatherers"], 0)
        self.assertEqual(rep_allowed["players"]["9"]["idle_and_stuck"]["end_stranded_gatherers"], 0)

        # 4. Revoke seat 9: seat 9 is stranded again while seat 3 remains reachable.
        _issue_ok(self, w, {3: [Order(gate, "gate_revoke", 9)]})
        w.step()
        rep_revoked = _summarize_readonly(self, w)
        self.assertEqual(rep_revoked["players"]["3"]["idle_and_stuck"]["end_stranded_gatherers"], 0)
        self.assertEqual(rep_revoked["players"]["9"]["idle_and_stuck"]["end_stranded_gatherers"], 1)
        self.assertEqual(rep_revoked["players"]["9"]["idle_and_stuck"]["end_stranded_gatherer_ids"], [v9])

    def test_walled_depot_tree_block_restored_and_crowding_and_fog_isolation(self):
        """A fully walled/tree-sealed depot in fog is audited without leaking fog to player views;
        clearing the blocking tree restores access; temporary unit crowding never false-positives."""
        # West yard (x=0..15) separated from east depot room (x=17..26) by a cliff wall at x=16 with 1 gap at (16, 4).
        rows = [
            "." * 16 + "#" + "." * 10,
            "." * 16 + "#" + "." * 10,
            "." * 16 + "#" + "." * 10,
            "." * 16 + "#" + "." * 10,
            "." * 16 + "." + "." * 10,
            "." * 16 + "#" + "." * 10,
            "." * 16 + "#" + "." * 10,
            "." * 16 + "#" + "." * 10,
        ]
        w = World(Grid(rows), [Slot(1, age=2), Slot(2, age=2)], rules=RULES, seed=21, hz=4, limit_s=180, trace=True)
        w.spawn(1, "lumber_camp", (25, 4))  # East room; distance 8.5 from (16.5, 4.5), so doorway is in fog.
        v1 = w.spawn(1, "villager", (1.5, 4.5))
        cutter = w.spawn(2, "villager", (15.5, 4.5))
        tree_w = w.resource("wood", (1.5, 3.5), 10)
        # Blocking tree seals the single doorway (16, 4), outside both v1's and lumber_camp's sight radius.
        door_tree = w.resource("wood", (16.5, 4.5), 1, blocks=True)

        self.assertNotIn((16, 4), w.routes[1].forest)
        _issue_ok(self, w, {1: [Order(v1, "gather", w.resource_handle(1, tree_w))]})
        _step_until(self, w, lambda: w.units[v1].returning and w.units[v1].cargo > 0)

        # Still unseen by seat 1, yet physically sealed: referee marks stranded without mutating seat 1's fog/routes.
        self.assertNotIn((16, 4), w.routes[1].forest)
        view_before = w.observe(1)
        rep_sealed = _summarize_readonly(self, w)
        self.assertEqual(rep_sealed["players"]["1"]["idle_and_stuck"]["end_stranded_gatherers"], 1)
        self.assertEqual(rep_sealed["players"]["1"]["idle_and_stuck"]["end_stranded_gatherer_ids"], [v1])
        self.assertEqual(w.observe(1), view_before)
        self.assertNotIn((16, 4), w.routes[1].forest)

        # Clearing the blocking tree restores a corridor path to the east lumber camp.
        _issue_ok(self, w, {2: [Order(cutter, "gather", w.resource_handle(2, door_tree))]})
        _step_until(self, w, lambda: w.nodes[door_tree].amount == 0)
        self.assertEqual(w.counts["tree_cleared"], 1)
        self.assertTrue(w.units[v1].returning and w.units[v1].cargo > 0)
        rep_open = _summarize_readonly(self, w)
        self.assertEqual(rep_open["players"]["1"]["idle_and_stuck"]["end_stranded_gatherers"], 0)
        self.assertEqual(rep_open["players"]["1"]["idle_and_stuck"]["end_stranded_gatherer_ids"], [])

        # Completely walled-off depot (every cardinal berth sealed by non-gate walls) also reports stranded,
        # while removing one wall to create a detour restores reachability.
        w_wall = World(Grid.plain(12, 8), [Slot(1, age=2)], rules=RULES, seed=22, hz=4, limit_s=180, trace=True)
        w_wall.spawn(1, "lumber_camp", (8, 4))  # Footprint x=7..8, y=3..4.
        walls = []
        for wx, wy in ((7, 2), (8, 2), (7, 5), (8, 5), (6, 3), (6, 4), (9, 3), (9, 4)):
            walls.append(w_wall.spawn(1, "wall", (wx + 0.5, wy + 0.5)))
        vw = w_wall.spawn(1, "villager", (2.5, 4.5))
        tw = w_wall.resource("wood", (2.5, 3.5), 10)
        _issue_ok(self, w_wall, {1: [Order(vw, "gather", w_wall.resource_handle(1, tw))]})
        _step_until(self, w_wall, lambda: w_wall.units[vw].returning and w_wall.units[vw].cargo > 0)
        rep_walled = _summarize_readonly(self, w_wall)
        self.assertEqual(rep_walled["players"]["1"]["idle_and_stuck"]["end_stranded_gatherers"], 1)
        self.assertEqual(rep_walled["players"]["1"]["idle_and_stuck"]["end_stranded_gatherer_ids"], [vw])
        # Breaching the far east wall creates a detour around the depot; no longer stranded.
        w_wall.kill(w_wall.units[walls[-1]], 0, "combat")
        rep_breached = _summarize_readonly(self, w_wall)
        self.assertEqual(rep_breached["players"]["1"]["idle_and_stuck"]["end_stranded_gatherers"], 0)
        self.assertEqual(rep_breached["players"]["1"]["idle_and_stuck"]["end_stranded_gatherer_ids"], [])

        # Temporary mobile-unit crowding around every berth of a land depot and water dock never false-positives.
        w_crowd = World(
            Grid(["." * 14] * 6 + ["~" * 14] * 6),
            [Slot(1, age=2)],
            rules=RULES,
            seed=23,
            hz=4,
            limit_s=180,
            trace=True,
        )
        # Land lumber camp at (10, 3) -> footprint x=9..10, y=2..3; fill all 8 cardinal berths with idle units.
        w_crowd.spawn(1, "lumber_camp", (10, 3))
        for bx, by in ((9, 1), (10, 1), (9, 4), (10, 4), (8, 2), (8, 3), (11, 2), (11, 3)):
            w_crowd.spawn(1, "knight", (bx + 0.5, by + 0.5))
        vc = w_crowd.spawn(1, "villager", (1.5, 2.5))
        tc_node = w_crowd.resource("wood", (1.5, 3.5), 4)

        # Water dock at (10.5, 8.5) -> footprint x=9..11, y=7..9; fill all 12 cardinal berths with galleys.
        w_crowd.spawn(1, "dock", (10.5, 8.5))
        for bx, by in (
            (9, 6), (10, 6), (11, 6),
            (9, 10), (10, 10), (11, 10),
            (8, 7), (8, 8), (8, 9),
            (12, 7), (12, 8), (12, 9),
        ):
            w_crowd.spawn(1, "galley", (bx + 0.5, by + 0.5))
        bc = w_crowd.spawn(1, "fishing_ship", (1.5, 8.5))
        fc_node = w_crowd.resource("food", (1.5, 9.5), 5, medium="water")

        _issue_ok(
            self,
            w_crowd,
            {
                1: [
                    Order(vc, "gather", w_crowd.resource_handle(1, tc_node)),
                    Order(bc, "gather", w_crowd.resource_handle(1, fc_node)),
                ]
            },
        )
        _step_until(
            self,
            w_crowd,
            lambda: w_crowd.units[vc].returning and w_crowd.units[vc].cargo > 0
            and w_crowd.units[bc].returning and w_crowd.units[bc].cargo > 0,
        )
        rep_crowd = _summarize_readonly(self, w_crowd)
        self.assertEqual(rep_crowd["players"]["1"]["idle_and_stuck"]["end_stranded_gatherers"], 0)
        self.assertEqual(rep_crowd["players"]["1"]["idle_and_stuck"]["end_stranded_gatherer_ids"], [])


if __name__ == "__main__":
    unittest.main()
