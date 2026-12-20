"""Regression tests for reachable land dropoff selection and local barrier checks.

Covers cross-island unreachable depot avoidance, narrow water/cliff canals,
diagonal corner pinches, shallow-water detours, cargo preservation with retry
after building a local depot, fog-of-war isolation, open-land fast path & route
caching, horizontal mirror symmetry, and concurrent water-delivery non-regression.
"""
from __future__ import annotations

from math import floor
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.accounting import summarize as accounting_summarize
from sim.crossings import summarize as crossings_summarize
from sim.economy import audit
from sim.rules import RESOURCES, Spec

STD = Rules.load()


def _issue_ok(tc: unittest.TestCase, w: World, intents: dict[int, list[Order]]) -> None:
    replies = w.issue(intents)
    tc.assertFalse([r for r in replies if r[2]], replies)


def _deliveries(w: World, actor: int | None = None) -> list[dict]:
    return [
        ev
        for ev in w.events
        if ev["event"] == "delivery" and (actor is None or ev["actor"] == actor)
    ]


def _step_checked(
    tc: unittest.TestCase,
    w: World,
    ticks: int,
    *,
    land_ids: tuple[int, ...] = (),
    water_ids: tuple[int, ...] = (),
) -> None:
    for _ in range(ticks):
        w.step()
        audit(w)
        for uid in land_ids:
            if uid in w.units and not w.units[uid].inside:
                tc.assertTrue(w.grid.allows(w.units[uid].pos, "land"))
        for uid in water_ids:
            if uid in w.units and not w.units[uid].inside:
                tc.assertTrue(w.grid.allows(w.units[uid].pos, "water"))


def _assert_conserved(tc: unittest.TestCase, w: World, initial_nodes: dict[int, int]) -> dict:
    audit(w)
    acct = accounting_summarize(w)
    tc.assertTrue(acct["reconciliation"]["ok"], acct["reconciliation"]["errors"])
    for idx, res in enumerate(RESOURCES):
        start_amt = sum(amt for nid, amt in initial_nodes.items() if w.nodes[nid].kind == res)
        rem_amt = sum(w.nodes[nid].amount for nid in initial_nodes if w.nodes[nid].kind == res)
        collected = sum(p.totals.get("collected", (0, 0, 0, 0))[idx] for p in w.players.values())
        delivered = sum(p.totals.get("delivered", (0, 0, 0, 0))[idx] for p in w.players.values())
        lost = sum(p.totals.get("lost", (0, 0, 0, 0))[idx] for p in w.players.values())
        held = sum(u.cargo for u in w.units.values() if u.cargo_kind == res)
        tc.assertEqual(start_amt, rem_amt + collected)
        tc.assertEqual(collected, delivered + held + lost)
    return acct


class GroundDeliveryTests(unittest.TestCase):
    def test_defect1_cross_island_skips_closer_unreachable_depot_and_redirects_on_loss(self):
        # Exact Defect 1 layout: west x=0..9, strait x=10..13, east x=14..27.
        rows = ["." * 10 + "~" * 4 + "." * 14] * 10 + ["~" * 28] * 4
        w = World(Grid(rows), [Slot(1, age=3)], rules=STD, hz=4, limit_s=300, trace=True)
        w.spawn(1, "town_center", (7, 5))          # closer to east shore across water, unreachable
        east_tc = w.spawn(1, "town_center", (25, 5))
        ship = w.spawn(1, "transport", (10.5, 5.5))
        v = w.spawn(1, "villager", (9.5, 4.5))
        wt = w.resource("wood", (9.5, 3.5), 30)
        eg = w.resource("gold", (15.5, 6.5), 30)
        initial = {wt: 30, eg: 30}

        _issue_ok(self, w, {1: [Order(v, "gather", w.resource_handle(1, wt))]})
        while w.units[v].cargo < 4:
            w.step()
        _issue_ok(self, w, {1: [Order(v, "board", ship)]})
        while w.units[v].inside != ship:
            w.step()
        _issue_ok(self, w, {1: [Order(ship, "move", point=(13.5, 5.5))]})
        while w.units[ship].order.verb != "idle":
            w.step()
        _issue_ok(self, w, {1: [Order(ship, "unload", point=(14.5, 5.5))]})
        w.step()
        self.assertEqual(w.units[v].inside, 0)

        # Switching to east gold must skip the closer unreachable west TC and deliver to east_tc.
        _issue_ok(self, w, {1: [Order(v, "gather", w.resource_handle(1, eg))]})
        for _ in range(260):
            w.step()
            audit(w)
            if w.players[1].totals.get("delivered", [0] * 4)[2] >= 10:
                break
        else:
            self.fail("villager did not deliver wood and gold to east_tc")

        dels = _deliveries(w, v)
        self.assertEqual([(e["target"], e["resource"], e["amount"]) for e in dels], [
            (east_tc, "wood", 4),
            (east_tc, "gold", 10),
        ])
        self.assertEqual(w.counts["blocked"], 0)
        self.assertEqual(w.players[1].stock, [0, 4, 10, 0])
        _assert_conserved(self, w, initial)
        self.assertEqual(crossings_summarize(w)["seats"]["1"]["cross_island"], 1)

        # Mid-return redirect: nearby reachable camp destroyed -> skip unreachable west depot,
        # redirect to farther surviving east TC.
        w2 = World(Grid(rows), [Slot(1, age=3)], rules=STD, hz=4, limit_s=200, trace=True)
        w2.spawn(1, "lumber_camp", (9, 5))          # unreachable across strait, closer to (14.5, 5)
        near_camp = w2.spawn(1, "lumber_camp", (18, 8))
        far_tc = w2.spawn(1, "town_center", (25, 5))
        v2 = w2.spawn(1, "villager", (15.5, 5.0))
        t2 = w2.resource("wood", (14.5, 5.0), 10)
        _issue_ok(self, w2, {1: [Order(v2, "gather", w2.resource_handle(1, t2))]})
        for _ in range(140):
            w2.step()
            audit(w2)
            if w2.units[v2].returning:
                break
        self.assertTrue(w2.units[v2].returning)
        self.assertEqual(w2.units[v2].cargo, 10)
        w2.kill(w2.units[near_camp], 0)
        _step_checked(self, w2, 80, land_ids=(v2,))
        self.assertEqual([(e["target"], e["amount"]) for e in _deliveries(w2, v2)], [(far_tc, 10)])
        self.assertEqual(w2.counts["blocked"], 0)
        _assert_conserved(self, w2, {t2: 10})

    def test_defect2_narrow_canal_cliff_diagonal_pinch_and_shallows_detour(self):
        # 1) Exact Defect 2 narrow 1-tile water canal blocks delivery and preserves cargo.
        for label, barrier in (("water_canal", "~"), ("cliff_wall", "#")):
            with self.subTest(barrier=label):
                w = World(Grid(["." * 6 + barrier + "." * 8] * 8), [Slot(1, age=3)], rules=STD, hz=4, trace=True)
                w.spawn(1, "lumber_camp", (8, 4))
                v = w.spawn(1, "villager", (5.5, 4.0))
                tree = w.resource("wood", (4.5, 4.0), 10)
                _issue_ok(self, w, {1: [Order(v, "gather", w.resource_handle(1, tree))]})
                _step_checked(self, w, 130, land_ids=(v,))
                self.assertEqual(w.counts["delivery"], 0)
                self.assertEqual(w.players[1].stock, [0, 0, 0, 0])
                self.assertEqual(w.units[v].cargo, 10)
                self.assertLess(w.units[v].x, 6.0)
                self.assertEqual(w.counts["blocked"], 1)
                _assert_conserved(self, w, {tree: 10})

        # 2) Diagonal corner pinch: all cardinal berths around camp (7,5) -> x={6,7}, y={4,5}
        # are water '~', only diagonal land cell (5,6) touches the corner. Must not deliver.
        pinch_rows = [
            "..........",
            "..........",
            "..........",
            "......~~..",
            ".....~..~.",
            ".....~..~.",
            "......~~..",
            "..........",
        ]
        w_p = World(Grid(pinch_rows), [Slot(1, age=3)], rules=STD, hz=4, trace=True)
        w_p.spawn(1, "lumber_camp", (7, 5))
        vp = w_p.spawn(1, "villager", (5.5, 6.5))
        tp = w_p.resource("wood", (5.2, 6.5), 10)
        _issue_ok(self, w_p, {1: [Order(vp, "gather", w_p.resource_handle(1, tp))]})
        _step_checked(self, w_p, 130, land_ids=(vp,))
        self.assertEqual(w_p.counts["delivery"], 0)
        self.assertEqual(w_p.units[vp].cargo, 10)
        self.assertEqual(w_p.counts["blocked"], 1)
        _assert_conserved(self, w_p, {tp: 10})

        # 3) Shallow-water '=' crossing past tip of 1-tile canal and '=' berth adjacent to camp
        # allows legal detour & delivery, strictly slower than unobstructed open land.
        shallow_rows = (
            ["......~........"] * 5
            + ["......~==......"]
            + ["......===......"]
            + ["..............."]
        )
        w_s = World(Grid(shallow_rows), [Slot(1, age=3)], rules=STD, hz=4, limit_s=200, trace=True)
        camp_s = w_s.spawn(1, "lumber_camp", (8, 4))
        vs = w_s.spawn(1, "villager", (5.5, 4.0))
        ts = w_s.resource("wood", (4.5, 4.0), 10)
        _issue_ok(self, w_s, {1: [Order(vs, "gather", w_s.resource_handle(1, ts))]})
        crossed_shallow = False
        for _ in range(220):
            w_s.step()
            audit(w_s)
            u = w_s.units[vs]
            self.assertTrue(w_s.grid.allows(u.pos, "land"))
            if w_s.grid.rows[floor(u.y)][floor(u.x)] == "=":
                crossed_shallow = True
            if u.order.verb == "idle":
                break
        else:
            self.fail("villager did not detour across shallows to deliver")
        self.assertTrue(crossed_shallow)
        dels_s = _deliveries(w_s, vs)
        self.assertEqual([(e["target"], e["amount"]) for e in dels_s], [(camp_s, 10)])
        self.assertEqual(w_s.players[1].stock[1], 10)
        _assert_conserved(self, w_s, {ts: 10})

        # Open-land control must deliver strictly faster.
        w_o = World(Grid.plain(15, 8), [Slot(1, age=3)], rules=STD, hz=4, limit_s=200, trace=True)
        w_o.spawn(1, "lumber_camp", (8, 4))
        vo = w_o.spawn(1, "villager", (5.5, 4.0))
        to = w_o.resource("wood", (4.5, 4.0), 10)
        _issue_ok(self, w_o, {1: [Order(vo, "gather", w_o.resource_handle(1, to))]})
        for _ in range(200):
            w_o.step()
            audit(w_o)
            if w_o.units[vo].order.verb == "idle":
                break
        self.assertEqual(w_o.players[1].stock[1], 10)
        self.assertGreater(dels_s[0]["tick"], _deliveries(w_o, vo)[0]["tick"])

    def test_unreachable_wait_preserves_cargo_and_retries_after_local_depot_built(self):
        rows = ["." * 6 + "~" + "." * 8] * 8
        w = World(Grid(rows), [Slot(1, age=3, stock=(0, 150, 0, 0))], rules=STD, hz=4, limit_s=300, trace=True)
        w.spawn(1, "lumber_camp", (8, 4))  # unreachable across x=6 canal
        v = w.spawn(1, "villager", (5.5, 4.0))
        builder = w.spawn(1, "villager", (2.5, 2.5))
        tree = w.resource("wood", (4.5, 4.0), 10)
        _issue_ok(self, w, {1: [Order(v, "gather", w.resource_handle(1, tree))]})

        _step_checked(self, w, 130, land_ids=(v, builder))
        self.assertEqual(w.counts["delivery"], 0)
        self.assertEqual(w.units[v].cargo, 10)
        self.assertEqual(w.counts["blocked"], 1)

        # Build a local lumber_camp on west island; foundation must not accept cargo,
        # completion must automatically unblock the waiting villager and deliver 10 wood.
        _issue_ok(self, w, {1: [Order(builder, "build", point=(2, 5), item="lumber_camp")]})
        new_camp = max(w.units)
        _step_checked(self, w, 10, land_ids=(v, builder))
        self.assertGreater(w.units[new_camp].builders_needed, 0)
        self.assertEqual(w.counts["delivery"], 0)
        self.assertEqual(w.units[v].cargo, 10)

        for _ in range(240):
            w.step()
            audit(w)
            if w.units[v].order.verb == "idle":
                break
        else:
            self.fail("waiting villager did not deliver after local lumber_camp completed")

        self.assertEqual(w.units[new_camp].builders_needed, 0)
        self.assertEqual([(e["target"], e["amount"]) for e in _deliveries(w, v)], [(new_camp, 10)])
        self.assertEqual(w.players[1].stock[1], 60)  # 150 - 100 + 10
        self.assertEqual(w.units[v].cargo, 0)
        _assert_conserved(self, w, {tree: 10})

    def test_fog_of_war_isolation_and_same_tick_physical_barrier(self):
        # Part A: Planning reads only seat-known routes (no fog-of-war leak).
        rules_fog = Rules(
            "synthetic-ground-fog",
            specs=[
                Spec("camp", hp=200, sight=3.0, medium="land", footprint=2, pop=0, group="building",
                     cost=(0, 20, 0, 0), seconds=1.0, accepts=("wood",)),
                Spec("wall", hp=150, sight=2.0, medium="land", footprint=1, pop=0, group="building",
                     cost=(0, 5, 0, 0), seconds=0.5),
                Spec("worker", hp=32, speed=2.0, sight=3.0, medium="land", radius=0.25, group="worker",
                     gathers=("wood",), capacity=6),
            ],
            rates={"food": 1.0, "wood": 2.0, "gold": 1.0, "stone": 1.0},
        )
        # 1-tile land bridge at (14, 5) separates west land from closer east camp (18, 5).
        # Farther west fallback camp is at (1, 5). Bridge starts in fog for seat 1 (sight=3).
        rows = ["..............~......."] * 5 + ["......................"] + ["..............~......."] * 5
        w_clear = World(Grid(rows), [Slot(1), Slot(2)], rules=rules_fog, hz=4, limit_s=150)
        w_block = World(Grid(rows), [Slot(1), Slot(2)], rules=rules_fog, hz=4, limit_s=150)

        for world in (w_clear, w_block):
            world.spawn(1, "camp", (18, 5))  # closer east camp across bridge
            world.spawn(1, "camp", (1, 5))   # farther west fallback camp
            u = world.spawn(1, "worker", (10.5, 5.5))
            n = world.resource("wood", (10.5, 4.7), 6)
            _issue_ok(self, world, {1: [Order(u, "gather", world.resource_handle(1, n))]})

        # Unseen enemy wall plugs the bridge ONLY in w_block.
        w_block.spawn(2, "wall", (14.5, 5.5))
        uc = next(u.id for u in w_clear.units.values() if u.kind == "worker")
        ub = next(u.id for u in w_block.units.values() if u.kind == "worker")
        west_camp_b = next(u.id for u in w_block.units.values() if u.kind == "camp" and u.x < 5.0)

        saw_wall = False
        for _ in range(60):
            if w_block.observe(1).visible:
                saw_wall = True
                break
            self.assertEqual(w_clear.observe(1), w_block.observe(1))
            self.assertEqual(w_clear.units[uc].pos, w_block.units[ub].pos)
            w_clear.step()
            w_block.step()
            audit(w_clear)
            audit(w_block)

        self.assertTrue(saw_wall, "worker should approach bridge before spotting fogged wall")
        _step_checked(self, w_block, 100, land_ids=(ub,))
        self.assertEqual([(e["target"], e["amount"]) for e in _deliveries(w_block, ub)], [(west_camp_b, 6)])
        self.assertEqual(w_block.players[1].stock[1], 6)

        # Part B: Same-tick foundation placed on the sole adjacent berth cell blocks delivery on
        # that tick via real travel_grid, then worker detours around it to deliver.
        rules_st = Rules(
            "synthetic-ground-same-tick",
            specs=[
                Spec("camp", hp=200, sight=8.0, medium="land", footprint=2, pop=0, group="building",
                     cost=(0, 20, 0, 0), seconds=1.0, accepts=("wood",)),
                Spec("wall", hp=150, sight=2.0, medium="land", footprint=1, pop=0, group="building",
                     cost=(0, 5, 0, 0), seconds=0.5),
                Spec("worker", hp=32, speed=2.0, sight=8.0, medium="land", radius=0.25, group="worker",
                     gathers=("wood",), capacity=6),
            ],
            rates={"food": 1.0, "wood": 2.0, "gold": 1.0, "stone": 1.0},
        )
        rows_st = [".........."] * 4 + [".....~...."] + [".........."] * 5
        w_st = World(Grid(rows_st), [Slot(1, stock=(0, 50, 0, 0))], rules=rules_st, hz=4, limit_s=80)
        camp_st = w_st.spawn(1, "camp", (7, 5))   # x=[6,8), y=[4,6); (5,4) is '~'
        builder = w_st.spawn(1, "worker", (5.5, 6.5))
        v_st = w_st.spawn(1, "worker", (4.95, 5.0))  # separation=0.80 <= 0.85 across (5,5)
        t_st = w_st.resource("wood", (4.95, 5.0), 6)
        _issue_ok(self, w_st, {1: [Order(v_st, "gather", w_st.resource_handle(1, t_st))]})
        for _ in range(20):
            if w_st.units[v_st].cargo == 6:
                break
            w_st.step()
            audit(w_st)
        self.assertEqual(w_st.units[v_st].cargo, 6)
        self.assertEqual(w_st.counts["delivery"], 0)
        # Same tick worker would deliver across (5,5), place a wall foundation at (5.5, 5.5).
        w_st.step({1: [Order(builder, "build", point=(5.5, 5.5), item="wall")]})
        audit(w_st)
        self.assertEqual(w_st.counts["foundation"], 1)
        self.assertEqual(w_st.counts["delivery"], 0)
        self.assertEqual(w_st.units[v_st].cargo, 6)
        _step_checked(self, w_st, 40, land_ids=(v_st, builder))
        self.assertEqual([(e["target"], e["amount"]) for e in _deliveries(w_st, v_st)], [(camp_st, 6)])
        _assert_conserved(self, w_st, {t_st: 6})

    def test_open_land_fast_path_caching_and_horizontal_mirror_symmetry(self):
        def count_routes(world: World) -> list[int]:
            calls = [0]
            grid = world.routes[1]
            orig = grid.route

            def wrapped(*args, **kwargs):
                calls[0] += 1
                return orig(*args, **kwargs)

            grid.route = wrapped
            return calls

        # 1) Plain open land: equidistant depots preserve spawn-id selection order and use 0 A* calls.
        w_open = World(Grid.plain(18, 10), [Slot(1, age=3)], rules=STD, hz=4, limit_s=100)
        first = w_open.spawn(1, "lumber_camp", (14, 5))   # spawned first, larger x
        w_open.spawn(1, "lumber_camp", (4, 5))            # spawned second, equidistant from x=9
        v_open = w_open.spawn(1, "villager", (9.0, 5.0))
        t_open = w_open.resource("wood", (9.0, 5.0), 10)
        _issue_ok(self, w_open, {1: [Order(v_open, "gather", w_open.resource_handle(1, t_open))]})
        calls_open = count_routes(w_open)
        _step_checked(self, w_open, 140, land_ids=(v_open,))
        self.assertEqual([(e["target"], e["amount"]) for e in _deliveries(w_open, v_open)], [(first, 10)])
        self.assertEqual(calls_open[0], 0)

        # 2) Unreachable canal over 50 returning ticks -> exactly 1 A* call total.
        w_iso = World(Grid(["." * 6 + "~" + "." * 8] * 8), [Slot(1, age=3)], rules=STD, hz=4, limit_s=100)
        w_iso.spawn(1, "lumber_camp", (8, 4))
        v_iso = w_iso.spawn(1, "villager", (5.5, 4.0))
        t_iso = w_iso.resource("wood", (4.5, 4.0), 10)
        _issue_ok(self, w_iso, {1: [Order(v_iso, "gather", w_iso.resource_handle(1, t_iso))]})
        calls_iso = count_routes(w_iso)
        _step_checked(self, w_iso, 160, land_ids=(v_iso,))
        self.assertEqual(w_iso.counts["delivery"], 0)
        self.assertEqual(calls_iso[0], 1)

        # 3) Detour around 1-tile canal peninsula -> cached path, <= 3 A* calls total.
        pen_rows = ["......~........"] * 6 + ["..............."] * 2
        w_pen = World(Grid(pen_rows), [Slot(1, age=3)], rules=STD, hz=4, limit_s=120)
        w_pen.spawn(1, "lumber_camp", (8, 4))
        v_pen = w_pen.spawn(1, "villager", (5.5, 4.0))
        t_pen = w_pen.resource("wood", (4.5, 4.0), 10)
        _issue_ok(self, w_pen, {1: [Order(v_pen, "gather", w_pen.resource_handle(1, t_pen))]})
        calls_pen = count_routes(w_pen)
        _step_checked(self, w_pen, 200, land_ids=(v_pen,))
        self.assertEqual(w_pen.players[1].stock[1], 10)
        self.assertLessEqual(calls_pen[0], 3)

        # 4) Horizontal mirror symmetry (facing=1 vs facing=-1) for canal detour & unreachable-closer.
        for label, base_rows, depots, v_pos, t_pos, steps in (
            ("peninsula", pen_rows, ((8, 4),), (5.5, 4.0), (4.5, 4.0), 200),
            ("unreachable_closer", ["........~~......"] * 10, ((11, 5), (2, 5)), (6.5, 5.0), (7.5, 5.0), 180),
        ):
            width = len(base_rows[0])
            traces = []
            for sign in (1, -1):
                rows = base_rows if sign == 1 else [r[::-1] for r in base_rows]
                mx = (lambda x: x) if sign == 1 else (lambda x: width - x)
                w = World(Grid(rows), [Slot(1, age=3, facing=sign)], rules=STD, hz=4, limit_s=150)
                for dx, dy in depots:
                    w.spawn(1, "lumber_camp", (mx(dx), dy))
                u = w.spawn(1, "villager", (mx(v_pos[0]), v_pos[1]))
                t = w.resource("wood", (mx(t_pos[0]), t_pos[1]), 10)
                _issue_ok(self, w, {1: [Order(u, "gather", w.resource_handle(1, t))]})
                path = []
                for _ in range(steps):
                    w.step()
                    audit(w)
                    path.append((round(mx(w.units[u].x), 6), round(w.units[u].y, 6)))
                dels = _deliveries(w, u)
                self.assertEqual(len(dels), 1, label)
                traces.append((path, dels[0]["tick"], round(mx(w.units[dels[0]["target"]].x), 6)))
            self.assertEqual(traces[0], traces[1], label)

    def test_concurrent_water_and_land_delivery_no_regression(self):
        # Upper half: two land islands separated by 1-tile canal at x=9.
        # Lower half: two water basins separated by 1-tile land isthmus at x=9.
        rows = ["." * 9 + "~" + "." * 10] * 7 + ["~" * 9 + "." + "~" * 10] * 8
        w = World(Grid(rows), [Slot(1, age=3)], rules=STD, hz=4, limit_s=200, trace=True)
        # Land: closer east camp across canal (unreachable) + reachable west TC.
        w.spawn(1, "lumber_camp", (11, 4))
        west_tc = w.spawn(1, "town_center", (3, 4))
        vill = w.spawn(1, "villager", (8.5, 4.0))
        tree = w.resource("wood", (8.5, 3.5), 10)
        # Water: closer east dock across isthmus (unreachable) + reachable west dock.
        w.spawn(1, "dock", (11.5, 11.5))
        west_dock = w.spawn(1, "dock", (2.5, 11.5))
        ship = w.spawn(1, "fishing_ship", (7.5, 11.5))
        fish = w.resource("food", (8.2, 11.5), 5, medium="water")

        _issue_ok(
            self,
            w,
            {
                1: [
                    Order(vill, "gather", w.resource_handle(1, tree)),
                    Order(ship, "gather", w.resource_handle(1, fish)),
                ]
            },
        )
        _step_checked(self, w, 180, land_ids=(vill,), water_ids=(ship,))
        self.assertEqual([(e["target"], e["resource"], e["amount"]) for e in _deliveries(w, vill)], [
            (west_tc, "wood", 10),
        ])
        self.assertEqual([(e["target"], e["resource"], e["amount"]) for e in _deliveries(w, ship)], [
            (west_dock, "food", 5),
        ])
        self.assertEqual(w.counts["blocked"], 0)
        self.assertEqual(w.players[1].stock, [5, 10, 0, 0])
        _assert_conserved(self, w, {tree: 10, fish: 5})


if __name__ == "__main__":
    unittest.main()
