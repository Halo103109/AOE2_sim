from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sim import Rules
from sim.arena import Arena, Army, play
from sim.batch import benchmark_jobs, compare, main, run_batch
from sim.match import Match, play as play_match
from sim.rules import digest
from sim.run import run
from sim.scenario import reset


def job(name="field", **changes):
    item = dict(id=name, mode="arena", config=dict(left="archer:2", right="militia:2",
                jitter=.15, limit_s=12, hz=4), seed=73, reverse=True)
    item.update(changes)
    return item


class BatchTests(unittest.TestCase):
    def test_matches_standalone_result_events_positions_and_final_state(self):
        windows = []
        previous = 0
        worlds = []

        def sample(w):
            nonlocal previous
            worlds.append(w)
            positions = [(u.id, u.kind, u.x, u.y, u.hp, u.inside, u.cargo) for u in w.units.values()]
            windows.append([w.tick, positions, w.events[previous:]])
            previous = len(w.events)

        config = Arena(Army("archer:2"), Army("militia:2"), jitter=.15, limit_s=12, hz=4)
        raw = play(config, seed=73, reverse=True, trace=True, sample=sample)
        actual = run_batch([job()])["rows"][0]
        self.assertEqual(actual["result"], {k: raw[k] for k in actual["result"]})
        self.assertEqual(actual["state"], worlds[-1].checksum())
        self.assertEqual(actual["events"], len(raw["trace"]))
        self.assertGreater(actual["events"], 0)
        self.assertEqual(actual["samples"], len(windows))
        full = b"".join(bytes.fromhex(digest(frame)) for frame in windows)
        self.assertEqual(actual["trajectory"], sha256(full).hexdigest())

    def test_spawn_all_modes_and_custom_profile(self):
        custom = Rules.load().export()
        custom["types"]["special"] = dict(custom["types"]["archer"], hp=87)
        other = Rules.from_dict(custom)
        jobs = [job(), job("custom", profile="test", config=dict(
                    left=dict(roster={"special": 2}, tactic="kite", techs=["fletching"]),
                    right="militia", limit_s=6)),
                *benchmark_jobs()[-2:]]
        serial = run_batch(jobs, profiles={"test": other})
        parallel = run_batch(jobs, workers=2, profiles={"test": custom})
        self.assertEqual(serial["rows"], parallel["rows"])
        self.assertTrue(compare(serial, parallel)["all_match"])
        self.assertEqual(parallel["summary"]["counts"], {"ok": len(jobs)})
        self.assertEqual([r["id"] for r in parallel["rows"]], [j["id"] for j in jobs])
        self.assertNotEqual(parallel["rows"][0]["result"]["fingerprint"], other.fingerprint)
        self.assertEqual(parallel["rows"][1]["result"]["fingerprint"], other.fingerprint)
        own = run(reset(jobs[2]["config"], seed=jobs[2]["seed"]))
        self.assertEqual(parallel["rows"][2]["result"], own)
        raw = play_match(Match(**jobs[3]["config"]), seed=jobs[3]["seed"])
        normal = parallel["rows"][3]["result"]
        self.assertEqual(normal["winners"], raw["winners"])
        self.assertEqual(normal["events"], raw["events"])
        self.assertEqual(len(normal["players"]), 3)
        for player, values in normal["players"].items():
            self.assertEqual(values, {k: raw["players"][player][k] for k in values})

    def test_invalid_rules_and_units_do_not_cancel_good_games(self):
        broken = Rules.load().export()
        broken["types"]["archer"]["unsupported_aura"] = True
        jobs = [job("broken", profile="a"), job("missing", profile="absent"),
                job("bad-unit", config={"left": "unknown", "right": "archer"}),
                job("bad-mode", mode="unknown"), job("unknown-option", extra=1),
                job("reverse", mode="scenario"), job("bad-book", book={}), job("good")]
        report = run_batch(jobs, workers=2, profiles={"a": broken})
        self.assertEqual(report["summary"]["counts"], {"unsupported": 7, "ok": 1})
        self.assertIn("invalid profile", report["rows"][0]["error"])
        self.assertEqual(report["rows"][-1], run_batch([job("good")])["rows"][0])
        result = compare(report, report)
        self.assertFalse(result["all_match"])
        self.assertEqual(result["counts"], {"match": 1, "uncompared": 7})
        self.assertNotIn("result", report["rows"][0])

    def test_runtime_failure_is_not_a_loss_or_input_rejection(self):
        calls = iter([False, True])

        def only_second(*args, **kwargs):
            if not next(calls):
                raise AssertionError("simulated accounting failure")
            return run(*args, **kwargs)

        with patch("sim.batch.run", side_effect=only_second):
            out = run_batch([job("broken"), job("after")])
        self.assertEqual(out["summary"]["counts"], {"error": 1, "ok": 1})
        self.assertIn("accounting", out["rows"][0]["error"])
        self.assertNotIn("result", out["rows"][0])

    def test_verifier_detects_trajectory_only_and_numeric_changes(self):
        raw = run_batch([job("a"), job("b"), job("c")])
        altered = json.loads(json.dumps(raw))
        altered["rows"].reverse()
        self.assertTrue(compare(raw, altered)["all_match"])
        altered["rows"][0]["trajectory"] = "0"*64
        row = altered["rows"][1]
        row["result"]["tick"] += 1
        row["result"]["winners"] = [9]
        player = row["result"]["players"]["1"]
        player["remaining_hp"]["archer"] = player["remaining_hp"].get("archer", 0) + 6
        player["stock"][2] += 10
        row["state"] = "different"
        altered["rows"].pop()
        report = compare(raw, altered)
        self.assertEqual(report["counts"], {"mismatch": 2, "uncompared": 1})
        self.assertEqual(report["maximum"], dict(tick_error=1, hp_error=6, stock_error=10))
        self.assertEqual(report["rows"][0]["candidate"], "missing")
        self.assertFalse(report["rows"][1]["same"]["outcome"])
        self.assertFalse(report["rows"][1]["same"]["state"])
        self.assertFalse(report["rows"][2]["same"]["trajectory"])
        self.assertTrue(report["rows"][2]["same"]["report"])

    def test_cli_resolves_relative_profiles_keeps_failed_jobs_and_refuses_overwrite(self):
        with TemporaryDirectory() as folder, redirect_stderr(StringIO()), redirect_stdout(StringIO()):
            path = Path(folder) / "suite.json"
            target = Path(folder) / "result.json"
            (path.parent/"p.json").write_text(json.dumps(Rules.load().export()), encoding="utf8")
            suite = dict(schema="sim.batch.v1", profiles={"test": "p.json"},
                         jobs=[job(profile="test"), job("missing", profile="missing")])
            path.write_text(json.dumps(suite), encoding="utf8")
            args = [str(path), "--verify", "--output", str(target)]
            with self.assertRaises(SystemExit) as fail:
                main(args)
            self.assertEqual(fail.exception.code, 1)
            saved = target.read_bytes()
            self.assertEqual(json.loads(saved)["comparison"]["counts"], {"match": 1, "uncompared": 1})
            with self.assertRaises(SystemExit) as exists:
                main(args)
            self.assertEqual(exists.exception.code, 2)
            self.assertEqual(target.read_bytes(), saved)

    def test_structural_guards(self):
        for jobs in ([], [job(), job()], [job("")], [{"mode": "scenario"}]):
            self.assertRaises(ValueError, run_batch, jobs)
        for n in (False, 0, -1, .5):
            self.assertRaises(ValueError, run_batch, [job()], workers=n)
            self.assertRaises(ValueError, benchmark_jobs, n)
        self.assertRaises(ValueError, run_batch, [job()], profiles={"default": {}})
        source = Rules.load().export()
        modified = deepcopy(source)
        modified["custom"] = True
        invalid = run_batch([job()], rules=modified)
        self.assertEqual(invalid["summary"]["games_per_s"], 0)
        self.assertIsNone(compare(invalid, invalid)["maximum"]["hp_error"])
        self.assertEqual(len(benchmark_jobs(2)), 16)


if __name__ == "__main__":
    unittest.main()
