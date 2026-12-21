"""Unit tests for per-missile trajectory correlation and contact reporting."""
from __future__ import annotations

from copy import deepcopy
import json, unittest
from sim import Grid, Order, Rules, Slot, World
from sim.trajectory_report import report


def _duel(*, hz=4, cfg=None, field=None, owners=(1, 2, 3), **values):
    data = Rules.load().export()
    data["types"]["archer"].update(dict(attack=12, windup=0, projectile=7, sight=12, reach=9, accuracy=1, reload=8) | values)
    systems = {"timing": {}, "projectiles": {"weapons": {"archer": cfg or {}}}}
    if field: systems["battlefield"] = {"weapons": {"archer": field}}
    w = World(Grid.plain(40, 30), [Slot(o) for o in owners], rules=Rules.from_dict(data), seed=0, hz=hz, systems=systems)
    a, b = w.spawn(owners[0], "archer", (10, 12)), w.spawn(owners[1], "knight", (14, 12))
    w.issue({owners[0]: [Order(a, "attack", w.contact_id(owners[0], b))]})
    return w, a, b


def _finish(w):
    for _ in range(120):
        if not w.shots: return
        w.step()
    raise AssertionError("flight did not finish")

class TrajectoryReportTests(unittest.TestCase):
    def test_accuracy_vs_contact_timing_and_json_roundtrip(self):
        w, _, _ = _duel(hz=10); w.step()
        snap = deepcopy(w.events); mid = report(w.events)
        self.assertEqual((w.events, mid["complete"], mid["global"]["outcomes"]["unresolved"]), (snap, False, 1))
        self.assertEqual((mid["missiles"][0]["reported_direct_damage"], mid["missiles"][0]["first_contact_tick"]), (None, None))
        _finish(w); out = report(w.events); m = out["missiles"][0]
        self.assertEqual((out["complete"], out, json.loads(json.dumps(out, allow_nan=False))), (True, report(w.events), out))
        self.assertEqual((m["accurate"], m["outcome"]), (True, "primary_hit"))
        self.assertAlmostEqual(m["first_contact_flight"], (4 - 0.38) * 10 / 7)
        self.assertAlmostEqual(m["nominal_duration"], 4 * 10 / 7)
        self.assertTrue(m["delta_vs_nominal"] < 0 and m["delta_vs_due"] < 0)

        w_m, _, b2 = _duel(); w_m.step(); w_m.issue({2: [Order(b2, "move", point=(14, 27))]}); _finish(w_m); rm = report(w_m.events)
        self.assertEqual((rm["global"]["accuracy_vs_outcome"]["accurate"]["miss"], rm["missiles"][0]["first_contact_tick"]), (1, None))
        w_i, _, _ = _duel(hz=10); w_i.spawn(3, "militia", (12, 12)); w_i.step(); _finish(w_i)
        self.assertEqual(report(w_i.events)["global"]["accuracy_vs_outcome"]["accurate"]["stray_hit"], 1)
        w_d, _, _ = _duel(accuracy=0, cfg={"spread": 0.01}); w_d.step(); _finish(w_d)
        self.assertEqual(report(w_d.events)["global"]["accuracy_vs_outcome"]["inaccurate"]["primary_hit"], 1)
        w_s, _, _ = _duel(accuracy=0, cfg={"spread": 1.0, "mode": "ground"}); w_s.step(); w_s.spawn(3, "militia", w_s.shots[0].aim); _finish(w_s)
        self.assertEqual(report(w_s.events)["global"]["accuracy_vs_outcome"]["inaccurate"]["stray_hit"], 1)

    def test_pierce_no_double_count_and_splash_spillover(self):
        w, _, _ = _duel(cfg={"mode": "pierce", "extension": 2}, projectile=2, hz=10); w.spawn(3, "militia", (12, 12)); w.step()
        while not [e for e in w.events if e["event"] == "impact"]: w.step()
        mid = report(w.events)
        self.assertEqual((mid["global"]["launched"], mid["global"]["outcomes"]["stray_hit"], mid["global"]["unfinished"]), (1, 1, 1))
        self.assertEqual(mid["incomplete"]["unfinished_pierce"], [mid["missiles"][0]["missile"]])
        _finish(w)
        while w.tick < mid["missiles"][0]["nominal_due_tick"]: w.step()
        w.spawn(3, "militia", (30, 20)); done = report(w.events); sp = done["global"]["spillover"]
        self.assertEqual((done["complete"], done["global"]["outcomes"]),
                         (True, {"primary_hit": 1, "stray_hit": 0, "indirect_only": 0, "miss": 0, "unresolved": 0}))
        self.assertEqual((sp["impact_events"], sp["direct_contacts"], sp["stray_contacts"], sp["multi_hit_missiles"]), (2, 2, 1, 1))
        self.assertAlmostEqual(done["missiles"][0]["first_contact_tick"], mid["missiles"][0]["first_contact_tick"])
        ws, _, bs = _duel(cfg={"mode": "ground"}, field={"radius": 1.5, "falloff": "flat", "on_miss": "splash"})
        ws.spawn(3, "militia", (15, 12)); ws.step(); fork = ws.fork(); _finish(ws); rs = report(ws.events)
        self.assertEqual((rs["global"]["outcomes"]["primary_hit"], rs["global"]["spillover"]["splash_hits"]), (1, 1))
        fork.issue({2: [Order(bs, "move", point=(14, 25))]}); _finish(fork); rf = report(fork.events)
        self.assertEqual((rf["global"]["outcomes"]["indirect_only"], rf["global"]["spillover"]["splash_hits"]), (1, 2))

    def test_piercing_needs_its_own_end_even_with_later_events(self):
        w, _, _ = _duel(cfg={"mode": "pierce", "extension": 3})
        w.step()
        _finish(w)
        done = report(w.events)
        self.assertTrue(done["complete"])
        self.assertEqual(done["missiles"][0]["outcome"], "primary_hit")
        partial = [e for e in w.events if e["event"] != "flight_end"]
        partial.append({"tick": 10000, "event": "arrive"})
        self.assertFalse(report(partial)["complete"])
        end = next(e for e in w.events if e["event"] == "flight_end")
        for change in ({"tick": 0}, {"owner": "1"}, {"contacts": 100}):
            audit = report([*partial, end | change])
            self.assertIn("invalid_end", audit["missiles"][0]["issues"])
        self.assertFalse(report([end])["complete"])
        self.assertFalse(report([*w.events, end])["complete"])

    def test_multi_owner_and_legacy_world(self):
        w, _, u11 = _duel(owners=(7, 11, 19)); u19 = w.spawn(19, "archer", (18, 12))
        w.issue({19: [Order(u19, "attack", w.contact_id(19, u11))]}); w.step(); _finish(w); out = report(w.events)
        self.assertEqual((sorted(out["owners"]), out["global"]["launched"], out["owners"]["7"]["outcomes"]["primary_hit"],
                          out["owners"]["19"]["outcomes"]["primary_hit"]), (["19", "7"], 2, 1, 1))
        leg = World(Grid.plain(20, 20), [Slot(1), Slot(2)])
        la, lb = leg.spawn(1, "archer", (5, 5)), leg.spawn(2, "knight", (8, 5))
        leg.step({1: [Order(la, "attack", leg.contact_id(1, lb))]})
        for _ in range(10): leg.step()
        self.assertEqual((report(leg.events)["global"]["launched"], report(leg.events)["complete"]), (0, True))

    def test_handwritten_incomplete_and_invalid_inputs(self):
        sample = [
            {"tick": 1, "event": "launch", "missile": "a:1", "owner": 0, "target": 9, "accurate": True, "impact": 3, "duration": 2.0, "mode": "line"},
            {"tick": 1, "event": "launch", "missile": "a:1", "owner": 0, "target": 9, "accurate": True, "impact": 3, "duration": 2.0, "mode": "line"},
            {"tick": 2, "event": "damage", "actor": 1, "target": 9, "damage": 12},
            {"tick": 2, "event": "impact", "missile": "orphan:1", "owner": 0, "target": 9, "intended": 9, "fraction": 0.5, "result": "hit", "damage": 10, "splash": []},
            {"tick": 3, "event": "launch", "owner": 0},
            {"tick": 4, "event": "launch", "missile": "b:1", "target": 9, "impact": 2, "duration": float("nan")},
            {"tick": 3, "event": "impact", "missile": "b:1", "target": None, "intended": 9, "fraction": 1.5, "result": "hit"},
        ]
        out = report(e for e in sample); by_id = {m["missile"]: m for m in out["missiles"]}
        self.assertEqual((out["complete"], json.loads(json.dumps(out, allow_nan=False))), (False, out))
        self.assertIn("0", out["owners"])
        self.assertEqual((out["incomplete"]["orphan_impacts"], out["incomplete"]["duplicate_launches"],
                          out["incomplete"]["missing_missile_events"], out["incomplete"]["missing_owner_missiles"],
                          out["incomplete"]["unresolved_missiles"]), (["orphan:1"], ["a:1"], 1, 1, ["a:1"]))
        self.assertEqual((by_id["a:1"]["reported_direct_damage"], by_id["b:1"]["reported_direct_damage"], by_id["b:1"]["first_contact_tick"]), (None, None, None))
        self.assertTrue({"invalid_timing", "missing_damage", "inconsistent_result"}.issubset(by_id["b:1"]["issues"]))
        self.assertEqual(report([])["global"]["launched"], 0)
        for bad in ("text", b"bytes", {"event": "launch"}, [123]):
            with self.assertRaises(ValueError): report(bad)


if __name__ == "__main__": unittest.main()
