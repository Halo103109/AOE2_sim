"""Tests for shared --systems JSON loading, merging and CLI/viewer integration."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from sim import arena, match, system_options
from sim.__main__ import main
from sim.viewer.__main__ import generate, main as viewer_main, parser as viewer_parser

COMBAT = {"timing": {}, "projectiles": {"weapons": {"archer": {"lead": True}}}}
ARENA_ARGS = ["arena", "--left", "archer:4", "--left-ai", "kite",
              "--right", "knight:3", "--seconds", "20", "--seed", "7"]


class SystemOptionsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(TemporaryDirectory())).resolve()

    def _json(self, name, payload):
        path = self.tmp / name
        path.write_text(payload if isinstance(payload, str) else json.dumps(payload), encoding="utf8")
        return path

    def _run_cli(self, fn, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            fn(argv)
        return out.getvalue(), err.getvalue()

    def test_load_and_merge_pure_semantics_and_failures(self):
        self.assertIsNone(system_options.load(None))
        self.assertIsNone(system_options.merge_openings(None, None))
        unused = self.tmp / "unused.json"
        self.assertIs(system_options.merge_openings(unused, None), unused)
        self.assertEqual(system_options.load(self._json("combat.json", COMBAT)), COMBAT)
        self.assertEqual(system_options.load(self._json("empty.json", {})), {})

        base = dict(match.openings(), systems={"exchange": {"lot": 50}})
        before, extra = deepcopy(base), deepcopy(COMBAT)
        merged = system_options.merge_openings(base, extra)
        self.assertEqual(merged["systems"], {"exchange": {"lot": 50}, **COMBAT})
        merged["systems"]["timing"]["x"] = 1
        extra["projectiles"]["weapons"]["archer"]["lead"] = False
        self.assertEqual(base, before)
        self.assertTrue(merged["systems"]["projectiles"]["weapons"]["archer"]["lead"])

        # Boundary degradation: empty {} preserves existing systems and keeps absent key absent.
        self.assertEqual(system_options.merge_openings(base, {})["systems"], {"exchange": {"lot": 50}})
        self.assertNotIn("systems", system_options.merge_openings(None, {}))
        self.assertEqual(
            system_options.merge_openings(dict(match.openings(), systems=None), COMBAT)["systems"],
            COMBAT,
        )

        # Overlap conflicts and malformed inputs fail cleanly.
        for args in ((base, {"exchange": {"lot": 50}}), (dict(base, systems="bad"), {}),
                     (self._json("list_open.json", []), COMBAT), (None, []), (None, "timing"),
                     (None, {1: {}}), (None, {"systems": {"timing": {}}})):
            with self.subTest(args=args), self.assertRaises(ValueError):
                system_options.merge_openings(*args)
        with self.assertRaises(OSError):
            system_options.load(self.tmp / "missing.json")
        for i, raw in enumerate(("[1]", "null", '"x"', "{bad", '{"timing":{},"timing":{}}',
                                 '{"timing":NaN}', '{"systems":{"timing":{}}}')):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                system_options.load(self._json(f"bad_{i}.json", raw))

    def test_arena_single_trace_pairs_empty_and_default_compat(self):
        cfg, empty = self._json("combat.json", COMBAT), self._json("empty.json", {})
        out_legacy, _ = self._run_cli(main, ARENA_ARGS + ["--trace", "--stdout-only"])
        out_sys, _ = self._run_cli(main, ARENA_ARGS + ["--trace", "--systems", str(cfg), "--stdout-only"])
        out_sys2, _ = self._run_cli(main, ARENA_ARGS + ["--trace", "--systems", str(cfg), "--stdout-only"])
        out_empty, _ = self._run_cli(main, ARENA_ARGS + ["--trace", "--systems", str(empty), "--stdout-only"])
        self.assertEqual(out_sys, out_sys2)
        legacy, active, degraded = map(json.loads, (out_legacy, out_sys, out_empty))

        self.assertNotIn("systems", legacy["settings"])
        self.assertNotIn("launch", legacy["events"])
        self.assertEqual(active["settings"]["systems"], COMBAT)
        self.assertGreater(active["events"]["launch"], 0)
        self.assertGreater(active["events"]["impact"], 0)
        self.assertTrue(any(e["event"] == "impact" and "fraction" in e for e in active["trace"]))
        self.assertNotEqual(legacy["players"], active["players"])
        for key in ("status", "winners", "tick", "players", "events", "trace"):
            self.assertEqual(degraded[key], legacy[key])
        expected = arena.play(arena.Arena(arena.Army("archer:4", "kite"), arena.Army("knight:3"),
                                          limit_s=20), seed=7, trace=True)
        self.assertEqual(legacy, json.loads(json.dumps(expected, allow_nan=False)))

        paired = json.loads(self._run_cli(
            main, ARENA_ARGS + ["--pairs", "2", "--systems", str(cfg), "--stdout-only"]
        )[0])
        self.assertEqual((paired["mode"], len(paired["rows"])), ("paired_arena", 4))
        for row in paired["rows"]:
            self.assertEqual(row["settings"]["systems"], COMBAT)
            self.assertGreater(row["events"]["launch"], 0)
            self.assertGreater(row["events"]["impact"], 0)

    def test_match_default_merged_openings_and_cli_failures(self):
        cfg = self._json("match_sys.json", {**COMBAT, "endgame": {"detail": True}})
        base_argv = ["match", "--teams", "1,1,2", "--strategies", "rush,balanced,boom",
                     "--seconds", "9", "--seed", "5", "--stdout-only"]
        legacy = json.loads(self._run_cli(main, base_argv)[0])
        enabled = json.loads(self._run_cli(main, base_argv + ["--systems", str(cfg)])[0])
        self.assertNotIn("systems", legacy)
        self.assertEqual(enabled["systems"]["endgame"]["reason"], "timeout")
        self.assertNotEqual(legacy["openings"], enabled["openings"])

        book = match.openings()
        book["systems"] = {"exchange": {"lot": 50}}
        book["start"] = book["start"] + [["archer", 4.5, 0.0], ["archer", 4.5, 1.0]]
        open_path = self._json("openings.json", book)
        merged_base = ["match", "--teams", "1,1,2", "--strategies", "rush,balanced,rush",
                       "--openings", str(open_path), "--spacing", "25", "--seconds", "24",
                       "--seed", "3", "--trace", "--stdout-only"]
        r1 = json.loads(self._run_cli(main, merged_base + ["--systems", str(cfg)])[0])
        r2 = json.loads(self._run_cli(main, merged_base + ["--systems", str(cfg)])[0])
        self.assertEqual(r1, r2)
        self.assertEqual(sorted(r1["systems"]), ["endgame", "exchange"])
        self.assertGreater(r1["events"]["launch"], 0)
        self.assertGreater(r1["events"]["impact"], 0)

        for bad_argv in (
            merged_base + ["--systems", str(self._json("conflict.json", {"exchange": {}}))],
            ARENA_ARGS + ["--systems", str(self._json("nested.json", {"systems": COMBAT})), "--stdout-only"],
            ARENA_ARGS + ["--systems", str(self._json("unknown.json", {"bogus": {}})), "--stdout-only"],
            ["scenario", "sim/examples/shore.json", "--systems", str(cfg), "--stdout-only"],
        ):
            with self.subTest(bad_argv=bad_argv), self.assertRaises(SystemExit):
                self._run_cli(main, bad_argv)

    def test_viewer_arena_and_match_systems_and_failures(self):
        cfg = self._json("combat.json", COMBAT)
        v_legacy = generate(viewer_parser().parse_args(ARENA_ARGS))
        v_active = generate(viewer_parser().parse_args(ARENA_ARGS + ["--systems", str(cfg)]))
        self.assertEqual(v_active, generate(viewer_parser().parse_args(ARENA_ARGS + ["--systems", str(cfg)])))
        self.assertNotEqual(v_legacy["frames"], v_active["frames"])

        arena_html = self.tmp / "arena.html"
        self._run_cli(viewer_main, ARENA_ARGS + ["--systems", str(cfg), "--output", str(arena_html)])
        self.assertIn("<!doctype html>", arena_html.read_text(encoding="utf8").lower())

        # Viewer match preserves openings.systems (harvest) and activates --systems (combat + endgame).
        open_path = self._json("v_openings.json", dict(match.openings(), systems={"harvest": {}}))
        v_sys = self._json("v_sys.json", {**COMBAT, "endgame": {"time": {"limit_s": 6}}})
        m_args = ["match", "--teams", "1,1,2", "--openings", str(open_path), "--seconds", "18", "--seed", "2"]
        vm_legacy = generate(viewer_parser().parse_args(m_args))
        vm_active = generate(viewer_parser().parse_args(m_args + ["--systems", str(v_sys)]))
        self.assertIsNotNone(vm_legacy["harvest"])
        self.assertEqual(vm_active["harvest"], vm_legacy["harvest"])
        self.assertEqual((vm_legacy["frames"][-1]["tick"], vm_active["frames"][-1]["tick"]), (36, 12))
        self.assertIsNone(generate(viewer_parser().parse_args(["match", "--teams", "1,2", "--seconds", "6"]))["harvest"])

        match_html = self.tmp / "match.html"
        self._run_cli(viewer_main, m_args + ["--systems", str(v_sys), "--output", str(match_html)])
        self.assertTrue(match_html.is_file())

        for bad_argv in (
            m_args + ["--systems", str(self._json("v_conflict.json", {"harvest": {}})),
                      "--output", str(self.tmp / "c.html")],
            ARENA_ARGS + ["--systems", str(self._json("v_bad.json", [])), "--output", str(self.tmp / "b.html")],
            ["scenario", "sim/examples/shore.json", "--systems", str(cfg), "--output", str(self.tmp / "s.html")],
        ):
            with self.subTest(bad_argv=bad_argv), self.assertRaises(SystemExit):
                self._run_cli(viewer_main, bad_argv)


if __name__ == "__main__":
    unittest.main()
