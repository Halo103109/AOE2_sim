from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from sim import Rules
from sim.batch import main as batch_main, run_batch
from sim.match import openings
from sim.matrix import (
    GROUP_OUTCOMES,
    JOB_OUTCOMES,
    batch_document,
    build_plan,
    main as matrix_main,
    run_matrix,
    summarize,
    validate_plan,
)
from sim.rules import digest

SIM_DIR = Path(__file__).resolve().parent.parent


def _fake_result(group, status="win", winners=None, *, seed=None, fingerprint="fp-1", team_override=None, civ_override=None):
    players = {}
    for seat in group["seats"]:
        team = seat["team"]
        civ = seat["civ"]
        if team_override and seat["id"] in team_override:
            team = team_override[seat["id"]]
        if civ_override and seat["id"] in civ_override:
            civ = civ_override[seat["id"]]
        rec = {"team": team}
        if civ:
            rec["civ"] = civ
        players[str(seat["id"])] = rec
    return {
        "status": status,
        "winners": list(winners or []),
        "seed": group["seed"] if seed is None else seed,
        "tick": 10,
        "time": 5.0,
        "fingerprint": fingerprint,
        "players": players,
    }


def _fake_row(group, variant, *, batch_status="ok", result=None, input_digest=None, error=None):
    row = {"id": variant["job_id"], "status": batch_status}
    if input_digest is not None:
        row["input"] = input_digest
    else:
        row["input"] = variant["input_digest"]
    if batch_status == "ok":
        row["result"] = result if result is not None else _fake_result(group, status="timeout")
    elif error is not None:
        row["error"] = error
    return row


def _assert_accounting(test, summary):
    test.assertEqual(set(summary["outcomes"]), set(GROUP_OUTCOMES))
    test.assertEqual(set(summary["job_outcomes"]), set(JOB_OUTCOMES))
    test.assertEqual(sum(summary["outcomes"].values()), summary["planned_groups"])
    test.assertEqual(sum(summary["job_outcomes"].values()), summary["planned_jobs"])
    test.assertEqual(sum(summary["wins_by_side"].values()), summary["decisive_groups"])
    test.assertEqual(summary["decisive_groups"], summary["outcomes"]["win"])
    expected_eff = (
        summary["outcomes"]["win"] + summary["outcomes"]["draw"] + summary["outcomes"]["split"]
    )
    test.assertEqual(summary["effective_groups"], expected_eff)
    test.assertEqual(summary["valid_groups"], expected_eff + summary["outcomes"]["incomplete"])
    test.assertLessEqual(summary["effective_groups"], summary["planned_groups"])
    test.assertLess(summary["planned_groups"], summary["planned_jobs"])


class MatrixTests(unittest.TestCase):
    def test_short_three_seat_real_match_identity_and_batch_parity(self):
        spec = {
            "schema": "sim.matrix.v1",
            "label": "three-seat-short",
            "profiles": ["default"],
            "seeds": {"dev": [11], "holdout": [17]},
            "cases": [
                {
                    "id": "pair_2v1",
                    "mode": "match",
                    "maps": ["open", "coast"],
                    "teams": [1, 1, 2],
                    "strategies": ["rush", "balanced", "boom"],
                    "seats": ["ally_a", "ally_b", "solo"],
                    "rotations": [0, 1, 2],
                    "mirrors": [False, True],
                    "limit_s": 18,
                    "hz": 2,
                    "interval": 3,
                }
            ],
        }
        plan = build_plan(spec)
        self.assertEqual(len(plan["groups"]), 4)
        self.assertEqual(len(plan["jobs"]), 24)
        self.assertEqual(plan["partitions"], ["dev", "holdout"])

        # Logical identity never swaps across rotation or horizontal mirror.
        jobs_by_id = {j["id"]: j for j in plan["jobs"]}
        for group in plan["groups"]:
            self.assertEqual(group["sides"], {"team:1": [1, 2], "team:2": [3]})
            self.assertEqual([s["strategy"] for s in group["seats"]], ["rush", "balanced", "boom"])
            self.assertEqual([s["label"] for s in group["seats"]], ["ally_a", "ally_b", "solo"])
            seen_pos = set()
            for v in group["variants"]:
                cfg = jobs_by_id[v["job_id"]]["config"]
                self.assertEqual(cfg["teams"], [1, 1, 2])
                self.assertEqual(cfg["strategies"], ["rush", "balanced", "boom"])
                seen_pos.add((cfg["rotation"], jobs_by_id[v["job_id"]]["reverse"]))
            self.assertEqual(len(seen_pos), 6)

        serial = run_matrix(plan, workers=1)
        parallel = run_matrix(plan, workers=2)
        self.assertEqual(serial["groups"], parallel["groups"])
        self.assertEqual(serial["summary"], parallel["summary"])
        self.assertEqual(serial["by_partition"], parallel["by_partition"])

        # Shuffled sim.batch results match identically by scenario and seed.
        raw_batch = run_batch(plan["jobs"], workers=1)
        shuffled = deepcopy(raw_batch)
        shuffled["rows"].reverse()
        from_shuffled = summarize(plan, shuffled)
        self.assertEqual(from_shuffled["groups"], serial["groups"])
        self.assertEqual(from_shuffled["summary"], serial["summary"])

        _assert_accounting(self, serial["summary"])
        self.assertEqual(serial["summary"]["planned_groups"], 4)
        self.assertEqual(serial["summary"]["planned_jobs"], 24)
        self.assertEqual(serial["summary"]["outcomes"]["incomplete"], 4)
        self.assertEqual(serial["summary"]["effective_groups"], 0)
        self.assertEqual(serial["summary"]["valid_groups"], 4)
        self.assertEqual(serial["summary"]["job_outcomes"]["timeout"], 24)
        self.assertEqual(set(serial["by_partition"]), {"dev", "holdout"})
        self.assertEqual(serial["by_partition"]["dev"]["planned_groups"], 2)
        self.assertEqual(serial["by_partition"]["holdout"]["planned_groups"], 2)

    def test_two_army_arena_real_decisive_and_civ_profiles(self):
        std = Rules.load(SIM_DIR / "standard.json")
        spec = {
            "schema": "sim.matrix.v1",
            "label": "arena-paired-real",
            "profiles": ["default", "standard"],
            "seeds": {"dev": [41], "holdout": [43]},
            "cases": [
                {
                    "id": "knights_vs_militia",
                    "mode": "arena",
                    "maps": [
                        {"id": "field", "terrain": "open", "jitter": 0.1},
                        {"id": "choke", "terrain": "choke", "gap": 3, "jitter": 0.1},
                    ],
                    "left": {"roster": "knight:4", "tactic": "charge"},
                    "right": {"roster": "militia:4", "tactic": "charge"},
                    "limit_s": 40,
                    "hz": 4,
                    "interval": 1,
                },
                {
                    "id": "civ_knights",
                    "mode": "arena",
                    "profiles": ["standard"],
                    "maps": ["open"],
                    "left": {
                        "roster": "knight:4",
                        "tactic": "charge",
                        "techs": ["bloodlines"],
                        "civ": "cavalry",
                        "age": 3,
                    },
                    "right": {"roster": "knight:4", "tactic": "charge", "civ": "maritime", "age": 3},
                    "jitter": 0.08,
                    "limit_s": 90,
                    "hz": 4,
                    "interval": 1,
                },
            ],
        }
        report = run_matrix(spec, workers=2, profiles={"standard": std})
        _assert_accounting(self, report["summary"])
        # 1st case: 2 maps * 2 profiles * 2 seeds = 8 groups; 2nd case: 1 map * 1 profile * 2 seeds = 2 groups.
        self.assertEqual(report["summary"]["planned_groups"], 10)
        self.assertEqual(report["summary"]["planned_jobs"], 20)
        self.assertEqual(report["summary"]["outcomes"]["win"], 10)
        self.assertEqual(report["summary"]["wins_by_side"], {"left": 10})
        # Effective sample count is 10 groups, never inflated to 20 jobs.
        self.assertEqual(report["summary"]["effective_groups"], 10)
        self.assertEqual(report["summary"]["direction_disagreements"], 0)
        self.assertEqual(report["by_profile"]["default"]["planned_groups"], 4)
        self.assertEqual(report["by_profile"]["standard"]["planned_groups"], 6)

    def test_all_team_shapes_ffa_islands_and_in_memory_book(self):
        book = openings()
        book["plans"]["trial"] = dict(book["plans"]["balanced"], wave=5)
        book["site_variation"] = 0
        original_book = deepcopy(book)

        spec = {
            "schema": "sim.matrix.v1",
            "seeds": [31],
            "cases": [
                {
                    "id": "duel_1v1",
                    "mode": "match",
                    "maps": ["open"],
                    "teams": [None, None],
                    "strategies": ["trial", "rush"],
                    "limit_s": 12,
                    "hz": 2,
                    "interval": 3,
                },
                {
                    "id": "unequal_2v1_islands",
                    "mode": "match",
                    "maps": ["islands"],
                    "teams": [1, 1, 2],
                    "strategies": ["trial", "balanced", "boom"],
                    "limit_s": 12,
                    "hz": 2,
                    "interval": 3,
                },
                {
                    "id": "unequal_five_seats",
                    "mode": "match",
                    "maps": ["open"],
                    "teams": [1, 1, 7, 8, None],
                    "strategies": ["rush", "balanced", "boom", "trial", "balanced"],
                    "rotations": [0, 2],
                    "mirrors": [False],
                    "limit_s": 12,
                    "hz": 2,
                    "interval": 3,
                },
                {
                    "id": "ffa_four",
                    "mode": "match",
                    "maps": ["coast"],
                    "teams": [None, None, None, None],
                    "strategies": ["rush", "balanced", "boom", "trial"],
                    "rotations": [0, 1],
                    "mirrors": [False],
                    "limit_s": 12,
                    "hz": 2,
                    "interval": 3,
                },
            ],
        }
        plan = build_plan(spec, book=book)
        # Mutating caller's book after build_plan must not leak into plan.
        book["plans"]["trial"]["wave"] = 999
        self.assertEqual(plan["book_digest"], digest(original_book))
        self.assertEqual(plan["jobs"][0]["book"]["plans"]["trial"]["wave"], 5)

        report = run_matrix(plan, workers=1)
        _assert_accounting(self, report["summary"])
        self.assertEqual(report["summary"]["planned_groups"], 4)
        self.assertEqual(report["summary"]["planned_jobs"], 8)
        self.assertEqual(report["summary"]["outcomes"]["incomplete"], 4)
        self.assertEqual(report["summary"]["outcomes"]["failed"], 0)
        self.assertEqual(report["summary"]["outcomes"]["unexpected"], 0)

        # Check expected side keys for FFA and mixed unequal teams.
        groups_by_case = {g["case_id"]: g for g in plan["groups"]}
        self.assertEqual(
            groups_by_case["unequal_five_seats"]["sides"],
            {"team:1": [1, 2], "team:7": [3], "team:8": [4], "seat:5": [5]},
        )
        self.assertEqual(
            groups_by_case["ffa_four"]["sides"],
            {"seat:1": [1], "seat:2": [2], "seat:3": [3], "seat:4": [4]},
        )

    def test_handcrafted_boundary_outcomes_and_accounting(self):
        spec = {
            "schema": "sim.matrix.v1",
            "label": "boundary-accounting",
            "seeds": [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17],
            "cases": [
                {
                    "id": "match_2v1",
                    "mode": "match",
                    "maps": ["coast"],
                    "teams": [1, 1, 2],
                    "strategies": ["rush", "balanced", "boom"],
                    "civs": ["agrarian", "maritime", "cavalry"],
                    "limit_s": 30,
                }
            ],
        }
        plan = build_plan(spec)
        groups = {g["seed"]: g for g in plan["groups"]}
        rows = []

        # 1: unanimous win for team:1 ([1, 2])
        g = groups[1]
        for v in g["variants"]:
            rows.append(_fake_row(g, v, result=_fake_result(g, "win", [1, 2])))

        # 2: unanimous draw
        g = groups[2]
        for v in g["variants"]:
            rows.append(_fake_row(g, v, result=_fake_result(g, "draw", [])))

        # 3: split (opposite winners: team:1 wins fwd, team:2 wins rev -> 一边赢一边输)
        g = groups[3]
        rows.append(_fake_row(g, g["variants"][0], result=_fake_result(g, "win", [1, 2])))
        rows.append(_fake_row(g, g["variants"][1], result=_fake_result(g, "win", [3])))

        # 4: split (win + draw)
        g = groups[4]
        rows.append(_fake_row(g, g["variants"][0], result=_fake_result(g, "win", [3])))
        rows.append(_fake_row(g, g["variants"][1], result=_fake_result(g, "draw", [])))

        # 5: incomplete (unanimous timeout)
        g = groups[5]
        for v in g["variants"]:
            rows.append(_fake_row(g, v, result=_fake_result(g, "timeout", [])))

        # 6: incomplete (mixed win + timeout -> direction_disagreement=True, NOT effective)
        g = groups[6]
        rows.append(_fake_row(g, g["variants"][0], result=_fake_result(g, "win", [1, 2])))
        rows.append(_fake_row(g, g["variants"][1], result=_fake_result(g, "timeout", [])))

        # 7: incomplete (running)
        g = groups[7]
        for v in g["variants"]:
            rows.append(_fake_row(g, v, result=_fake_result(g, "running", [])))

        # 8: failed (runtime error on one side, ok on other)
        g = groups[8]
        rows.append(_fake_row(g, g["variants"][0], batch_status="error", error="RuntimeError: boom"))
        rows.append(_fake_row(g, g["variants"][1], result=_fake_result(g, "win", [1, 2])))

        # 9: failed (unsupported on both sides)
        g = groups[9]
        for v in g["variants"]:
            rows.append(_fake_row(g, v, batch_status="unsupported", error="ValueError: unknown unit"))

        # 10: missing (one orientation absent)
        g = groups[10]
        rows.append(_fake_row(g, g["variants"][0], result=_fake_result(g, "win", [1, 2])))

        # 11: unexpected (wrong seed in result)
        g = groups[11]
        rows.append(_fake_row(g, g["variants"][0], result=_fake_result(g, "win", [1, 2], seed=999)))
        rows.append(_fake_row(g, g["variants"][1], result=_fake_result(g, "win", [1, 2])))

        # 12: unexpected (input digest mismatch, including non-string/unhashable value)
        g = groups[12]
        rows.append(_fake_row(g, g["variants"][0], input_digest={"bad": 1}, result=_fake_result(g, "win", [1, 2])))
        rows.append(_fake_row(g, g["variants"][1], result=_fake_result(g, "win", [1, 2])))

        # 13: unexpected (invalid winners: partial team [1] instead of [1, 2])
        g = groups[13]
        rows.append(_fake_row(g, g["variants"][0], result=_fake_result(g, "win", [1])))
        rows.append(_fake_row(g, g["variants"][1], result=_fake_result(g, "win", [1, 2])))

        # 14: unexpected (team/civ identity mismatch in result)
        g = groups[14]
        rows.append(
            _fake_row(g, g["variants"][0], result=_fake_result(g, "win", [1, 2], civ_override={1: "cavalry"}))
        )
        rows.append(_fake_row(g, g["variants"][1], result=_fake_result(g, "win", [1, 2])))

        # 15: unexpected (fingerprint mismatch across orientations of same group, including missing fp)
        g = groups[15]
        rows.append(_fake_row(g, g["variants"][0], result=_fake_result(g, "win", [1, 2], fingerprint="fp-A")))
        rows.append(_fake_row(g, g["variants"][1], result=_fake_result(g, "win", [1, 2], fingerprint=None)))

        # 16: unexpected (draw with winners + unknown batch status)
        g = groups[16]
        rows.append(_fake_row(g, g["variants"][0], result=_fake_result(g, "draw", [3])))
        rows.append(_fake_row(g, g["variants"][1], batch_status="mystery"))

        # 17: unexpected (duplicate row id)
        g = groups[17]
        rows.append(_fake_row(g, g["variants"][0], result=_fake_result(g, "win", [3])))
        rows.append(_fake_row(g, g["variants"][0], result=_fake_result(g, "win", [3])))
        rows.append(_fake_row(g, g["variants"][1], result=_fake_result(g, "win", [3])))

        # Also include an extra unplanned row and a malformed row.
        rows.append({"id": "unplanned::job", "status": "ok", "result": {}})
        rows.append({"bad": True})

        batch_results = {"schema": "sim.batch.results.v1", "summary": {}, "rows": rows}
        report = summarize(plan, batch_results)
        _assert_accounting(self, report["summary"])

        by_seed = {g["seed"]: g for g in report["groups"]}
        self.assertEqual((by_seed[1]["outcome"], by_seed[1]["winner"]), ("win", "team:1"))
        self.assertEqual((by_seed[2]["outcome"], by_seed[2]["winner"]), ("draw", None))
        self.assertEqual((by_seed[3]["outcome"], by_seed[3]["detail"]), ("split", "opposite_winners"))
        self.assertEqual((by_seed[4]["outcome"], by_seed[4]["detail"]), ("split", "win_draw"))
        self.assertEqual((by_seed[5]["outcome"], by_seed[5]["direction_disagreement"]), ("incomplete", False))
        self.assertEqual(
            (by_seed[6]["outcome"], by_seed[6]["direction_disagreement"], by_seed[6]["detail"]),
            ("incomplete", True, "mixed_incomplete"),
        )
        self.assertEqual(by_seed[7]["outcome"], "incomplete")
        self.assertEqual(by_seed[8]["outcome"], "failed")
        self.assertEqual(by_seed[9]["outcome"], "failed")
        self.assertEqual(by_seed[10]["outcome"], "missing")
        for s in range(11, 18):
            self.assertEqual(by_seed[s]["outcome"], "unexpected", msg=f"seed {s}")
        self.assertEqual(by_seed[15]["detail"], "fingerprint_mismatch")
        self.assertEqual(by_seed[17]["variants"][0]["reason"], "duplicate_row")

        self.assertEqual(
            report["summary"]["outcomes"],
            {"win": 1, "draw": 1, "split": 2, "incomplete": 3, "failed": 2, "missing": 1, "unexpected": 7},
        )
        self.assertEqual(report["summary"]["wins_by_side"], {"team:1": 1})
        self.assertEqual(report["summary"]["effective_groups"], 4)
        self.assertEqual(report["summary"]["valid_groups"], 7)
        self.assertEqual(report["summary"]["direction_disagreements"], 3)
        self.assertEqual(report["summary"]["job_outcomes"]["error"], 1)
        self.assertEqual(report["summary"]["job_outcomes"]["unsupported"], 2)
        self.assertEqual(report["summary"]["job_outcomes"]["missing"], 1)
        self.assertEqual(report["summary"]["job_outcomes"]["running"], 2)
        self.assertEqual(report["extra_rows"], ["unplanned::job"])
        self.assertEqual(report["malformed_rows"], 1)

        # Empty batch rows -> every group accounted as missing without crashing.
        empty_report = summarize(plan, {"schema": "sim.batch.results.v1", "rows": []})
        self.assertEqual(empty_report["summary"]["outcomes"]["missing"], 17)
        self.assertEqual(empty_report["summary"]["effective_groups"], 0)

    def test_real_batch_unsupported_profile_is_isolated_as_failed(self):
        spec = {
            "schema": "sim.matrix.v1",
            "profiles": ["default", "missing_profile"],
            "seeds": [5],
            "cases": [
                {
                    "id": "quick_arena",
                    "mode": "arena",
                    "maps": ["open"],
                    "left": "knight:3",
                    "right": "militia:3",
                    "limit_s": 30,
                }
            ],
        }
        report = run_matrix(spec)
        _assert_accounting(self, report["summary"])
        self.assertEqual(report["summary"]["outcomes"]["win"], 1)
        self.assertEqual(report["summary"]["outcomes"]["failed"], 1)
        self.assertEqual(report["summary"]["job_outcomes"]["unsupported"], 2)
        self.assertEqual(report["by_profile"]["default"]["outcomes"]["win"], 1)
        self.assertEqual(report["by_profile"]["missing_profile"]["outcomes"]["failed"], 1)

    def test_partitions_and_anti_leakage_guards(self):
        # 1. Ratio partitions hash (mode, geometry, seed) so both orientations & all profiles share partition.
        ratio_spec = {
            "schema": "sim.matrix.v1",
            "profiles": ["p1", "p2"],
            "seeds": [1, 2, 3, 4, 5, 6, 7, 8],
            "partitions": {"dev": 1, "holdout": 1},
            "cases": [
                {
                    "id": "duel",
                    "mode": "match",
                    "maps": ["open", "coast"],
                    "teams": [None, None],
                    "rotations": [0, 1],
                    "mirrors": [False, True],
                    "limit_s": 12,
                },
                {
                    "id": "two_vs_one",
                    "mode": "match",
                    "maps": ["open"],
                    "teams": [1, 1, 2],
                    "mirrors": [False, True],
                    "limit_s": 12,
                },
            ],
        }
        plan_a = build_plan(ratio_spec)
        plan_b = build_plan(ratio_spec)
        self.assertEqual(plan_a, plan_b)
        self.assertEqual(set(plan_a["partitions"]), {"dev", "holdout"})
        # Same (map_id, seed) across profiles p1 and p2 gets identical partition.
        by_ms = {}
        for g in plan_a["groups"]:
            key = (g["map_id"], g["seed"])
            by_ms.setdefault(key, set()).add(g["partition"])
        self.assertTrue(all(len(v) == 1 for v in by_ms.values()))

        # 2. Map-level partitions keep each map in one partition.
        map_spec = {
            "schema": "sim.matrix.v1",
            "seeds": [11, 17],
            "maps": [
                {"id": "open_dev", "terrain": "open", "partition": "dev"},
                {"id": "coast_holdout", "terrain": "coast", "partition": "holdout"},
            ],
            "cases": [{"id": "m", "mode": "match", "teams": [None, None], "limit_s": 12}],
        }
        map_plan = build_plan(map_spec)
        self.assertEqual(
            {(g["map_id"], g["partition"]) for g in map_plan["groups"]},
            {("open_dev", "dev"), ("coast_holdout", "holdout")},
        )

        # 3. Leakage rejections: duplicate seed across partitions, aliased same map+seed across partitions.
        bad_specs = [
            {
                "schema": "sim.matrix.v1",
                "seeds": {"dev": [11], "holdout": [11]},
                "cases": [{"id": "a", "mode": "arena", "maps": ["open"], "left": "knight", "right": "militia"}],
            },
            {
                "schema": "sim.matrix.v1",
                "seeds": [11],
                "maps": [
                    {"id": "alias_a", "terrain": "open", "partition": "dev"},
                    {"id": "alias_b", "terrain": "open", "partition": "holdout"},
                ],
                "cases": [{"id": "m", "mode": "match", "teams": [None, None]}],
            },
            {
                "schema": "sim.matrix.v1",
                "seeds": {"dev": [11]},
                "maps": [{"id": "open", "terrain": "open", "partition": "holdout"}],
                "cases": [{"id": "m", "mode": "match", "teams": [None, None]}],
            },
            {
                "schema": "sim.matrix.v1",
                "seeds": [11],
                "cases": [
                    {
                        "id": "single_dir",
                        "mode": "match",
                        "maps": ["open"],
                        "teams": [None, None],
                        "mirrors": [False],
                    }
                ],
            },
            {
                "schema": "sim.matrix.v1",
                "seeds": [11],
                "cases": [
                    {
                        "id": "dup_rot",
                        "mode": "match",
                        "maps": ["open"],
                        "teams": [None, None],
                        "rotations": [0, 2],
                    }
                ],
            },
            {
                "schema": "sim.matrix.v1",
                "seeds": [11],
                "cases": [
                    {
                        "id": "arena_rot",
                        "mode": "arena",
                        "maps": ["open"],
                        "left": "knight",
                        "right": "militia",
                        "rotations": [0, 1],
                    }
                ],
            },
            {
                "schema": "sim.matrix.v1",
                "seeds": [11],
                "book_path": "sim/openings.json",
                "cases": [{"id": "a", "mode": "arena", "maps": ["open"], "left": "knight", "right": "militia"}],
            },
            {
                "schema": "sim.matrix.v1",
                "seeds": [True],
                "cases": [{"id": "a", "mode": "arena", "maps": ["open"], "left": "knight", "right": "militia"}],
            },
        ]
        for bad in bad_specs:
            with self.assertRaises(ValueError, msg=bad):
                build_plan(bad)

        # Non-dict book (e.g. path string) is rejected.
        self.assertRaises(ValueError, build_plan, map_spec, book="sim/openings.json")

        # Tampered plan: swapped seat strategies, altered map geometry, or cross-partition leakage.
        tampered_id = deepcopy(map_plan)
        tampered_id["jobs"][1]["config"]["strategies"] = ["rush", "boom"]
        tampered_id["groups"][0]["variants"][1]["input_digest"] = digest(tampered_id["jobs"][1])
        self.assertRaises(ValueError, validate_plan, tampered_id)

        tampered_geom = deepcopy(map_plan)
        tampered_geom["jobs"][1]["config"]["spacing"] = 48
        tampered_geom["groups"][0]["variants"][1]["input_digest"] = digest(tampered_geom["jobs"][1])
        self.assertRaises(ValueError, validate_plan, tampered_geom)

        tampered_part = deepcopy(map_plan)
        tampered_part["groups"].append(deepcopy(tampered_part["groups"][0]))
        tampered_part["groups"][-1]["group_id"] = "other_group"
        tampered_part["groups"][-1]["partition"] = "holdout"
        for i, v in enumerate(tampered_part["groups"][-1]["variants"]):
            clone = deepcopy(tampered_part["jobs"][i])
            clone["id"] = f"clone-{i}"
            v["job_id"] = clone["id"]
            v["input_digest"] = digest(clone)
            tampered_part["jobs"].append(clone)
        self.assertRaises(ValueError, validate_plan, tampered_part)

    def test_reproducibility_json_roundtrip_examples_and_cli_handoff(self):
        example_path = SIM_DIR / "examples" / "matrix.json"
        civ_example_path = SIM_DIR / "examples" / "matrix-civs.json"
        example_spec = json.loads(example_path.read_text(encoding="utf8"))

        plan_1 = build_plan(example_spec)
        plan_2 = json.loads(json.dumps(plan_1, allow_nan=False))
        self.assertEqual(plan_1, plan_2)
        validate_plan(plan_2)

        batch_doc = batch_document(plan_2)
        self.assertEqual(batch_doc["schema"], "sim.batch.v1")
        self.assertEqual(batch_doc["jobs"], plan_2["jobs"])

        with TemporaryDirectory() as folder:
            root = Path(folder)
            plan_file = root / "plan.json"
            jobs_file = root / "jobs.json"
            results_file = root / "results.json"
            report_file = root / "report.json"
            direct_file = root / "direct.json"
            civ_report_file = root / "civ-report.json"

            with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                matrix_main([
                    "plan",
                    str(example_path),
                    "--output",
                    str(plan_file),
                    "--batch-output",
                    str(jobs_file),
                ])
                batch_main([str(jobs_file), "--workers", "1", "--output", str(results_file)])
                matrix_main([
                    "summarize",
                    str(plan_file),
                    str(results_file),
                    "--output",
                    str(report_file),
                ])
                matrix_main([
                    "run",
                    str(example_path),
                    "--workers",
                    "1",
                    "--output",
                    str(direct_file),
                ])
                matrix_main([
                    "run",
                    str(civ_example_path),
                    "--profile",
                    f"standard={SIM_DIR / 'standard.json'}",
                    "--output",
                    str(civ_report_file),
                ])

            via_batch = json.loads(report_file.read_text(encoding="utf8"))
            direct = json.loads(direct_file.read_text(encoding="utf8"))
            civ_report = json.loads(civ_report_file.read_text(encoding="utf8"))

            # JSON round-trip and exact reproducibility between CLI handoff and direct run.
            self.assertEqual(via_batch, json.loads(json.dumps(via_batch, allow_nan=False)))
            self.assertEqual(via_batch["groups"], direct["groups"])
            self.assertEqual(via_batch["summary"], direct["summary"])
            self.assertEqual(via_batch["by_partition"], direct["by_partition"])
            self.assertEqual(via_batch["by_case"], direct["by_case"])
            self.assertEqual(via_batch["by_map"], direct["by_map"])
            self.assertEqual(via_batch["by_profile"], direct["by_profile"])
            _assert_accounting(self, via_batch["summary"])
            self.assertEqual(via_batch["summary"]["outcomes"]["failed"], 0)
            self.assertEqual(via_batch["summary"]["outcomes"]["missing"], 0)
            self.assertEqual(via_batch["summary"]["outcomes"]["unexpected"], 0)

            _assert_accounting(self, civ_report["summary"])
            self.assertEqual(civ_report["summary"]["outcomes"]["failed"], 0)
            self.assertEqual(civ_report["summary"]["outcomes"]["unexpected"], 0)
            self.assertEqual(civ_report["by_case"]["civ_knights_arena"]["outcomes"]["win"], 2)
            self.assertEqual(civ_report["by_case"]["civ_knights_arena"]["wins_by_side"], {"left": 2})

            # Refuses to overwrite existing output file (exit code 2).
            saved = report_file.read_bytes()
            with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                with self.assertRaises(SystemExit) as exists:
                    matrix_main([
                        "summarize",
                        str(plan_file),
                        str(results_file),
                        "--output",
                        str(report_file),
                    ])
            self.assertEqual(exists.exception.code, 2)
            self.assertEqual(report_file.read_bytes(), saved)

            # Exits 1 when batch results have missing/unexpected rows.
            broken_results = root / "broken-results.json"
            broken_results.write_text(
                json.dumps({"schema": "sim.batch.results.v1", "rows": []}), encoding="utf8"
            )
            with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                with self.assertRaises(SystemExit) as failed:
                    matrix_main(["summarize", str(plan_file), str(broken_results)])
            self.assertEqual(failed.exception.code, 1)


if __name__ == "__main__":
    unittest.main()
