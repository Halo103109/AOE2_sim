"""World acceptance tests: square corners, slopes, blocking, and minimum range."""
from __future__ import annotations

from math import sqrt
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.combat import separation

W, H = 30, 24
ELEV = {"high_multiplier": 1.25, "low_multiplier": 0.75, "min_damage": 1.0}
RULES = Rules.load()


def _mx(v: float, sign: int) -> float: return v if sign == 1 else W - v
def _cfg(**kw): return {"weapons": {"archer": {"accuracy_tech": "fletching", **kw}}}
def _attack(w: World, seat: int, actor: int, target: int):
    w.issue({seat: [Order(actor, "attack", w.contact_id(seat, target))]})
def _sep(w: World, a: int, b: int) -> float:
    return separation(w.units[a], w.units[b], w.spec(w.units[a]), w.spec(w.units[b]))


def _world(sign=1, *, cfg=None, heights=None, seed=0, hz=10, elev=None,
           fletch=True, ally=False, size=(W, H)):
    w_sz, h_sz = size
    slots = [Slot(2, team=10, facing=sign, techs=("fletching",) if fletch else ()),
             Slot(5, team=20, facing=-sign), Slot(7, team=30, facing=-sign)]
    if ally:
        slots.append(Slot(9, team=10, facing=sign))
    if heights is not None and sign == -1:
        heights = [list(reversed(r)) for r in heights]
    grid = Grid(["." * w_sz for _ in range(h_sz)], heights=heights) if heights else Grid.plain(w_sz, h_sz)
    systems = ({} if cfg is None else {"projectiles": cfg}) | (
        {} if elev is None else {"battlefield": {"elevation": elev}})
    return World(grid, slots, seed=seed, rules=RULES, hz=hz, systems=systems or None)


def _wait_launch(w: World, actor: int | None = None):
    while not any(actor is None or s.source == actor for s in w.shots):
        w.step()
    return None if actor is None else [e for e in w.events if e["event"] == "launch" and e["actor"] == actor][0]


def _impact_of(w: World, actor: int, limit: int = 40):
    for _ in range(limit):
        w.step()
        hits = [e for e in w.events if e["event"] == "impact" and e["actor"] == actor]
        if hits and not w.shots:
            return hits[0]
    raise AssertionError("projectile impact did not complete")


def _sig(imp: dict, sign: int):
    return (imp["target"], imp["result"], imp["tick"], round(imp["fraction"], 9),
            round(_mx(imp["point"][0], sign), 9), round(imp["point"][1], 9))


class StructureShotTests(unittest.TestCase):
    def _mirror(self, fn, msg=None):
        self.assertEqual(fn(1), fn(-1), msg)

    def test_square_corner_contact_time_line_vs_ground_mirrored(self):
        r = 0.1
        for kind, (cx, cy), half in (("wall", (15.5, 12.5), 0.5),
                                     ("tower", (15.0, 12.0), 1.0),
                                     ("town_center", (15.0, 12.0), 2.0)):
            for mode in ("line", "ground"):
                dist = half * sqrt(2) + 2.5
                off = dist / sqrt(2)
                def run(sign):
                    w = _world(sign, cfg=_cfg(mode=mode, radius=r))
                    a = w.spawn(2, "archer", (_mx(cx - off, sign), cy - off))
                    b = w.spawn(5, kind, (_mx(cx, sign), cy))
                    _attack(w, 2, a, b)
                    launch = _wait_launch(w, a)
                    clone = w.fork()
                    self.assertEqual(w.checksum(), clone.checksum())
                    imp, c_imp = _impact_of(w, a), _impact_of(clone, a)
                    self.assertEqual((imp, w.checksum()), (c_imp, clone.checksum()))
                    flight_s = (imp["tick"] - 1 - launch["tick"] + imp["fraction"]) / w.hz
                    self.assertAlmostEqual(
                        flight_s, (2.5 - r) / 7.0 if mode == "line" else dist / 7.0, places=7)
                    self.assertEqual((imp["target"], imp["result"]), (b, "hit"))
                    return _sig(imp, sign)
                self._mirror(run, (kind, mode))

    def test_target_selection_interception_corner_grazing_and_seam_tie(self):
        # Guarding archer selects troop behind closer wall; line intercepts, ground arcs over.
        for mode in ("line", "ground"):
            def run_select(sign):
                w = _world(sign, cfg=_cfg(mode=mode, radius=0.1))
                a, wall = w.spawn(2, "archer", (_mx(10.0, sign), 12.5)), w.spawn(7, "wall", (_mx(12.5, sign), 12.5))
                militia = w.spawn(5, "militia", (_mx(14.5, sign), 12.5))
                w.issue({2: [Order(a, "guard")]})
                imp = _impact_of(w, a)
                self.assertEqual((imp["intended"], imp["target"]),
                                 (militia, wall if mode == "line" else militia))
                self.assertEqual(any(e["event"] == "miss" and e["target"] == militia
                                     for e in w.events), mode == "line")
                return _sig(imp, sign)
            self._mirror(run_select, mode)

        # Rounded-square corner clearance = 0.2/sqrt(2) ~= 0.1414: r=0.15 hits, r=0.10 clears.
        for radius, expect_block in ((0.15, True), (0.10, False)):
            def run_graze(sign):
                w = _world(sign, cfg=_cfg(mode="line", radius=radius))
                a, tgt = w.spawn(2, "archer", (_mx(10.0, sign), 10.2)), w.spawn(5, "knight", (_mx(13.5, sign), 13.7))
                wall = w.spawn(7, "wall", (_mx(12.5, sign), 11.5))
                _attack(w, 2, a, tgt)
                imp = _impact_of(w, a)
                self.assertEqual(imp["target"] == wall, expect_block)
                return _sig(imp, sign)
            self._mirror(run_graze, radius)

        # Exact seam contact between two enemy walls breaks ties by lowest uid under mirror.
        def run_seam(sign):
            w = _world(sign, cfg=_cfg(mode="line", radius=0.0))
            a, tgt = w.spawn(2, "archer", (_mx(10.0, sign), 12.0)), w.spawn(5, "knight", (_mx(14.5, sign), 12.0))
            w.spawn(7, "wall", (_mx(12.5, sign), 12.5))
            w_lo = w.spawn(5, "wall", (_mx(12.5, sign), 11.5))
            _attack(w, 2, a, tgt)
            imp = _impact_of(w, a)
            self.assertEqual(imp["target"], w_lo)
            return _sig(imp, sign)
        self._mirror(run_seam)

    def test_friendly_vs_enemy_building_blocking_and_incidental_zero(self):
        for mode, blk_owner, inc, blocked in (("line", 2, 1.0, False), ("line", 9, 1.0, False),
                                              ("line", 5, 1.0, True), ("line", 7, 1.0, True),
                                              ("line", 7, 0.0, False), ("ground", 5, 1.0, False)):
            def run(sign):
                w = _world(sign, cfg=_cfg(mode=mode, radius=0.1, incidental=inc), ally=True)
                a, tgt = w.spawn(2, "archer", (_mx(10.0, sign), 12.5)), w.spawn(5, "knight", (_mx(14.5, sign), 12.5))
                blk = w.spawn(blk_owner, "wall", (_mx(12.5, sign), 12.5))
                _attack(w, 2, a, tgt)
                imp = _impact_of(w, a)
                self.assertEqual((imp["target"], imp["result"]),
                                 (blk, "indirect") if blocked else (tgt, "hit"))
                return _sig(imp, sign)
            self._mirror(run, (mode, blk_owner, inc))

    def test_battlefield_elevation_on_indirect_and_scatter_mishits(self):
        cfg_line = _cfg(mode="line", incidental=0.5)
        for cells, expected in (([0, 0, 0, 1], 3.125), ([2, 2, 2, 1], 1.875)):
            h_fwd = [[1] * W for _ in range(H)]
            h_fwd[9][12], h_fwd[9][13], h_fwd[10][12], h_fwd[10][13] = cells
            def run_slope(sign):
                w = _world(sign, cfg=cfg_line, heights=h_fwd, elev=ELEV)
                a, tgt = w.spawn(2, "archer", (_mx(10.5, sign), 10.0)), w.spawn(5, "knight", (_mx(15.5, sign), 10.0))
                farm = w.spawn(7, "farm", (_mx(13.0, sign), 10.0))
                _attack(w, 2, a, tgt)
                _wait_launch(w)
                w.kill(w.units[a], tgt)  # adjust_at uses launch origin even after shooter death
                imp = _impact_of(w, a)
                self.assertEqual((imp["target"], imp["result"], imp["damage"]), (farm, "indirect", expected))
                return imp["damage"], round(w.units[farm].hp, 9)
            self._mirror(run_slope, cells)

        # min_damage=1.0 applies before incidental=0.5 (raw=1 uphill vs wall -> 0.5).
        wu = _world(1, cfg=cfg_line, heights=[[2 if x >= 12 else 1 for x in range(W)] for _ in range(H)], elev=ELEV)
        ua, ut, uw = wu.spawn(2, "archer", (10.5, 12.5)), wu.spawn(5, "knight", (15.5, 12.5)), wu.spawn(7, "wall", (12.5, 12.5))
        _attack(wu, 2, ua, ut)
        imp_u = _impact_of(wu, ua)
        self.assertEqual((imp_u["target"], imp_u["damage"]), (uw, 0.5))

        # Ground scatter miss lands on bystander at lower vs higher ground, mirrored identically.
        cfg_g = {"weapons": {"archer": {"mode": "ground", "spread": 0.5, "incidental": 0.5}}}
        probe = _world(1, cfg=cfg_g, seed=4, fletch=False)
        pa, pb = probe.spawn(2, "archer", (10.5, 10.5)), probe.spawn(5, "militia", (14.5, 10.5))
        _attack(probe, 2, pa, pb)
        self.assertFalse(_wait_launch(probe, pa)["accurate"])
        aim_x, aim_y = probe.shots[0].aim
        for bh, expected in ((0, 2.5), (2, 1.5)):
            h_fwd = [[1] * W for _ in range(H)]
            h_fwd[int(aim_y)][int(aim_x)] = bh
            def run_scatter(sign):
                w = _world(sign, cfg=cfg_g, heights=h_fwd, seed=4, elev=ELEV, fletch=False)
                a, b = w.spawn(2, "archer", (_mx(10.5, sign), 10.5)), w.spawn(5, "militia", (_mx(14.5, sign), 10.5))
                _attack(w, 2, a, b)
                _wait_launch(w)
                by = w.spawn(7, "villager", w.shots[0].aim)
                imp = _impact_of(w, a)
                self.assertEqual((imp["target"], imp["result"], imp["damage"]), (by, "indirect", expected))
                return _sig(imp, sign)
            self._mirror(run_scatter, bh)

    def test_minimum_range_guard_retreat_anomalies_and_failure_guards(self):
        cfg = {"default": {"mode": "line"}}
        # Static tower (min=1): guard skips near target and shoots far; explicit attack holds fire.
        w = _world(1, cfg=cfg, hz=4, fletch=False)
        tw = w.spawn(2, "tower", (12.0, 12.0))
        near, far = w.spawn(5, "militia", (13.4, 12.0)), w.spawn(5, "militia", (16.0, 12.0))
        self.assertLess(_sep(w, tw, near), 1.0)
        self.assertEqual(_impact_of(w, tw)["intended"], far)

        w2 = _world(1, cfg=cfg, hz=4, fletch=False)
        tw2, near2 = w2.spawn(2, "tower", (12.0, 12.0)), w2.spawn(5, "militia", (13.4, 12.0))
        _attack(w2, 2, tw2, near2)
        w2.advance(until=2)
        self.assertEqual(w2.counts["fire"], 0)

        # Skirmisher guard: holds fire at sep=0.95 < 1.0, fires at exact boundary sep=1.0.
        for dx, expect_fire in ((1.70, False), (1.75, True)):
            wg = _world(1, cfg=cfg, hz=4, fletch=False)
            sk = wg.spawn(2, "skirmisher", (12.5 - dx, 12.5))
            wg.spawn(5, "wall", (12.5, 12.5))
            wg.issue({2: [Order(sk, "guard")]})
            wg.advance(until=1.25)
            self.assertEqual(wg.counts["fire"] > 0, expect_fire, dx)

        # Skirmisher attacking town_center inside min range retreats until sep>=1.0, mirrored.
        def run_retreat(sign):
            wr = _world(sign, cfg=cfg, hz=4, fletch=False)
            sk, tc = wr.spawn(2, "skirmisher", (_mx(9.5, sign), 10.0)), wr.spawn(5, "town_center", (_mx(12.0, sign), 10.0))
            _attack(wr, 2, sk, tc)
            launch = _wait_launch(wr, sk)
            imp = _impact_of(wr, sk, limit=25)
            self.assertGreaterEqual(_sep(wr, sk, tc), 1.0 - 1e-8)
            return launch["tick"], round(_mx(wr.units[sk].x, sign), 6), _sig(imp, sign)
        self._mirror(run_retreat)

        # Repro 1: collinear retreat clamped to map edge emits arrive and drops attack->idle.
        we = _world(1, cfg=cfg, hz=4, fletch=False, size=(20, 20))
        sk, wl = we.spawn(2, "skirmisher", (0.5, 10.5)), we.spawn(5, "wall", (1.5, 10.5))
        _attack(we, 2, sk, wl)
        we.advance(until=1.5)
        self.assertEqual((we.units[sk].order.verb, we.counts["arrive"], we.counts["fire"]), ("idle", 1, 0))

        # Repro 2: retreat point (u.x-(min+1)) inside one wall stalls as blocked despite open tile at sep=1.25.
        wb = _world(1, cfg=cfg, hz=4, fletch=False, size=(20, 20))
        sk2, wl2 = wb.spawn(2, "skirmisher", (10.5, 10.5)), wb.spawn(5, "wall", (11.5, 10.5))
        wb.spawn(2, "wall", (8.5, 10.5))
        _attack(wb, 2, sk2, wl2)
        wb.advance(until=2)
        self.assertEqual((wb.units[sk2].pos, wb.counts["blocked"], wb.counts["fire"]), ((10.5, 10.5), 1, 0))

        # Invalid projectile configs fail fast; systems=None preserves legacy shot path.
        for bad in ({"mode": "ground", "extension": 1.0}, {"incidental": 1.5}):
            with self.assertRaises(ValueError):
                _world(1, cfg={"weapons": {"archer": bad}}, size=(12, 12))
        legacy = _world(1, cfg=None, hz=4, fletch=False, size=(20, 20))
        la, lb = legacy.spawn(2, "archer", (10.0, 10.5)), legacy.spawn(5, "wall", (13.5, 10.5))
        _attack(legacy, 2, la, lb)
        legacy.advance(until=2.5)
        self.assertEqual((legacy.counts["launch"], legacy.counts["impact"]), (0, 0))
        self.assertGreater(legacy.counts["fire"], 0)


if __name__ == "__main__":
    unittest.main()
