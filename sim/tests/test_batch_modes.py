"""Offline parity and isolation tests for armies and coastal modes in sim.batch."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from sim import Rules, armies, coastal
from sim.batch import compare, main, run_batch
from sim.rules import digest
from sim.run import run

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def _load_example(name: str, **overrides) -> dict:
    data = json.loads((EXAMPLES / name).read_text(encoding="utf8"))
    data.update(overrides)
    return data


def _direct_trace(world, controllers, interval: float) -> dict:
    """Run direct controller loop and mirror sim.batch._Trajectory frame hashing."""
    windows = []
    previous = 0

    def sample(w):
        nonlocal previous
        positions = [(u.id, u.kind, u.x, u.y, u.hp, u.inside, u.cargo) for u in w.units.values()]
        windows.append([w.tick, positions, w.events[previous:]])
        previous = len(w.events)

    result = run(world, controllers, interval=interval, sample=sample)
    full = b"".join(bytes.fromhex(digest(frame)) for frame in windows)
    return dict(
        result=result,
        state=world.checksum(),
        events=previous,
        samples=len(windows),
        trajectory=sha256(full).hexdigest(),
    )


class BatchCombatModesTests(unittest.TestCase):
    def _assert_matches_direct(self, row: dict, expected: dict):
        self.assertEqual(row["status"], "ok")
        self.assertEqual(row["result"], expected["result"])
        self.assertEqual(row["result"]["tick"], expected["result"]["tick"])
        self.assertEqual(row["state"], expected["state"])
        self.assertEqual(row["events"], expected["events"])
        self.assertEqual(row["samples"], expected["samples"])
        self.assertEqual(row["trajectory"], expected["trajectory"])
        self.assertGreater(row["events"], 0)
        self.assertGreater(row["samples"], 1)

    def test_armies_modes_serial_parallel_and_direct_parity(self):
        custom_doc = Rules.load().export()
        custom_doc["types"]["pikeman"] = dict(custom_doc["types"]["pikeman"], hp=72)
        custom_rules = Rules.from_dict(custom_doc)

        cfg_2v1 = _load_example("armies_2v1.json", limit_s=20)
        cfg_squad_2v1 = _load_example("armies_squad_2v1.json", limit_s=24)
        cfg_ffa3 = _load_example("armies_ffa3.json", limit_s=20, interval=0.5)
        cfg_squad_ffa3 = _load_example("armies_squad_ffa3.json", limit_s=24, rotation=1)

        jobs = [
            dict(id="armies-2v1", mode="armies", seed=7, config=cfg_2v1),
            dict(id="armies-squad-2v1-rev", mode="armies", seed=11, reverse=True, config=cfg_squad_2v1),
            dict(id="armies-ffa3-halfsec", mode="armies", seed=13, config=cfg_ffa3),
            dict(id="armies-squad-ffa3-rev", mode="armies", seed=17, reverse=True, config=cfg_squad_ffa3),
            dict(id="armies-2v1-custom", mode="armies", profile="boosted", config=cfg_2v1),
        ]

        serial = run_batch(jobs, workers=1, profiles={"boosted": custom_rules})
        parallel = run_batch(jobs, workers=2, profiles={"boosted": custom_doc})

        self.assertEqual(serial["summary"]["counts"], {"ok": len(jobs)})
        self.assertEqual(serial["rows"], parallel["rows"])
        self.assertTrue(compare(serial, parallel)["all_match"])

        specs = [
            (cfg_2v1, 7, False, None, 1.0),
            (cfg_squad_2v1, 11, True, None, 1.0),
            (cfg_ffa3, 13, False, None, 0.5),
            (cfg_squad_ffa3, 17, True, None, 1.0),
            (cfg_2v1, 0, False, custom_rules, 1.0),
        ]
        for row, (cfg, seed, rev, rules, interval) in zip(parallel["rows"], specs):
            with self.subTest(job=row["id"]):
                w, bots = armies.setup(cfg, seed=seed, rules=rules, reverse=rev, trace=True)
                self._assert_matches_direct(row, _direct_trace(w, bots, interval))

        # Cross-check against armies.play() report state, tick, winners and per-seat fields.
        raw_play = armies.play(cfg_squad_2v1, seed=11, reverse=True)
        row_squad = parallel["rows"][1]
        self.assertEqual(row_squad["state"], raw_play["state"])
        self.assertEqual(row_squad["result"]["tick"], raw_play["tick"])
        self.assertEqual(row_squad["result"]["winners"], raw_play["winners"])
        for seat, prow in row_squad["result"]["players"].items():
            self.assertEqual(prow, {k: raw_play["players"][seat][k] for k in prow})
        self.assertEqual(parallel["rows"][-1]["result"]["fingerprint"], custom_rules.fingerprint)

    def test_coastal_archetypes_serial_parallel_and_direct_parity(self):
        long_fort = coastal.adjust_rules(fort_kind="castle", fort_reach=10.0)

        cfg_lure = coastal.preset("lure", limit_s=24.0, interval_s=0.5).to_dict()
        cfg_lure_min = {"kind": "lure", "limit_s": 20.0}
        cfg_blockade = coastal.preset("blockade", limit_s=30.0).to_dict()
        cfg_landing_2v1_rev = coastal.preset(
            "landing", offense=(3, 19), defense=(42,), reverse=True, limit_s=36.0
        ).to_dict()

        jobs = [
            dict(id="coastal-lure-custom", mode="coastal", profile="long_fort", config=cfg_lure),
            dict(id="coastal-lure-minimal", mode="coastal", config=cfg_lure_min),
            dict(id="coastal-blockade", mode="coastal", config=cfg_blockade),
            dict(id="coastal-blockade-rev", mode="coastal", seed=59, reverse=True, config=cfg_blockade),
            dict(id="coastal-landing-2v1-cfg-rev", mode="coastal", config=cfg_landing_2v1_rev),
        ]

        serial = run_batch(jobs, workers=1, profiles={"long_fort": long_fort})
        parallel = run_batch(jobs, workers=2, profiles={"long_fort": long_fort.export()})

        self.assertEqual(serial["summary"]["counts"], {"ok": len(jobs)})
        self.assertEqual(serial["rows"], parallel["rows"])
        self.assertTrue(compare(serial, parallel)["all_match"])

        direct_cases = [
            (coastal.CoastalConfig.from_dict(cfg_lure), long_fort),
            (coastal.CoastalConfig.from_dict(cfg_lure_min), None),
            (coastal.CoastalConfig.from_dict(cfg_blockade), None),
            (replace(coastal.CoastalConfig.from_dict(cfg_blockade), seed=59, reverse=True), None),
            (coastal.CoastalConfig.from_dict(cfg_landing_2v1_rev), None),
        ]
        for row, (cfg, rules) in zip(parallel["rows"], direct_cases):
            with self.subTest(job=row["id"]):
                w, bots = coastal.setup(cfg, rules=rules, trace=True)
                self._assert_matches_direct(row, _direct_trace(w, bots, cfg.interval_s))

        # Verify minimal coastal config preserved CoastalConfig default seed (41),
        # and config-level reverse=True was not dropped when job omitted reverse.
        self.assertEqual(parallel["rows"][0]["result"]["fingerprint"], long_fort.fingerprint)
        self.assertEqual(parallel["rows"][1]["result"]["seed"], 41)
        self.assertEqual(parallel["rows"][2]["result"]["seed"], 53)
        self.assertEqual(parallel["rows"][3]["result"]["seed"], 59)
        self.assertEqual(sorted(parallel["rows"][4]["result"]["players"]), ["19", "3", "42"])
        # Reversed blockade must differ in state checksum from forward blockade at same seed.
        fwd_59 = run_batch([dict(id="b", mode="coastal", seed=59, reverse=False, config=cfg_blockade)])
        self.assertNotEqual(fwd_59["rows"][0]["state"], parallel["rows"][3]["state"])

    def test_mixed_mode_batch_misconfiguration_isolation(self):
        cfg_2v1 = _load_example("armies_2v1.json", limit_s=16)
        cfg_ffa3 = _load_example("armies_ffa3.json", limit_s=16)
        cfg_shore = _load_example("shore.json", limit_s=16)
        cfg_lure = coastal.preset("lure", limit_s=18.0).to_dict()
        cfg_blockade = coastal.preset("blockade", limit_s=24.0).to_dict()
        cfg_landing = coastal.preset("landing", limit_s=28.0).to_dict()

        valid_jobs = [
            dict(id="ok-arena", mode="arena", seed=71,
                 config=dict(left="archer:2", right="militia:2", limit_s=12, hz=4)),
            dict(id="ok-match", mode="match", seed=72,
                 config=dict(teams=[1, 2], strategies=["rush", "balanced"], limit_s=18, hz=2, interval=3)),
            dict(id="ok-scenario", mode="scenario", seed=73, config=cfg_shore),
            dict(id="ok-armies-2v1", mode="armies", seed=7, reverse=True, config=cfg_2v1),
            dict(id="ok-armies-ffa3", mode="armies", seed=13, config=cfg_ffa3),
            dict(id="ok-coastal-lure", mode="coastal", config=cfg_lure),
            dict(id="ok-coastal-blockade", mode="coastal", reverse=True, config=cfg_blockade),
            dict(id="ok-coastal-landing", mode="coastal", config=cfg_landing),
        ]

        bad_jobs = [
            dict(id="bad-mode-coastal-v1", mode="coastal-v1", config=cfg_lure),
            dict(id="bad-mode-armies-v2", mode="armies-v2", config=cfg_2v1),
            dict(id="bad-armies-path-str", mode="armies", config=str(EXAMPLES / "armies_2v1.json")),
            dict(id="bad-coastal-path-str", mode="coastal", config=str(EXAMPLES / "coastal_lure.json")),
            dict(id="bad-armies-path-obj", mode="armies", config=EXAMPLES / "armies_2v1.json"),
            dict(id="bad-armies-book", mode="armies", book={}, config=cfg_2v1),
            dict(id="bad-coastal-book", mode="coastal", book={}, config=cfg_lure),
            dict(id="bad-armies-seed-in-cfg", mode="armies", config=dict(cfg_2v1, seed=5)),
            dict(id="bad-armies-unknown-cfg", mode="armies", config=dict(cfg_2v1, bogus=True)),
            dict(id="bad-armies-interval", mode="armies", config=dict(cfg_2v1, interval=0.3)),
            dict(id="bad-armies-budget", mode="armies",
                 config=dict(cfg_2v1, map=dict(terrain="open", width=10**9, height=10**9))),
            dict(id="bad-coastal-kind", mode="coastal", config={"kind": "ambush"}),
            dict(id="bad-coastal-unknown-cfg", mode="coastal", config=dict(cfg_lure, bogus=1)),
            dict(id="bad-coastal-scenario-doc", mode="coastal", config=cfg_shore),
            dict(id="bad-coastal-interval", mode="coastal",
                 config=dict(cfg_lure, hz=4, interval_s=0.3)),
            dict(id="bad-coastal-cfg-seed-hidden", mode="coastal", seed=5,
                 config=dict(cfg_lure, seed="not-an-int")),
            dict(id="bad-coastal-cfg-reverse-hidden", mode="coastal", reverse=True,
                 config=dict(cfg_lure, reverse="yes")),
            dict(id="bad-coastal-budget", mode="coastal",
                 config=dict(cfg_blockade, train_count=10**9)),
            dict(id="bad-job-seed-none", mode="coastal", seed=None, config=cfg_lure),
            dict(id="bad-job-reverse-str", mode="armies", reverse="yes", config=cfg_2v1),
            dict(id="bad-job-extra-opt", mode="armies", extra=1, config=cfg_2v1),
            dict(id="bad-job-profile", mode="coastal", profile="missing", config=cfg_lure),
        ]

        mixed = [*bad_jobs[:11], *valid_jobs[:4], *bad_jobs[11:], *valid_jobs[4:]]
        serial = run_batch(mixed, workers=1)
        parallel = run_batch(mixed, workers=2)

        self.assertEqual(serial["summary"]["counts"], {"ok": len(valid_jobs), "unsupported": len(bad_jobs)})
        self.assertEqual(parallel["summary"]["counts"], {"ok": len(valid_jobs), "unsupported": len(bad_jobs)})
        self.assertEqual([r["id"] for r in parallel["rows"]], [j["id"] for j in mixed])

        by_id_serial = {r["id"]: r for r in serial["rows"]}
        by_id_parallel = {r["id"]: r for r in parallel["rows"]}
        for bad in bad_jobs:
            row = by_id_parallel[bad["id"]]
            self.assertEqual(row["status"], "unsupported", msg=bad["id"])
            self.assertNotIn("result", row)
            self.assertIsInstance(row["error"], str)
            self.assertTrue(row["error"])
            self.assertNotIn("\n", row["error"])

        baseline = run_batch(valid_jobs, workers=1)
        for expected in baseline["rows"]:
            self.assertEqual(by_id_serial[expected["id"]], expected)
            self.assertEqual(by_id_parallel[expected["id"]], expected)

        diff = compare(serial, parallel)
        self.assertFalse(diff["all_match"])
        self.assertEqual(diff["counts"], {"match": len(valid_jobs), "uncompared": len(bad_jobs)})

    def test_cli_verify_for_mixed_armies_and_coastal_suite(self):
        cfg_2v1 = _load_example("armies_2v1.json", limit_s=16)
        cfg_landing = coastal.preset("landing", limit_s=28.0).to_dict()
        cfg_blockade = coastal.preset("blockade", limit_s=24.0).to_dict()

        with TemporaryDirectory() as folder:
            suite_ok = Path(folder) / "suite_ok.json"
            out_ok = Path(folder) / "out_ok.json"
            suite_ok.write_text(
                json.dumps(
                    dict(
                        schema="sim.batch.v1",
                        jobs=[
                            dict(id="a2v1", mode="armies", seed=7, reverse=True, config=cfg_2v1),
                            dict(id="cland", mode="coastal", config=cfg_landing),
                            dict(id="cblk", mode="coastal", reverse=True, config=cfg_blockade),
                        ],
                    )
                ),
                encoding="utf8",
            )
            with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                main([str(suite_ok), "--workers", "2", "--verify", "--output", str(out_ok)])
            saved = json.loads(out_ok.read_text(encoding="utf8"))
            self.assertEqual(saved["summary"]["counts"], {"ok": 3})
            self.assertTrue(saved["comparison"]["all_match"])

            suite_mixed = Path(folder) / "suite_mixed.json"
            out_mixed = Path(folder) / "out_mixed.json"
            suite_mixed.write_text(
                json.dumps(
                    dict(
                        schema="sim.batch.v1",
                        jobs=[
                            dict(id="bad", mode="coastal", config=str(EXAMPLES / "coastal_lure.json")),
                            dict(id="a2v1", mode="armies", seed=7, config=cfg_2v1),
                        ],
                    )
                ),
                encoding="utf8",
            )
            with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                with self.assertRaises(SystemExit) as exited:
                    main([str(suite_mixed), "--workers", "2", "--verify", "--output", str(out_mixed)])
            self.assertEqual(exited.exception.code, 1)
            mixed_saved = json.loads(out_mixed.read_text(encoding="utf8"))
            self.assertEqual(mixed_saved["summary"]["counts"], {"unsupported": 1, "ok": 1})
            self.assertEqual(mixed_saved["comparison"]["counts"], {"uncompared": 1, "match": 1})


if __name__ == "__main__":
    unittest.main()
