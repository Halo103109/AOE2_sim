"""Independent 4-neighbor BFS oracle checks for land/water dropoff topology.

Cross-checks ``sim/dropoff.py`` and ``sim/accounting.py`` against a standalone
4-neighbor connectivity oracle (using zero helpers from ``sim.dropoff`` or
``sim.accounting``) on small bounded maps covering:
- real ``Rules.load()`` cross-island carry Orders (land transport + water bay)
  with stranded detection and local depot construction recovery,
- 1-tile slits, diagonal corner pinches, in-sight walls, and shallows ('='),
- 4-way split berth groups and 3-depot near/far detour selection,
- mid-return route sealing, wall/tree/gate recovery, and mirror symmetry,
- a compact multi-seed bounded oracle matrix (synthetic + ``Rules.load()``).
"""
from __future__ import annotations

from collections import deque
from math import floor
import random
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.accounting import summarize as accounting_summarize
from sim.economy import audit
from sim.rules import Spec

STD = Rules.load()


def _synthetic_rules(*, sight: float = 28.0) -> Rules:
    """Compact offline synthetic rules for bounded topology screening."""
    return Rules(
        "delivery-topology-oracle",
        specs=[
            Spec("depot1", hp=200, sight=sight, medium="land", footprint=1, pop=0, group="building",
                 cost=(0, 10, 0, 0), seconds=1.0, accepts=("wood", "food")),
            Spec("depot2", hp=200, sight=sight, medium="land", footprint=2, pop=0, group="building",
                 cost=(0, 20, 0, 0), seconds=1.0, accepts=("wood", "food")),
            Spec("depot3", hp=250, sight=sight, medium="land", footprint=3, pop=0, group="building",
                 cost=(0, 30, 0, 0), seconds=1.0, accepts=("wood", "food")),
            Spec("depot4", hp=300, sight=sight, medium="land", footprint=4, pop=0, group="building",
                 cost=(0, 40, 0, 0), seconds=1.0, accepts=("wood", "food")),
            Spec("wall", hp=150, sight=2.0, medium="land", footprint=1, pop=0, group="building",
                 cost=(0, 5, 0, 0), seconds=0.5),
            Spec("dock1", hp=150, sight=sight, medium="water", footprint=1, pop=0, group="building",
                 cost=(0, 10, 0, 0), seconds=1.0, accepts=("food",)),
            Spec("dock2", hp=200, sight=sight, medium="water", footprint=2, pop=0, group="building",
                 cost=(0, 20, 0, 0), seconds=1.0, accepts=("food",)),
            Spec("dock3", hp=250, sight=sight, medium="water", footprint=3, pop=0, group="building",
                 cost=(0, 30, 0, 0), seconds=1.0, accepts=("food",)),
            Spec("sea_wall", hp=150, sight=2.0, medium="water", footprint=1, pop=0, group="building",
                 cost=(0, 5, 0, 0), seconds=0.5),
            Spec("worker", hp=32, speed=2.0, sight=sight, medium="land", radius=0.25, group="worker",
                 gathers=("wood", "food"), capacity=4),
            Spec("boat", hp=40, speed=2.0, sight=sight, medium="water", radius=0.4, group="ship",
                 gathers=("food",), capacity=4),
        ],
        rates={"food": 4.0, "wood": 4.0, "gold": 4.0, "stone": 4.0},
    )


SYN = _synthetic_rules()


def _issue_ok(tc: unittest.TestCase, w: World, intents: dict[int, list[Order]]) -> None:
    receipts = w.issue(intents)
    bad = [row for row in receipts if row[2]]
    tc.assertEqual(bad, [], f"unexpected rejected orders: {bad}")


def _deliveries(w: World, actor: int | None = None) -> list[dict]:
    return [
        ev
        for ev in w.events
        if ev["event"] == "delivery" and (actor is None or ev["actor"] == actor)
    ]


def _independent_passable(w: World, pid: int, medium: str) -> list[list[bool]]:
    """Standalone physical tile passability matrix (independent of sim.dropoff/accounting)."""
    grid = w.grid
    allowed = (".", "=") if medium == "land" else ("~", "=")
    walkable = set(grid.walkable)
    relations = w.systems.relations if w.systems is not None else None
    if relations is not None and relations.gates:
        for uid, unit in w.units.items():
            if unit.kind in relations.gates and relations.passable(w, pid, unit):
                walkable.add(uid)
    return [
        [
            (
                grid.rows[y][x] in allowed
                and (x, y) not in grid.forest
                and ((x, y) not in grid.solid or grid.solid[(x, y)] in walkable)
            )
            for x in range(grid.width)
        ]
        for y in range(grid.height)
    ]


def _independent_berths(depot, spec, passable: list[list[bool]]) -> set[tuple[int, int]]:
    """Standalone 4-neighbor berth cells around a depot footprint."""
    h, width = len(passable), len(passable[0])
    fp = spec.footprint
    cells: set[tuple[int, int]] = set()
    if fp:
        left = int(depot.x - fp / 2)
        top = int(depot.y - fp / 2)
        right, bottom = left + fp, top + fp
        for y in range(top, bottom):
            for x in range(left, right):
                if 0 <= x < width and 0 <= y < h and passable[y][x]:
                    cells.add((x, y))
        for x in range(left, right):
            for y in (top - 1, bottom):
                if 0 <= x < width and 0 <= y < h and passable[y][x]:
                    cells.add((x, y))
        for y in range(top, bottom):
            for x in (left - 1, right):
                if 0 <= x < width and 0 <= y < h and passable[y][x]:
                    cells.add((x, y))
    else:
        dx, dy = floor(depot.x), floor(depot.y)
        if 0 <= dx < width and 0 <= dy < h and passable[dy][dx]:
            cells.add((dx, dy))
        else:
            for ox, oy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                nx, ny = dx + ox, dy + oy
                if 0 <= nx < width and 0 <= ny < h and passable[ny][nx]:
                    cells.add((nx, ny))
    return cells


def _independent_bfs_oracle(w: World, pid: int, worker, cargo_kind: str) -> tuple[bool, set[int]]:
    """Independent 4-neighbor BFS from ``worker``'s tile to completed own matching depots."""
    spec = w.spec(worker)
    medium = spec.medium
    passable = _independent_passable(w, pid, medium)
    h, width = len(passable), len(passable[0])
    sx, sy = floor(worker.x), floor(worker.y)

    seeds: list[tuple[int, int]] = []
    if 0 <= sx < width and 0 <= sy < h and passable[sy][sx]:
        seeds.append((sx, sy))
    else:
        for ox, oy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nx, ny = sx + ox, sy + oy
            if 0 <= nx < width and 0 <= ny < h and passable[ny][nx]:
                seeds.append((nx, ny))

    visited: set[tuple[int, int]] = set(seeds)
    queue = deque(seeds)
    while queue:
        cx, cy = queue.popleft()
        for ox, oy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nx, ny = cx + ox, cy + oy
            if 0 <= nx < width and 0 <= ny < h and passable[ny][nx] and (nx, ny) not in visited:
                visited.add((nx, ny))
                queue.append((nx, ny))

    reachable: set[int] = set()
    for u in w.units.values():
        if u.owner != pid or u.builders_needed or u.inside:
            continue
        dspec = w.spec(u)
        if dspec.medium != medium or cargo_kind not in dspec.accepts:
            continue
        if visited & _independent_berths(u, dspec, passable):
            reachable.add(u.id)
    return bool(reachable), reachable


def _verify_gather_and_return_against_oracle(
    tc: unittest.TestCase,
    w: World,
    worker_id: int,
    res_kind: str,
    *,
    pid: int = 1,
    gather_limit: int = 160,
    return_limit: int = 220,
    expected_reachable: bool | None = None,
    label: str = "",
) -> tuple[bool, set[int], list[dict]]:
    """Step through real gather -> return and assert dropoff & accounting match the 4-neighbor oracle."""
    p_key = str(pid)
    medium = w.spec(w.units[worker_id]).medium
    for _ in range(gather_limit):
        w.step()
        audit(w)
        tc.assertTrue(w.grid.allows(w.units[worker_id].pos, medium), label)
        if w.units[worker_id].returning or _deliveries(w, worker_id):
            break
    else:
        tc.fail(f"{label}: worker never entered returning state within {gather_limit} ticks")

    dels_early = _deliveries(w, worker_id)
    if dels_early:
        oracle_ok, reachable = _independent_bfs_oracle(w, pid, w.units[worker_id], res_kind)
        if expected_reachable is not None:
            tc.assertEqual(oracle_ok, expected_reachable, label)
        tc.assertTrue(oracle_ok, f"{label}: delivered despite unreachable oracle")
        tc.assertIn(dels_early[0]["target"], reachable, label)
        acct = accounting_summarize(w)
        tc.assertTrue(acct["reconciliation"]["ok"], acct["reconciliation"]["errors"])
        tc.assertEqual(acct["players"][p_key]["idle_and_stuck"]["end_stranded_gatherers"], 0, label)
        return oracle_ok, reachable, dels_early

    oracle_ok, reachable = _independent_bfs_oracle(w, pid, w.units[worker_id], res_kind)
    if expected_reachable is not None:
        tc.assertEqual(oracle_ok, expected_reachable, label)

    acct_pre = accounting_summarize(w)
    tc.assertTrue(acct_pre["reconciliation"]["ok"], acct_pre["reconciliation"]["errors"])
    tc.assertEqual(
        acct_pre["players"][p_key]["idle_and_stuck"]["end_stranded_gatherer_ids"],
        [] if oracle_ok else [worker_id],
        label,
    )

    for _ in range(return_limit):
        w.step()
        audit(w)
        tc.assertTrue(w.grid.allows(w.units[worker_id].pos, medium), label)
        if _deliveries(w, worker_id):
            break

    dels = _deliveries(w, worker_id)
    acct_end = accounting_summarize(w)
    tc.assertTrue(acct_end["reconciliation"]["ok"], acct_end["reconciliation"]["errors"])

    if oracle_ok:
        tc.assertEqual(len(dels), 1, f"{label}: expected 1 delivery, got {dels}")
        tc.assertIn(dels[0]["target"], reachable, label)
        tc.assertEqual(w.units[worker_id].cargo, 0, label)
        tc.assertEqual(w.counts["blocked"], 0, label)
        tc.assertEqual(acct_end["players"][p_key]["idle_and_stuck"]["end_stranded_gatherer_ids"], [], label)
    else:
        tc.assertEqual(dels, [], f"{label}: illegal delivery across disconnected topology")
        tc.assertGreater(w.units[worker_id].cargo, 0, label)
        tc.assertEqual(w.counts["blocked"], 1, label)
        tc.assertEqual(acct_end["players"][p_key]["idle_and_stuck"]["end_stranded_gatherer_ids"], [worker_id], label)
        tc.assertEqual(acct_end["players"][p_key]["idle_and_stuck"]["end_blocked_units"], 1, label)
    return oracle_ok, reachable, dels


class DeliveryTopologyOracleTests(unittest.TestCase):
    def test_cross_island_carry_orders_stranded_and_local_recovery(self):
        """Real Rules.load() cross-island land transport and water bay separation:
        independent 4-neighbor oracle matches blocked/stranded while isolated or during
        foundation build, then matches recovery delivery once a local depot finishes."""
        # Part A: Land villager gathers on West island, crosses a 4-tile sea strait via
        # transport ship, and switches to East gold while only a West town_center exists.
        land_rows = ["." * 8 + "~" * 4 + "." * 12] * 10
        w = World(Grid(land_rows), [Slot(1, age=3, stock=(0, 200, 0, 0))], rules=STD, hz=4, limit_s=300, trace=True)
        w.spawn(1, "town_center", (5.0, 5.0))  # West island depot, unreachable from East island
        ship = w.spawn(1, "transport", (8.5, 5.5))
        carrier = w.spawn(1, "villager", (7.5, 4.5))
        builder = w.spawn(1, "villager", (18.5, 7.5))
        west_tree = w.resource("wood", (7.5, 3.5), 20)
        east_gold = w.resource("gold", (13.5, 5.5), 20)

        _issue_ok(self, w, {1: [Order(carrier, "gather", w.resource_handle(1, west_tree))]})
        for _ in range(80):
            w.step()
            audit(w)
            if w.units[carrier].cargo >= 4:
                break
        self.assertGreaterEqual(w.units[carrier].cargo, 4)
        held_wood = w.units[carrier].cargo

        _issue_ok(self, w, {1: [Order(carrier, "board", ship)]})
        for _ in range(40):
            w.step()
            audit(w)
            if w.units[carrier].inside == ship:
                break
        self.assertEqual(w.units[carrier].inside, ship)

        _issue_ok(self, w, {1: [Order(ship, "move", point=(11.5, 5.5))]})
        for _ in range(40):
            w.step()
            audit(w)
            if w.units[ship].order.verb == "idle":
                break
        _issue_ok(self, w, {1: [Order(ship, "unload", point=(12.5, 5.5))]})
        w.step()
        audit(w)
        self.assertEqual(w.units[carrier].inside, 0)

        # Switching to East gold forces return of held wood: West TC is unreachable across strait.
        _issue_ok(self, w, {1: [Order(carrier, "gather", w.resource_handle(1, east_gold))]})
        for _ in range(30):
            w.step()
            audit(w)
            self.assertTrue(w.grid.allows(w.units[carrier].pos, "land"))
            if w.units[carrier].returning and w.counts["blocked"] >= 1:
                break
        self.assertEqual(_independent_bfs_oracle(w, 1, w.units[carrier], "wood"), (False, set()))
        self.assertEqual(_deliveries(w, carrier), [])
        self.assertEqual(w.units[carrier].cargo, held_wood)
        acct_iso = accounting_summarize(w)
        self.assertTrue(acct_iso["reconciliation"]["ok"], acct_iso["reconciliation"]["errors"])
        self.assertEqual(acct_iso["players"]["1"]["idle_and_stuck"]["end_stranded_gatherer_ids"], [carrier])
        self.assertEqual(acct_iso["players"]["1"]["idle_and_stuck"]["end_blocked_units"], 1)

        # Build a non-adjacent East lumber_camp: foundation must remain unreachable, completion recovers cleanly.
        _issue_ok(self, w, {1: [Order(builder, "build", point=(19.0, 6.0), item="lumber_camp")]})
        east_camp = max(w.units)
        for _ in range(8):
            w.step()
            audit(w)
        self.assertGreater(w.units[east_camp].builders_needed, 0)
        self.assertEqual(_independent_bfs_oracle(w, 1, w.units[carrier], "wood"), (False, set()))
        self.assertEqual(_deliveries(w, carrier), [])
        self.assertEqual(
            accounting_summarize(w)["players"]["1"]["idle_and_stuck"]["end_stranded_gatherer_ids"],
            [carrier],
        )

        for _ in range(260):
            w.step()
            audit(w)
            self.assertTrue(w.grid.allows(w.units[carrier].pos, "land"))
            if _deliveries(w, carrier):
                break
        else:
            self.fail("cross-island villager did not deliver after local lumber_camp completed")

        self.assertEqual(w.units[east_camp].builders_needed, 0)
        self.assertEqual(_independent_bfs_oracle(w, 1, w.units[carrier], "wood"), (True, {east_camp}))
        self.assertEqual(
            [(e["target"], e["resource"], e["amount"]) for e in _deliveries(w, carrier)],
            [(east_camp, "wood", held_wood)],
        )
        acct_rec = accounting_summarize(w)
        self.assertTrue(acct_rec["reconciliation"]["ok"], acct_rec["reconciliation"]["errors"])
        self.assertEqual(acct_rec["players"]["1"]["idle_and_stuck"]["end_stranded_gatherers"], 0)
        self.assertEqual(acct_rec["players"]["1"]["idle_and_stuck"]["end_blocked_units"], 0)

        # Part B: Water fishing_ship (Rules.load()) in a West bay separated by a 2-tile island from East dock;
        # stranded while isolated and during foundation build, then recovers once shore villager finishes West dock.
        water_rows = ["~~~~~~..~~~~~~"] * 10
        ww = World(Grid(water_rows), [Slot(1, age=3, stock=(0, 300, 0, 0))], rules=STD, hz=4, limit_s=300, trace=True)
        ww.spawn(1, "dock", (10.5, 5.5))  # East sea dock, unreachable across x=6..7 island
        shore_builder = ww.spawn(1, "villager", (6.5, 2.5))
        ship_w = ww.spawn(1, "fishing_ship", (2.5, 7.5))
        fish_w = ww.resource("food", (2.5, 7.5), 5, medium="water")

        _issue_ok(self, ww, {1: [Order(ship_w, "gather", ww.resource_handle(1, fish_w))]})
        _verify_gather_and_return_against_oracle(
            self, ww, ship_w, "food", expected_reachable=False, label="cross_island_water_isolated"
        )

        # Build a 3x3 West-bay dock (x=[3,6), y=[1,4)) adjacent to shore_builder at (6.5, 2.5).
        _issue_ok(self, ww, {1: [Order(shore_builder, "build", point=(4.5, 2.5), item="dock")]})
        west_dock = max(ww.units)
        for _ in range(8):
            ww.step()
            audit(ww)
        self.assertGreater(ww.units[west_dock].builders_needed, 0)
        self.assertEqual(_independent_bfs_oracle(ww, 1, ww.units[ship_w], "food"), (False, set()))
        self.assertEqual(_deliveries(ww, ship_w), [])

        for _ in range(280):
            ww.step()
            audit(ww)
            self.assertTrue(ww.grid.allows(ww.units[ship_w].pos, "water"))
            if _deliveries(ww, ship_w):
                break
        else:
            self.fail("west-bay fishing_ship did not deliver after local dock completed")

        self.assertEqual(ww.units[west_dock].builders_needed, 0)
        self.assertEqual(_independent_bfs_oracle(ww, 1, ww.units[ship_w], "food"), (True, {west_dock}))
        self.assertEqual(
            [(e["target"], e["resource"], e["amount"]) for e in _deliveries(ww, ship_w)],
            [(west_dock, "food", 5)],
        )
        acct_w = accounting_summarize(ww)
        self.assertTrue(acct_w["reconciliation"]["ok"], acct_w["reconciliation"]["errors"])
        self.assertEqual(acct_w["players"]["1"]["idle_and_stuck"]["end_stranded_gatherers"], 0)
        self.assertEqual(acct_w["players"]["1"]["idle_and_stuck"]["end_blocked_units"], 0)

    def test_real_orders_gather_return_slits_diagonals_shallows_and_edge_depots(self):
        """Standard Rules.load() real gather Orders across 1-tile slits, in-sight walls,
        shallow crossings, near-corner diagonal step-down, and map-corner depots."""
        # 1) Land 1-tile slit plugged by in-sight enemy wall vs reopened via shallow '=' tile.
        slit_rows = [
            ".....~........",
            ".....~........",
            ".....~........",
            "..............",  # y=3: 1-tile land slit at (5,3)
            ".....~........",
            ".....~........",
            ".....~........",
            ".....~........",
        ]
        # Case A: wall plugs (5,3) -> unreachable by 4-neighbor BFS -> blocked=1, stranded=1.
        w_plug = World(Grid(slit_rows), [Slot(1, age=3), Slot(2, age=3)], rules=STD, hz=4, limit_s=240, trace=True)
        w_plug.spawn(1, "lumber_camp", (9.0, 4.0))
        w_plug.spawn(2, "wall", (5.5, 3.5))
        v_plug = w_plug.spawn(1, "villager", (3.5, 3.5))
        t_plug = w_plug.resource("wood", (3.5, 3.5), 4)
        _issue_ok(self, w_plug, {1: [Order(v_plug, "gather", w_plug.resource_handle(1, t_plug))]})
        _verify_gather_and_return_against_oracle(
            self, w_plug, v_plug, "wood", expected_reachable=False, label="std_land_slit_plugged"
        )

        # Case B: shallow '=' bridge punched at (5,6) while (5,3) remains walled -> reachable via shallows!
        shallow_slit = list(slit_rows)
        shallow_slit[6] = ".....=........"
        w_sh = World(Grid(shallow_slit), [Slot(1, age=3), Slot(2, age=3)], rules=STD, hz=4, limit_s=240, trace=True)
        camp_sh = w_sh.spawn(1, "lumber_camp", (9.0, 4.0))
        w_sh.spawn(2, "wall", (5.5, 3.5))
        v_sh = w_sh.spawn(1, "villager", (3.5, 3.5))
        t_sh = w_sh.resource("wood", (3.5, 3.5), 4)
        _issue_ok(self, w_sh, {1: [Order(v_sh, "gather", w_sh.resource_handle(1, t_sh))]})
        _, _, dels_sh = _verify_gather_and_return_against_oracle(
            self, w_sh, v_sh, "wood", expected_reachable=True, label="std_land_slit_shallow_bypass"
        )
        self.assertEqual(dels_sh[0]["target"], camp_sh)

        # 2) Water 1-tile slit plugged by in-sight enemy dock vs open shallow bypass (Rules.load() fishing_ship).
        # 3x3 dock footprint at (5.5, 3.5) plugs y=2..4; only y=6 has a shallow '=' channel in Case B.
        water_rows = [
            "~~~~~.~~~~~~~~",
            "~~~~~.~~~~~~~~",
            "~~~~~~~~~~~~~~",
            "~~~~~~~~~~~~~~",
            "~~~~~~~~~~~~~~",
            "~~~~~.~~~~~~~~",
            "~~~~~.~~~~~~~~",
            "~~~~~.~~~~~~~~",
            "~~~~~.~~~~~~~~",
        ]
        w_wplug = World(Grid(water_rows), [Slot(1, age=3), Slot(2, age=3)], rules=STD, hz=4, limit_s=240, trace=True)
        w_wplug.spawn(1, "dock", (10.5, 4.5))
        w_wplug.spawn(2, "dock", (5.5, 3.5))  # plugs x=4..6, y=2..4 across the entire water strait
        ship_p = w_wplug.spawn(1, "fishing_ship", (2.5, 3.5))
        fish_p = w_wplug.resource("food", (2.5, 3.5), 5, medium="water")
        _issue_ok(self, w_wplug, {1: [Order(ship_p, "gather", w_wplug.resource_handle(1, fish_p))]})
        _verify_gather_and_return_against_oracle(
            self, w_wplug, ship_p, "food", expected_reachable=False, label="std_water_strait_dock_plugged"
        )

        water_shallow = list(water_rows)
        water_shallow[7] = "~~~~~===~~~~~~"
        w_wsh = World(Grid(water_shallow), [Slot(1, age=3), Slot(2, age=3)], rules=STD, hz=4, limit_s=240, trace=True)
        dock_sh = w_wsh.spawn(1, "dock", (10.5, 4.5))
        w_wsh.spawn(2, "dock", (5.5, 3.5))
        ship_s = w_wsh.spawn(1, "fishing_ship", (2.5, 3.5))
        fish_s = w_wsh.resource("food", (2.5, 3.5), 5, medium="water")
        _issue_ok(self, w_wsh, {1: [Order(ship_s, "gather", w_wsh.resource_handle(1, fish_s))]})
        _, _, dels_ws = _verify_gather_and_return_against_oracle(
            self, w_wsh, ship_s, "food", expected_reachable=True, label="std_water_strait_shallow_bypass"
        )
        self.assertEqual(dels_ws[0]["target"], dock_sh)

        # 3) Near-corner diagonal immediate range (separation <= 0.85) with one corner neighbor blocked:
        # must NOT deliver diagonally from (3,3), must step into open cardinal berth (3,4) and deliver.
        for medium, base, blk, dk, uk, rk in (
            ("land", ".", "#", "depot2", "worker", "wood"),
            ("water", "~", ".", "dock2", "boat", "food"),
        ):
            with self.subTest(diag_step=medium):
                chars = [[base] * 9 for _ in range(9)]
                chars[3][4] = blk  # blocks N-west berth (4,3), leaves W-north berth (3,4) open
                w = World(Grid(["".join(r) for r in chars]), [Slot(1, age=3)], rules=SYN, hz=4, limit_s=120, trace=True)
                dep = w.spawn(1, dk, (5.0, 5.0))  # footprint x={4,5}, y={4,5}
                u = w.spawn(1, uk, (3.85, 3.85))  # cell (3,3), separation <= 0.85 across corner
                n = w.resource(rk, (3.85, 3.85), 4, medium=medium)
                _issue_ok(self, w, {1: [Order(u, "gather", w.resource_handle(1, n))]})
                delivery_from_cell = None
                for _ in range(40):
                    before_cell = (floor(w.units[u].x), floor(w.units[u].y))
                    w.step()
                    audit(w)
                    if _deliveries(w, u):
                        delivery_from_cell = before_cell
                        break
                self.assertEqual(delivery_from_cell, (3, 4))
                self.assertEqual(_deliveries(w, u)[0]["target"], dep)
                self.assertEqual(w.counts["blocked"], 0)
                self.assertEqual(accounting_summarize(w)["players"]["1"]["idle_and_stuck"]["end_stranded_gatherers"], 0)

        # 4) Map-corner depots (left=0, top=0 and right=W, bottom=H): open vs sealed exposed sides.
        for medium, base, blk, dk, uk, rk in (
            ("land", ".", "~", "depot2", "worker", "wood"),
            ("water", "~", ".", "dock2", "boat", "food"),
        ):
            for sealed in (False, True):
                with self.subTest(corner_depot=medium, sealed=sealed):
                    chars = [[base] * 8 for _ in range(8)]
                    if sealed:
                        chars[2][0] = chars[2][1] = chars[0][2] = chars[1][2] = blk
                    w = World(Grid(["".join(r) for r in chars]), [Slot(1, age=3)], rules=SYN, hz=4, limit_s=120, trace=True)
                    w.spawn(1, dk, (1.0, 1.0))  # corner footprint x={0,1}, y={0,1}
                    u = w.spawn(1, uk, (2.15, 2.15))  # diagonal corner outside (1,1)
                    n = w.resource(rk, (2.15, 2.15), 4, medium=medium)
                    _issue_ok(self, w, {1: [Order(u, "gather", w.resource_handle(1, n))]})
                    _verify_gather_and_return_against_oracle(
                        self, w, u, rk, expected_reachable=not sealed, label=f"corner_{medium}_{sealed}"
                    )

    def test_four_way_split_berth_groups_and_three_depot_detour_selection(self):
        """Stresses 4-way disconnected berth rings around one depot and 3-depot selection
        combining an unreachable closer depot, a long-detour middle depot, and a short-route far depot."""
        # Part A: 4 diagonal corner blockers split depot (5,5) into 4 disconnected berth groups (N/E/S/W).
        # W/N/S pockets are sealed off; only the far E berths (6,4..5) are 4-neighbor reachable via top/east corridor.
        for medium, base, blk, dk, uk, rk in (
            ("land", ".", "#", "depot2", "worker", "wood"),
            ("water", "~", ".", "dock2", "boat", "food"),
        ):
            with self.subTest(four_berth_groups=medium):
                g = [[base] * 11 for _ in range(11)]
                for cx, cy in ((3, 3), (6, 3), (3, 6), (6, 6)):
                    g[cy][cx] = blk
                for y in range(2, 9):
                    g[y][2] = blk
                for x in range(2, 7):
                    g[2][x] = blk
                    g[8][x] = blk
                g[7][3] = g[7][6] = blk
                w = World(Grid(["".join(r) for r in g]), [Slot(1, age=3)], rules=SYN, hz=4, limit_s=200, trace=True)
                dep = w.spawn(1, dk, (5.0, 5.0))
                u = w.spawn(1, uk, (1.5, 5.5))
                n = w.resource(rk, (1.5, 5.5), 4, medium=medium)
                _issue_ok(self, w, {1: [Order(u, "gather", w.resource_handle(1, n))]})
                _, reachable, dels = _verify_gather_and_return_against_oracle(
                    self, w, u, rk, expected_reachable=True, label=f"four_groups_{medium}"
                )
                self.assertEqual(reachable, {dep})
                self.assertEqual(dels[0]["target"], dep)

        # Part B: 3 depots simultaneously (both land & water):
        # - depot_unreach: Euclidean closest (east across sealed 1-tile wall at x=9),
        # - depot_detour: Euclidean middle (north inside a deep U-bend),
        # - depot_fast: Euclidean farthest among the three, reachable via short direct/shallow path!
        for medium, base, blk, dk, uk, rk in (
            ("land", ".", "~", "depot2", "worker", "wood"),
            ("water", "~", ".", "dock2", "boat", "food"),
        ):
            with self.subTest(three_depot_choice=medium):
                # 14x10 map:
                # x=9 is a full vertical barrier -> isolates depot_unreach at (11, 5) (dist 3.5 from worker at (7.5, 5.5)).
                # y=3, x=2..8 is a horizontal wall forcing a long west detour to depot_detour at (7, 1) (dist 4.5).
                # depot_fast at (2, 6) is reachable straight across shallow '=' at x=4..5 (dist ~5.5 vs detour ~14).
                g = [[base] * 14 for _ in range(10)]
                for y in range(10):
                    g[y][9] = blk
                for x in range(2, 9):
                    g[3][x] = blk
                for y in range(4, 9):
                    g[y][5] = "="
                w = World(Grid(["".join(r) for r in g]), [Slot(1, age=3)], rules=SYN, hz=4, limit_s=200, trace=True)
                d_unreach = w.spawn(1, dk, (11.0, 5.0))
                d_detour = w.spawn(1, dk, (7.0, 1.0))
                d_fast = w.spawn(1, dk, (2.0, 6.0))
                u = w.spawn(1, uk, (7.5, 5.5))
                n = w.resource(rk, (7.5, 5.5), 4, medium=medium)
                _issue_ok(self, w, {1: [Order(u, "gather", w.resource_handle(1, n))]})
                _, reachable, dels = _verify_gather_and_return_against_oracle(
                    self, w, u, rk, expected_reachable=True, label=f"three_depot_{medium}"
                )
                self.assertEqual(reachable, {d_detour, d_fast})
                self.assertNotIn(d_unreach, reachable)
                self.assertEqual(dels[0]["target"], d_fast)

    def test_mid_return_route_mutation_and_recovery_wall_gate_and_tree(self):
        """Mid-return sealing of a 1-tile slit redirects to a backup depot or blocks cleanly,
        and removing the blocking wall / unlocking a sole-berth gate / clearing a slit tree recovers."""
        # 1) Mid-return in-sight wall plugs sole 1-tile slit -> redirects to backup depot (land & water).
        for medium, base, blk, dk, wk, uk, rk in (
            ("land", ".", "~", "depot2", "wall", "worker", "wood"),
            ("water", "~", ".", "dock2", "sea_wall", "boat", "food"),
        ):
            with self.subTest(mid_seal_reroute=medium):
                rows = [base * 6 + blk + base * 7] * 4 + [base * 14] + [base * 6 + blk + base * 7] * 4
                w = World(Grid(rows), [Slot(1, age=3), Slot(2, age=3)], rules=SYN, hz=4, limit_s=200, trace=True)
                east_dep = w.spawn(1, dk, (10.0, 4.0))
                west_dep = w.spawn(1, dk, (1.0, 7.0))
                u = w.spawn(1, uk, (4.5, 4.5))
                n = w.resource(rk, (4.5, 4.5), 4, medium=medium)
                _issue_ok(self, w, {1: [Order(u, "gather", w.resource_handle(1, n))]})
                for _ in range(20):
                    w.step()
                    audit(w)
                    if w.units[u].returning:
                        break
                self.assertTrue(w.units[u].returning)
                # Take 1 step east toward east_dep, then enemy seals the slit at (6.5, 4.5) in sight!
                w.step()
                audit(w)
                self.assertLess(w.units[u].x, 6.0)
                w.spawn(2, wk, (6.5, 4.5))

                oracle_ok, reachable = _independent_bfs_oracle(w, 1, w.units[u], rk)
                self.assertTrue(oracle_ok)
                self.assertEqual(reachable, {west_dep})
                self.assertNotIn(east_dep, reachable)
                self.assertEqual(accounting_summarize(w)["players"]["1"]["idle_and_stuck"]["end_stranded_gatherers"], 0)

                for _ in range(120):
                    w.step()
                    audit(w)
                    self.assertTrue(w.grid.allows(w.units[u].pos, medium))
                    if _deliveries(w, u):
                        break
                self.assertEqual([(e["target"], e["amount"]) for e in _deliveries(w, u)], [(west_dep, 4)])
                self.assertEqual(w.counts["blocked"], 0)

        # 2) Mid-return in-sight wall plugs sole slit with NO backup -> blocked=1, stranded=1;
        # destroying the wall reopens path and recovers cleanly (land & water).
        for medium, base, blk, dk, wk, uk, rk in (
            ("land", ".", "~", "depot2", "wall", "worker", "wood"),
            ("water", "~", ".", "dock2", "sea_wall", "boat", "food"),
        ):
            with self.subTest(mid_seal_then_recover=medium):
                rows = [base * 6 + blk + base * 7] * 4 + [base * 14] + [base * 6 + blk + base * 7] * 4
                w = World(Grid(rows), [Slot(1, age=3), Slot(2, age=3)], rules=SYN, hz=4, limit_s=200, trace=True)
                east_dep = w.spawn(1, dk, (10.0, 4.0))
                u = w.spawn(1, uk, (3.5, 4.5))
                n = w.resource(rk, (3.5, 4.5), 4, medium=medium)
                _issue_ok(self, w, {1: [Order(u, "gather", w.resource_handle(1, n))]})
                for _ in range(20):
                    w.step()
                    audit(w)
                    if w.units[u].returning:
                        break
                w.step()
                plug = w.spawn(2, wk, (6.5, 4.5))

                for _ in range(12):
                    w.step()
                    audit(w)
                oracle_blocked, _ = _independent_bfs_oracle(w, 1, w.units[u], rk)
                self.assertFalse(oracle_blocked)
                self.assertEqual(w.counts["delivery"], 0)
                self.assertEqual(w.counts["blocked"], 1)
                acct_mid = accounting_summarize(w)
                self.assertEqual(acct_mid["players"]["1"]["idle_and_stuck"]["end_stranded_gatherer_ids"], [u])
                self.assertEqual(acct_mid["players"]["1"]["idle_and_stuck"]["end_blocked_units"], 1)

                # Destroy the blocking wall -> oracle flips reachable, worker moves through slit & delivers!
                w.kill(w.units[plug], 0, "combat")
                oracle_open, rdep = _independent_bfs_oracle(w, 1, w.units[u], rk)
                self.assertTrue(oracle_open)
                self.assertEqual(rdep, {east_dep})
                for _ in range(100):
                    w.step()
                    audit(w)
                    self.assertTrue(w.grid.allows(w.units[u].pos, medium))
                    if _deliveries(w, u):
                        break
                self.assertEqual([(e["target"], e["amount"]) for e in _deliveries(w, u)], [(east_dep, 4)])
                acct_end = accounting_summarize(w)
                self.assertTrue(acct_end["reconciliation"]["ok"], acct_end["reconciliation"]["errors"])
                self.assertEqual(acct_end["players"]["1"]["idle_and_stuck"]["end_stranded_gatherers"], 0)
                self.assertEqual(acct_end["players"]["1"]["idle_and_stuck"]["end_blocked_units"], 0)

        # 3) Ally gate sitting directly on the SOLE berth of a land depot (relations system):
        # locked/disallowed -> oracle unreachable (blocked=1, stranded=1); gate_allow -> worker delivers!
        gate_rows = [
            "##########",
            "#....#####",
            "#.......##",  # (5,2) is the sole berth of lumber_camp at (7,3) -> x={6,7}, y={2,3}
            "#....#..##",
            "#....#####",
            "##########",
        ]
        w_g = World(
            Grid(gate_rows),
            [Slot(1, team=1, age=3), Slot(2, team=1, age=3)],
            rules=STD,
            hz=4,
            limit_s=180,
            trace=True,
            systems={"relations": {"gates": ["wall"]}},
        )
        camp_g = w_g.spawn(1, "lumber_camp", (7.0, 3.0))
        gate = w_g.spawn(2, "wall", (5.5, 2.5))
        vg = w_g.spawn(1, "villager", (2.5, 2.5))
        tg = w_g.resource("wood", (2.5, 2.5), 4)
        _issue_ok(self, w_g, {1: [Order(vg, "gather", w_g.resource_handle(1, tg))]})
        for _ in range(100):
            w_g.step()
            audit(w_g)
            if w_g.units[vg].returning and w_g.counts["blocked"] >= 1:
                break
        self.assertFalse(_independent_bfs_oracle(w_g, 1, w_g.units[vg], "wood")[0])
        self.assertEqual(w_g.counts["delivery"], 0)
        self.assertEqual(accounting_summarize(w_g)["players"]["1"]["idle_and_stuck"]["end_stranded_gatherer_ids"], [vg])

        _issue_ok(self, w_g, {2: [Order(gate, "gate_allow", 1)]})
        w_g.step()
        self.assertEqual(_independent_bfs_oracle(w_g, 1, w_g.units[vg], "wood"), (True, {camp_g}))
        for _ in range(100):
            w_g.step()
            audit(w_g)
            if _deliveries(w_g, vg):
                break
        self.assertEqual([(e["target"], e["amount"]) for e in _deliveries(w_g, vg)], [(camp_g, 4)])
        self.assertEqual(accounting_summarize(w_g)["players"]["1"]["idle_and_stuck"]["end_stranded_gatherers"], 0)

        # 4) Blocking tree sealing a 1-tile slit in sight: waiting villager recovers when cleared by ally/second worker.
        tree_rows = ["....#......"] * 3 + ["..........."] + ["....#......"] * 3
        w_t = World(Grid(tree_rows), [Slot(1, age=3)], rules=STD, hz=4, limit_s=240, trace=True)
        camp_t = w_t.spawn(1, "lumber_camp", (8.0, 3.0))
        door_tree = w_t.resource("wood", (4.5, 3.5), 1, blocks=True)
        carrier = w_t.spawn(1, "villager", (1.5, 3.5))
        cutter = w_t.spawn(1, "villager", (3.5, 3.5))
        west_tree = w_t.resource("wood", (1.5, 2.5), 4)
        _issue_ok(self, w_t, {1: [Order(carrier, "gather", w_t.resource_handle(1, west_tree))]})
        for _ in range(100):
            w_t.step()
            audit(w_t)
            if w_t.units[carrier].returning and w_t.counts["blocked"] >= 1:
                break
        self.assertFalse(_independent_bfs_oracle(w_t, 1, w_t.units[carrier], "wood")[0])
        self.assertEqual(w_t.counts["delivery"], 0)
        self.assertEqual(accounting_summarize(w_t)["players"]["1"]["idle_and_stuck"]["end_stranded_gatherer_ids"], [carrier])

        _issue_ok(self, w_t, {1: [Order(cutter, "gather", w_t.resource_handle(1, door_tree))]})
        for _ in range(160):
            w_t.step()
            audit(w_t)
            if _deliveries(w_t, carrier):
                break
        self.assertEqual(w_t.counts["tree_cleared"], 1)
        self.assertEqual([(e["target"], e["amount"]) for e in _deliveries(w_t, carrier)], [(camp_t, 4)])
        self.assertEqual(accounting_summarize(w_t)["players"]["1"]["idle_and_stuck"]["end_stranded_gatherers"], 0)

    def test_compact_fixed_seed_oracle_matrix_and_mirror_symmetry(self):
        """Compact, deterministic multi-seed layout check (synthetic + Rules.load(),
        land + water, mixed footprints, slits, diagonals, in-sight walls, shallows)
        plus horizontal mirror symmetry."""
        modes = ("slit_wall", "diagonal_checkers", "shallows_mix", "multi_island")
        tested_syn = 0
        counts_syn = {"land_reach": 0, "land_unreach": 0, "water_reach": 0, "water_unreach": 0}

        for seed in (20261220, 20261221):
            rng = random.Random(seed)
            for medium in ("land", "water"):
                base = "." if medium == "land" else "~"
                blk = ("~", "#") if medium == "land" else (".", "#")
                dkinds = ("depot1", "depot2", "depot3", "depot4") if medium == "land" else ("dock1", "dock2", "dock3")
                wkind = "wall" if medium == "land" else "sea_wall"
                ukind = "worker" if medium == "land" else "boat"
                rkind = "wood" if medium == "land" else "food"

                per_medium_done = 0
                attempt = 0
                while per_medium_done < 6:
                    attempt += 1
                    mode = modes[(attempt - 1) % len(modes)]
                    W, H = 12, 8
                    g = [[base] * W for _ in range(H)]
                    if mode == "slit_wall":
                        bx = rng.randint(4, 7)
                        ch = rng.choice(blk)
                        for y in range(H):
                            g[y][bx] = ch
                        if attempt % 2 == 0:
                            g[rng.randrange(H)][bx] = rng.choice((base, "="))
                    elif mode == "diagonal_checkers":
                        for y in range(H):
                            for x in range(W):
                                if (x + y) % 2 == 0 and rng.random() < 0.6:
                                    g[y][x] = rng.choice(blk)
                                elif rng.random() < 0.15:
                                    g[y][x] = "="
                    elif mode == "shallows_mix":
                        for y in range(H):
                            for x in range(W):
                                r = rng.random()
                                if r < 0.30:
                                    g[y][x] = rng.choice(blk)
                                elif r < 0.55:
                                    g[y][x] = "="
                    else:  # multi_island
                        for y in range(H):
                            g[y][4] = rng.choice(blk)
                            g[y][8] = rng.choice(blk)
                        if rng.random() < 0.5:
                            g[rng.randrange(H)][4] = "="
                        if rng.random() < 0.5:
                            g[rng.randrange(H)][8] = base

                    w = World(Grid(["".join(r) for r in g]), [Slot(1, age=3), Slot(2, age=3)], rules=SYN, hz=4, limit_s=180, trace=True)
                    occ: set[tuple[int, int]] = set()

                    def place(pid, kind):
                        fp = w.players[pid].types[kind].footprint
                        cands = [
                            (x + fp / 2, y + fp / 2)
                            for y in range(0, H - fp + 1)
                            for x in range(0, W - fp + 1)
                            if all(
                                w.grid.buildable(tx, ty, w.players[pid].types[kind].medium) and (tx, ty) not in occ
                                for tx, ty in w.grid.footprint((x + fp / 2, y + fp / 2), fp)
                            )
                        ]
                        if not cands:
                            return None
                        pt = rng.choice(cands)
                        uid = w.spawn(pid, kind, pt)
                        occ.update(w.grid.footprint(pt, fp))
                        return uid

                    depots = [d for d in (place(1, rng.choice(dkinds)) for _ in range(2)) if d]
                    if not depots:
                        continue
                    for _ in range(rng.randint(1, 4)):
                        place(rng.choice((1, 2)), wkind)
                    opens = [(x, y) for y in range(H) for x in range(W) if w.grid.open(x, y, medium) and (x, y) not in occ]
                    if not opens:
                        continue
                    wx, wy = rng.choice(opens)
                    u = w.spawn(1, ukind, (wx + 0.5, wy + 0.5))
                    n = w.resource(rkind, (wx + 0.5, wy + 0.5), 4, medium=medium)
                    _issue_ok(self, w, {1: [Order(u, "gather", w.resource_handle(1, n))]})

                    ok, _, _ = _verify_gather_and_return_against_oracle(
                        self, w, u, rkind, label=f"matrix_{seed}_{medium}_{mode}_{attempt}"
                    )
                    counts_syn[f"{medium}_{'reach' if ok else 'unreach'}"] += 1
                    per_medium_done += 1
                    tested_syn += 1

        self.assertEqual(tested_syn, 24)
        self.assertTrue(all(v > 0 for v in counts_syn.values()), counts_syn)

        # Bounded fixed-seed screen on public Rules.load() (seed=20261222: 4 land + 4 water).
        rng_std = random.Random(20261222)
        tested_std = 0
        counts_std = {"land_reach": 0, "land_unreach": 0, "water_reach": 0, "water_unreach": 0}
        for medium in ("land", "water"):
            base = "." if medium == "land" else "~"
            blk = "~" if medium == "land" else "."
            ukind = "villager" if medium == "land" else "fishing_ship"
            rkind = "wood" if medium == "land" else "food"
            dkinds = ("lumber_camp", "town_center") if medium == "land" else ("dock",)
            amount = 4 if medium == "land" else 5
            for idx in range(4):
                W, H = 14, 9
                g = [[base] * W for _ in range(H)]
                bx = rng_std.randint(5, 7)
                for y in range(H):
                    g[y][bx] = blk
                # Guarantee both reachable (via shallow '=' or open gap) and sealed cross-island layouts.
                if idx % 2 == 0:
                    g[rng_std.randint(1, H - 2)][bx] = "=" if idx == 0 else base
                w = World(Grid(["".join(r) for r in g]), [Slot(1, age=3), Slot(2, age=3)], rules=STD, hz=4, limit_s=240, trace=True)
                dk = dkinds[idx % len(dkinds)]
                fp = w.players[1].types[dk].footprint
                dx = bx + 1 + rng_std.randint(1, W - bx - 1 - fp)
                dy = rng_std.randint(1, H - 1 - fp)
                w.spawn(1, dk, (dx + fp / 2, dy + fp / 2))
                if medium == "land" and idx == 1:
                    # Plug an extra wall on the west side without touching worker tile.
                    w.spawn(2, "wall", (bx - 0.5, 4.5))
                wx = rng_std.randint(1, bx - 2)
                wy = rng_std.randint(1, H - 2)
                u = w.spawn(1, ukind, (wx + 0.5, wy + 0.5))
                n = w.resource(rkind, (wx + 0.5, wy + 0.5), amount, medium=medium)
                _issue_ok(self, w, {1: [Order(u, "gather", w.resource_handle(1, n))]})
                ok, _, _ = _verify_gather_and_return_against_oracle(
                    self, w, u, rkind, gather_limit=180, return_limit=240,
                    expected_reachable=(idx % 2 == 0),
                    label=f"std_matrix_{medium}_{idx}",
                )
                counts_std[f"{medium}_{'reach' if ok else 'unreach'}"] += 1
                tested_std += 1

        self.assertEqual(tested_std, 8)
        self.assertEqual(counts_std, {"land_reach": 2, "land_unreach": 2, "water_reach": 2, "water_unreach": 2})

        # Horizontal mirror symmetry across 8 compact land + water slit/shallow layouts (facing=1 vs facing=-1).
        for k in range(8):
            medium = "land" if k % 2 == 0 else "water"
            base = "." if medium == "land" else "~"
            blk = "~" if medium == "land" else "."
            dk = "depot2" if medium == "land" else "dock2"
            uk = "worker" if medium == "land" else "boat"
            rk = "wood" if medium == "land" else "food"
            W, H = 12, 8
            g = [[base] * W for _ in range(H)]
            for y in range(H):
                g[y][6] = blk
            if k % 4 != 0:
                g[(k * 2 + 1) % H][6] = "=" if k % 2 == 0 else base
            base_rows = ["".join(r) for r in g]
            traces = []
            for sign in (1, -1):
                rows_s = base_rows if sign == 1 else [r[::-1] for r in base_rows]
                mx = (lambda x: x) if sign == 1 else (lambda x: W - x)
                ws = World(Grid(rows_s), [Slot(1, age=3, facing=sign)], rules=SYN, hz=4, limit_s=150, trace=True)
                ws.spawn(1, dk, (mx(10.0), 4.0))
                if k % 4 >= 2:
                    ws.spawn(1, dk, (mx(1.0), 6.0))
                u = ws.spawn(1, uk, (mx(4.5), 3.5))
                n = ws.resource(rk, (mx(4.5), 3.5), 4, medium=medium)
                _issue_ok(self, ws, {1: [Order(u, "gather", ws.resource_handle(1, n))]})
                hist = []
                for _ in range(90):
                    ws.step()
                    audit(ws)
                    hist.append((round(mx(ws.units[u].x), 6), round(ws.units[u].y, 6)))
                dels = _deliveries(ws, u)
                acct = accounting_summarize(ws)
                traces.append((
                    hist,
                    [(d["tick"], round(mx(ws.units[d["target"]].x), 6), ws.units[d["target"]].y) for d in dels],
                    ws.counts["blocked"],
                    acct["players"]["1"]["idle_and_stuck"]["end_stranded_gatherers"],
                ))
            self.assertEqual(traces[0], traces[1], f"mirror mismatch on case {k} ({medium})")


if __name__ == "__main__":
    unittest.main()
