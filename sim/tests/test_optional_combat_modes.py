"""Integration tests for optional combat systems across arena, match, and scenario."""
from __future__ import annotations

from copy import deepcopy
import json
import unittest

from sim.arena import Arena, Army, play as play_arena, series, setup as setup_arena
from sim.match import Match, openings, play as play_match, setup as setup_match
from sim.run import run
from sim.scenario import reset

OPT = {"timing": {}, "projectiles": {}}
AURA = {
    "effects": [
        {
            "name": "banner",
            "source": "knight",
            "targets": ["archer"],
            "radius": 5.0,
            "relation": "allies",
            "attack": 3,
            "reload": 0.75,
            "regen": 4.0,
        }
    ]
}


def _assert_mirrored_trace(case: unittest.TestCase, left_trace: list, right_trace: list) -> None:
    case.assertEqual(len(left_trace), len(right_trace))
    width = left_trace[0]["pos"][0] + right_trace[0]["pos"][0]
    for left, right in zip(left_trace, right_trace):
        l_row, r_row = dict(left), dict(right)
        for key in ("pos", "point", "destination", "aim", "origin", "intended"):
            if isinstance(l_row.get(key), (tuple, list)):
                p, q = l_row.pop(key), r_row.pop(key)
                case.assertAlmostEqual(p[0] + q[0], width, places=6)
                case.assertAlmostEqual(p[1], q[1], places=6)
        for key in ("duration", "fraction"):
            if key in l_row:
                case.assertAlmostEqual(l_row.pop(key), r_row.pop(key), places=9)
        case.assertEqual(l_row, r_row)


def _scenario_2v1(systems) -> dict:
    return {
        "schema": "sim.scenario.v1",
        "map": {"width": 32, "height": 20},
        "seed": 19,
        "hz": 4,
        "victory": "last_standing",
        "limit_s": 20,
        "systems": systems,
        "slots": [
            {"id": 3, "team": 10, "age": 3},
            {"id": 7, "team": 10, "age": 3},
            {"id": 12, "team": 20, "age": 3},
        ],
        "units": [
            {"label": "k3", "owner": 3, "kind": "knight", "pos": [8.0, 10.0]},
            {"label": "a7", "owner": 7, "kind": "archer", "pos": [10.0, 10.0], "hp": 15},
            {"label": "e12", "owner": 12, "kind": "archer", "pos": [14.0, 10.0]},
        ],
        "orders": [
            {"owner": 7, "actor": "a7", "verb": "attack", "target": "e12"},
            {"owner": 12, "actor": "e12", "verb": "attack", "target": "a7"},
        ],
    }


def _combat_book(systems=None) -> dict:
    book = deepcopy(openings())
    for name in ("balanced", "rush"):
        book["plans"][name]["workers"] = [4, 4, 4, 4]
        book["plans"][name]["wave"] = 2
    book["plans"]["rush"]["army"][1] = ["archer", "spearman"]
    if systems is not None:
        book["systems"] = deepcopy(systems)
    return book


class OptionalCombatModesTests(unittest.TestCase):
    def test_arena_mirror_determinism_launch_impact_and_json(self):
        cfg = Arena(Army("archer:4,knight:2", "focus"), Army("crossbowman:3,spearman:3", "charge"),
                    distance=10, limit_s=60, jitter=0.15, systems=OPT)
        first = play_arena(cfg, seed=11, trace=True)
        replay = play_arena(cfg, seed=11, trace=True)
        mirrored = play_arena(cfg, seed=11, reverse=True, trace=True)
        self.assertEqual(first, replay)
        self.assertEqual(first["status"], "win")
        self.assertEqual((first["winners"], first["players"], first["events"]),
                         (mirrored["winners"], mirrored["players"], mirrored["events"]))
        _assert_mirrored_trace(self, first["trace"], mirrored["trace"])

        self.assertGreater(first["events"].get("launch", 0), 0)
        self.assertGreater(first["events"].get("impact", 0), 0)
        self.assertGreater(first["events"].get("damage", 0), 0)
        self.assertTrue(any(e["event"] == "impact" and e["damage"] > 0 for e in first["trace"]))
        self.assertTrue(any(e["event"] == "damage" and e["damage"] > 0 for e in first["trace"]))

        paired = series(cfg, seed=11, repeats=1)
        self.assertEqual(paired["direction_disagreements"], 0)
        roundtrip = json.loads(json.dumps(first))
        self.assertEqual(roundtrip["settings"]["systems"], OPT)
        self.assertEqual(roundtrip["events"], first["events"])
        self.assertEqual(len(roundtrip["trace"]), len(first["trace"]))

    def test_scenario_2v1_with_aura_timing_projectiles_and_json(self):
        with_aura = _scenario_2v1({**OPT, "auras": AURA})
        w1 = reset(with_aura, trace=True)
        res1 = run(w1, {}, interval=1)
        w2 = reset(with_aura, trace=True)
        res2 = run(w2, {}, interval=1)
        self.assertEqual((res1, w1.checksum()), (res2, w2.checksum()))
        self.assertEqual((res1["status"], res1["winners"]), ("win", [3, 7]))
        for kind in ("regen", "launch", "impact", "damage"):
            self.assertGreater(res1["events"].get(kind, 0), 0)
        self.assertTrue(w1.systems.timing.state())

        w_plain = reset(_scenario_2v1(OPT), trace=True)
        res_plain = run(w_plain, {}, interval=1)
        self.assertNotIn("regen", res_plain["events"])
        self.assertNotEqual((res1["status"], res1["winners"]), (res_plain["status"], res_plain["winners"]))

        payload = json.loads(json.dumps({"result": res1, "trace": w1.events}))
        self.assertEqual(payload["result"]["winners"], [3, 7])
        self.assertEqual(len(payload["trace"]), len(w1.events))

    def test_match_2v1_early_economy_active_combat_and_mirror(self):
        cfg = Match(teams=(7, 7, 9), strategies=("rush", "balanced", "rush"), ages=(2, 2, 2),
                    spacing=25, stock=(600, 600, 300, 150), limit_s=180, hz=2, interval=2)
        book_opt = _combat_book(OPT)
        w, bots = setup_match(cfg, seed=13, book=book_opt, trace=True)
        self.assertEqual(set(w.systems.modules), {"timing", "projectiles"})
        run_res = run(w, bots, interval=cfg.interval)
        self.assertTrue(w.systems.timing.state())

        first = play_match(cfg, seed=13, book=book_opt, trace=True)
        mirrored = play_match(cfg, seed=13, book=book_opt, reverse=True, trace=True)
        self.assertEqual((first["events"], first["trace"]), (run_res["events"], w.events))
        self.assertEqual((first["players"], first["events"]), (mirrored["players"], mirrored["events"]))
        _assert_mirrored_trace(self, first["trace"], mirrored["trace"])

        # Early economy and ranged combat both run under optional combat systems.
        for kind in ("delivery", "trained", "constructed", "launch", "impact", "damage"):
            self.assertGreater(first["events"].get(kind, 0), 0)

        legacy = play_match(cfg, seed=13, book=_combat_book(), trace=False)
        self.assertNotIn("launch", legacy["events"])
        self.assertNotIn("impact", legacy["events"])
        self.assertNotEqual(first["openings"], legacy["openings"])

        decoded = json.loads(json.dumps(first))
        self.assertEqual(decoded["events"], first["events"])
        self.assertEqual(len(decoded["players"]), 3)

    def test_match_default_opening_early_economy_with_systems_and_aura(self):
        book = deepcopy(openings())
        book["systems"] = {**OPT, "auras": AURA}
        cfg = Match(teams=(1, 1, 2), strategies=("rush", "boom", "balanced"), limit_s=60, hz=2, interval=2)
        first = play_match(cfg, seed=5, book=book, trace=False)
        mirrored = play_match(cfg, seed=5, book=book, reverse=True, trace=False)
        self.assertEqual((first["players"], first["events"]), (mirrored["players"], mirrored["events"]))
        self.assertGreater(first["events"].get("delivery", 0), 0)
        self.assertGreater(first["events"].get("trained", 0), 0)
        self.assertEqual(json.loads(json.dumps(first))["events"], first["events"])

    def test_legacy_default_unchanged_and_boundary_degradations(self):
        # Arena, Match, and Scenario: None and {} keep legacy rules, events, checksum, and RNG streams.
        a_none = Arena(Army("archer:2,knight:1", "focus"), Army("archer:2,spearman:2", "charge"),
                       distance=10, limit_s=25)
        a_empty = Arena(Army("archer:2,knight:1", "focus"), Army("archer:2,spearman:2", "charge"),
                        distance=10, limit_s=25, systems={})
        w_n, b_n = setup_arena(a_none, seed=5, trace=True)
        w_e, b_e = setup_arena(a_empty, seed=5, trace=True)
        r_n, r_e = run(w_n, b_n), run(w_e, b_e)
        self.assertIsNone(w_n.systems)
        self.assertIsNone(w_e.systems)
        self.assertEqual((r_n, w_n.checksum(), w_n.events, list(w_n.streams)),
                         (r_e, w_e.checksum(), w_e.events, list(w_e.streams)))
        self.assertNotIn("launch", r_n["events"])
        self.assertNotIn("impact", r_n["events"])
        self.assertNotIn("systems", play_arena(a_none, seed=5)["settings"])

        m_cfg = Match(teams=(1, 2), limit_s=20, hz=2, interval=2)
        wm_n, bm_n = setup_match(m_cfg, seed=4, book=openings(), trace=True)
        wm_e, bm_e = setup_match(m_cfg, seed=4, book={**openings(), "systems": {}}, trace=True)
        run(wm_n, bm_n, interval=2)
        run(wm_e, bm_e, interval=2)
        self.assertEqual((wm_n.checksum(), wm_n.events, list(wm_n.streams)),
                         (wm_e.checksum(), wm_e.events, list(wm_e.streams)))

        ws_n, ws_e = reset(_scenario_2v1(None), trace=True), reset(_scenario_2v1({}), trace=True)
        run(ws_n, {}, interval=1)
        run(ws_e, {}, interval=1)
        self.assertEqual((ws_n.checksum(), ws_n.events, list(ws_n.streams)),
                         (ws_e.checksum(), ws_e.events, list(ws_e.streams)))

        # Boundary: projectiles default=None falls back to standard shots while timing stays active.
        deg = Arena(Army("archer:2", "focus"), Army("archer:2", "focus"),
                    distance=8, limit_s=20, systems={"timing": {}, "projectiles": {"default": None}})
        w_deg, b_deg = setup_arena(deg, seed=5, trace=True)
        r_deg = run(w_deg, b_deg)
        self.assertGreater(r_deg["events"].get("fire", 0), 0)
        self.assertGreater(r_deg["events"].get("damage", 0), 0)
        self.assertNotIn("launch", r_deg["events"])
        self.assertNotIn("impact", r_deg["events"])
        self.assertTrue(w_deg.systems.timing.state())

        # Boundary: empty aura effects list matches timing+projectiles without auras.
        r_opt = play_arena(Arena(Army("archer:2"), Army("archer:2"), distance=8, limit_s=20, systems=OPT),
                           seed=5, trace=True)
        r_empty_aura = play_arena(
            Arena(Army("archer:2"), Army("archer:2"), distance=8, limit_s=20,
                  systems={**OPT, "auras": {"effects": []}}),
            seed=5, trace=True,
        )
        self.assertEqual((r_opt["players"], r_opt["events"], r_opt["trace"]),
                         (r_empty_aura["players"], r_empty_aura["events"], r_empty_aura["trace"]))

    def test_invalid_systems_fail_across_modes(self):
        with self.assertRaises(ValueError):
            Arena(Army("archer"), Army("archer"), systems="timing")
        for bad in (
            "timing",
            {"unknown_module": {}},
            {"timing": {"extra": 1}},
            {"projectiles": {"default": {"mode": "arc"}}},
            {"projectiles": {"weapons": {"dragon": {}}}},
            {"auras": {"effects": [{"name": "x", "source": "dragon", "targets": ["archer"],
                                    "radius": 3, "attack": 1}]}},
        ):
            with self.subTest(bad=bad):
                if isinstance(bad, dict):
                    with self.assertRaises(ValueError):
                        setup_arena(Arena(Army("archer"), Army("archer"), systems=bad))
                with self.assertRaises(ValueError):
                    setup_match(Match(teams=(1, 2), limit_s=10), book={**openings(), "systems": bad})
                with self.assertRaises(ValueError):
                    reset(_scenario_2v1(bad))


if __name__ == "__main__":
    unittest.main()
