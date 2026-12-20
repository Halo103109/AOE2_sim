"""Offline unit and CLI tests for sim.preflight using bundled and synthetic configs."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from sim import Rules, match
from sim.preflight import SCHEMA, preflight
from sim.rules import digest

SIM_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SIM_DIR.parent
REFERENCE = SIM_DIR / "reference.json"
STANDARD = SIM_DIR / "standard.json"
OPENINGS = SIM_DIR / "openings.json"
COMBINED = SIM_DIR / "combined.json"


def _write_json(path: Path, data: dict) -> Path:
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf8")
    return path


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-E", "-S", "-B", "-m", "sim.preflight", *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


class PreflightTests(unittest.TestCase):
    def setUp(self):
        self.ref_raw = Rules.load(REFERENCE).export()
        self.std_raw = Rules.load(STANDARD).export()
        self.book = match.openings(OPENINGS)

    def test_bundled_reference_standard_and_combined_pass(self):
        """Legacy default book, extended standard rules, and combined systems all pass."""
        r_ref = preflight(REFERENCE, OPENINGS)
        self.assertEqual(r_ref["schema"], SCHEMA)
        self.assertTrue(r_ref["ok"])
        self.assertEqual(r_ref["rules_fingerprint"], Rules.load(REFERENCE).fingerprint)
        self.assertEqual(r_ref["openings_fingerprint"], digest(self.book))
        self.assertEqual(r_ref["civilizations"], [""])
        self.assertEqual(r_ref["terrains"], ["open", "coast", "islands"])
        self.assertEqual(r_ref["summary"], {"total": 3, "passed": 3, "failed": 0, "errors": 0})
        seen_plans = {p for row in r_ref["checks"] for p in row["strategies"]}
        self.assertEqual(seen_plans, set(self.book["plans"]))
        self.assertNotIn("types", r_ref)
        self.assertNotIn("techs", r_ref)

        r_std = preflight(STANDARD, OPENINGS)
        self.assertTrue(r_std["ok"])
        self.assertEqual(r_std["civilizations"], ["agrarian", "cavalry", "maritime"])
        self.assertEqual(r_std["summary"], {"total": 9, "passed": 9, "failed": 0, "errors": 0})
        for civ in ("agrarian", "cavalry", "maritime"):
            civ_rows = [row for row in r_std["checks"] if row["civ"] == civ]
            self.assertEqual([row["terrain"] for row in civ_rows], ["open", "coast", "islands"])
            self.assertEqual({p for row in civ_rows for p in row["strategies"]}, set(self.book["plans"]))

        r_comb = preflight(STANDARD, COMBINED)
        self.assertTrue(r_comb["ok"])
        self.assertEqual(r_comb["openings_fingerprint"], digest(match.openings(COMBINED)))
        self.assertEqual(r_comb["summary"]["total"], 9)
        self.assertEqual(r_comb["summary"]["failed"], 0)

    def test_covers_many_plans_without_cartesian_explosion(self):
        """Seven configured plans cover all plans and terrains in 4 two-seat runs, not 7*7*3."""
        book = deepcopy(self.book)
        for name in ("fast_castle", "water_boom", "tower_push", "turtle"):
            book["plans"][name] = deepcopy(book["plans"]["balanced"])
        report = preflight(Rules.load(REFERENCE), book)
        self.assertTrue(report["ok"])
        self.assertEqual(report["summary"]["total"], 4)
        self.assertEqual({row["terrain"] for row in report["checks"]}, {"open", "coast", "islands"})
        self.assertEqual({p for row in report["checks"] for p in row["strategies"]}, set(book["plans"]))

    def test_cross_file_reference_errors_fail_with_public_reasons(self):
        """Missing types, upgrades, depots, crossing, fallbacks and systems refs fail cleanly."""
        bad_unit = deepcopy(self.book)
        bad_unit["plans"]["rush"]["army"][0] = ["ghost_unit"]
        res_unit = preflight(Rules.load(REFERENCE), bad_unit)
        self.assertFalse(res_unit["ok"])
        self.assertTrue(any("ghost_unit" in msg for msg in res_unit["errors"]))

        bad_tech = deepcopy(self.book)
        bad_tech["upgrades"].append("mythic_tech")
        res_tech = preflight(Rules.load(REFERENCE), bad_tech)
        self.assertFalse(res_tech["ok"])
        self.assertTrue(any("mythic_tech" in msg for msg in res_tech["errors"]))

        bad_depot = deepcopy(self.book)
        bad_depot["depots"]["wood"] = "mill"
        res_depot = preflight(Rules.load(REFERENCE), bad_depot)
        self.assertFalse(res_depot["ok"])
        self.assertTrue(any("mill" in msg and "wood" in msg for msg in res_depot["errors"]))

        bad_fb = deepcopy(self.book)
        bad_fb["fallbacks"] = {"types": {"house": ["missing_hut"]}}
        res_fb = preflight(Rules.load(REFERENCE), bad_fb)
        self.assertFalse(res_fb["ok"])
        self.assertTrue(any("missing_hut" in msg for msg in res_fb["errors"]))

        # Invalid crossing carrier fails even under extended rules where prepare() would substitute.
        bad_crossing = deepcopy(self.book)
        bad_crossing["crossing"] = {"enabled": True, "carrier": "ghost_barge"}
        res_cross = preflight(Rules.load(STANDARD), bad_crossing)
        self.assertFalse(res_cross["ok"])
        self.assertTrue(any("ghost_barge" in msg for msg in res_cross["errors"]))

        # combined.json references monk/mangonel in systems.battlefield, absent from reference.json.
        res_mismatch = preflight(REFERENCE, COMBINED)
        self.assertFalse(res_mismatch["ok"])
        self.assertTrue(any("monk" in msg or "mangonel" in msg for msg in res_mismatch["errors"]))

        # exchange null trade_ship is valid; unknown exchange/harvest/objectives types fail.
        ok_null_ex = deepcopy(self.book)
        ok_null_ex["systems"] = {"exchange": {"trade_ship": None}}
        self.assertTrue(preflight(Rules.load(STANDARD), ok_null_ex)["ok"])

        bad_ex = deepcopy(self.book)
        bad_ex["systems"] = {"exchange": {"trade_ship": "ghost_cog"}}
        res_ex = preflight(Rules.load(STANDARD), bad_ex)
        self.assertFalse(res_ex["ok"])
        self.assertTrue(any("ghost_cog" in msg for msg in res_ex["errors"]))

        bad_hv_cap = deepcopy(self.book)
        bad_hv_cap["systems"] = {
            "harvest": {
                "schema": "sim.harvest.v1",
                "sources": {
                    "forest": {
                        "kind": "wood",
                        "medium": "land",
                        "gatherer_capacities": {"ghost_cutter": 12},
                    }
                },
            }
        }
        res_hv = preflight(Rules.load(REFERENCE), bad_hv_cap)
        self.assertFalse(res_hv["ok"])
        self.assertTrue(any("ghost_cutter" in msg for msg in res_hv["errors"]))

        ratio = {"consumed": 2, "carried": 3, "labor": "consumed"}
        source = bad_hv_cap["systems"]["harvest"]["sources"]["forest"]
        del source["gatherer_capacities"]
        source["yield_ratios"] = {"ghost_woodcutter": ratio}
        invalid = preflight(Rules.load(REFERENCE), bad_hv_cap)
        self.assertFalse(invalid["ok"])
        self.assertTrue(any("yield_ratios" in msg and "ghost_woodcutter" in msg for msg in invalid["errors"]))
        source["yield_ratios"] = {"villager": ratio}
        self.assertTrue(preflight(Rules.load(REFERENCE), bad_hv_cap)["ok"])

        bad_obj = deepcopy(self.book)
        bad_obj["systems"] = {"objectives": {"relic_rules": {"carriers": ["ghost_priest"]}}}
        res_obj = preflight(Rules.load(STANDARD), bad_obj)
        self.assertFalse(res_obj["ok"])
        self.assertTrue(any("ghost_priest" in msg for msg in res_obj["errors"]))

        # site_sources without systems.harvest must fail during setup.
        bad_src = deepcopy(self.book)
        bad_src["site_sources"] = ["berry"] * len(bad_src["sites"])
        res_src = preflight(Rules.load(REFERENCE), bad_src)
        self.assertFalse(res_src["ok"])
        self.assertTrue(all(not row["ok"] and "harvest" in row["reason"] for row in res_src["checks"]))

        # Structurally incomplete book (missing default) fails cleanly without raising KeyError.
        missing_default = deepcopy(self.book)
        del missing_default["default"]
        res_missing = preflight(Rules.load(REFERENCE), missing_default)
        self.assertFalse(res_missing["ok"])
        self.assertTrue(any("default" in msg for msg in res_missing["errors"]))

    def _book_with_harvest_sources(self, sources: dict, farm_sources: dict | None = None) -> dict:
        book = deepcopy(self.book)
        harvest = {"schema": "sim.harvest.v1", "sources": sources}
        if farm_sources is not None:
            harvest["farm_sources"] = farm_sources
        book["systems"] = {"harvest": harvest}
        return book

    def test_harvest_worker_effects_and_growth_civilizations_validation(self):
        """worker_effects (worker/civ/tech) and growth.civilizations must resolve in Rules."""
        std = Rules.load(STANDARD)
        ref = Rules.load(REFERENCE)

        # 1) Valid worker_effects + growth.civilizations pass and keep default combinations.
        valid_book = self._book_with_harvest_sources(
            {
                "farm": {
                    "kind": "food",
                    "medium": "land",
                    "gatherers": ["villager"],
                    "gatherer_capacities": {"villager": 12},
                    "worker_effects": {
                        "villager": {
                            "civilizations": {"agrarian": {"rate": 1.15, "add_capacity": 2}},
                            "technologies": {"wheelbarrow": {"multiply_capacity": 1.25}},
                        }
                    },
                    "growth": {"rate": 0.25, "capacity": 5, "initial": 1, "civilizations": {"agrarian": 1.2}},
                }
            },
            farm_sources={"farm": "farm"},
        )
        ok_res = preflight(std, valid_book)
        self.assertTrue(ok_res["ok"], ok_res)
        self.assertEqual(ok_res["errors"], [])
        self.assertEqual(ok_res["civilizations"], ["agrarian", "cavalry", "maritime"])
        self.assertEqual(ok_res["summary"], {"total": 9, "passed": 9, "failed": 0, "errors": 0})

        # 2) Individual typos/unresolved refs each fail and never return ok.
        cases = [
            (
                std,
                {
                    "forest": {
                        "kind": "wood",
                        "medium": "land",
                        "worker_effects": {"vilager_typo": {"civilizations": {"agrarian": {"rate": 1.1}}}},
                    }
                },
                "systems.harvest.sources.forest.worker_effects",
                "vilager_typo",
            ),
            (
                std,
                {
                    "farm": {
                        "kind": "food",
                        "medium": "land",
                        "worker_effects": {"villager": {"civilizations": {"agraran_typo": {"rate": 1.1}}}},
                    }
                },
                "systems.harvest.sources.farm.worker_effects.villager.civilizations",
                "agraran_typo",
            ),
            (
                std,
                {
                    "farm": {
                        "kind": "food",
                        "medium": "land",
                        "worker_effects": {"villager": {"technologies": {"wheelbarow_typo": {"rate": 1.1}}}},
                    }
                },
                "systems.harvest.sources.farm.worker_effects.villager.technologies",
                "wheelbarow_typo",
            ),
            (
                std,
                {
                    "farm": {
                        "kind": "food",
                        "medium": "land",
                        "growth": {"rate": 0.25, "capacity": 5, "civilizations": {"maritme_typo": 1.2}},
                    }
                },
                "systems.harvest.sources.farm.growth.civilizations",
                "maritme_typo",
            ),
            (
                ref,
                {
                    "farm": {
                        "kind": "food",
                        "medium": "land",
                        "worker_effects": {"villager": {"civilizations": {"agrarian": {"rate": 1.1}}}},
                    }
                },
                "systems.harvest.sources.farm.worker_effects.villager.civilizations",
                "agrarian",
            ),
            (
                ref,
                {
                    "farm": {
                        "kind": "food",
                        "medium": "land",
                        "growth": {"rate": 0.25, "capacity": 5, "civilizations": {"agrarian": 1.2}},
                    }
                },
                "systems.harvest.sources.farm.growth.civilizations",
                "agrarian",
            ),
        ]
        for rules_obj, sources, expected_field, bad_name in cases:
            with self.subTest(field=expected_field, bad=bad_name):
                res = preflight(rules_obj, self._book_with_harvest_sources(sources))
                self.assertFalse(res["ok"])
                self.assertGreaterEqual(res["summary"]["errors"], 1)
                self.assertTrue(
                    any(expected_field in msg and bad_name in msg for msg in res["errors"]),
                    res["errors"],
                )

        # 3) Multiple errors reported together with distinct field names and zero path leaks.
        multi_book = self._book_with_harvest_sources(
            {
                "farm": {
                    "kind": "food",
                    "medium": "land",
                    "worker_effects": {
                        "ghost_worker": {
                            "civilizations": {"ghost_civ": {"rate": 1.1}},
                            "technologies": {"ghost_tech": {"rate": 1.2}},
                        }
                    },
                    "growth": {"rate": 0.2, "capacity": 4, "civilizations": {"ghost_growth_civ": 1.3}},
                }
            },
            farm_sources={"farm": "farm"},
        )
        with TemporaryDirectory() as folder:
            secret = Path(folder) / "hidden_effect_dir"
            secret.mkdir()
            r_path = _write_json(secret / "rules.json", self.std_raw)
            b_path = _write_json(secret / "openings.json", multi_book)
            multi_res = preflight(r_path, b_path)
            self.assertFalse(multi_res["ok"])
            self.assertEqual(multi_res["summary"]["errors"], 4)
            joined = "\n".join(multi_res["errors"])
            for token in (
                "systems.harvest.sources.farm.worker_effects",
                "ghost_worker",
                "systems.harvest.sources.farm.worker_effects.ghost_worker.civilizations",
                "ghost_civ",
                "systems.harvest.sources.farm.worker_effects.ghost_worker.technologies",
                "ghost_tech",
                "systems.harvest.sources.farm.growth.civilizations",
                "ghost_growth_civ",
            ):
                self.assertIn(token, joined)
            serialized = json.dumps(multi_res, ensure_ascii=False)
            self.assertNotIn(str(secret), serialized)
            self.assertNotIn("hidden_effect_dir", serialized)

    def test_worker_effects_unit_disabled_by_one_civ_does_not_false_positive(self):
        """A unit in worker_effects disabled by one civ remains valid in Rules.types."""
        raw = deepcopy(self.std_raw)
        raw["types"]["serf"] = dict(raw["types"]["villager"])
        raw["civilizations"]["agrarian"] = dict(
            raw["civilizations"]["agrarian"],
            disabled=[*raw["civilizations"]["agrarian"].get("disabled", []), "serf"],
        )
        raw["civilizations"]["serfdom"] = {"replacements": {"villager": "serf"}}
        book = self._book_with_harvest_sources(
            {
                "farm": {
                    "kind": "food",
                    "medium": "land",
                    "gatherers": ["villager", "serf"],
                    "gatherer_capacities": {"serf": 12},
                    "worker_effects": {
                        "serf": {
                            "civilizations": {"serfdom": {"rate": 1.15, "add_capacity": 2}},
                            "technologies": {"wheelbarrow": {"rate": 1.1}},
                        }
                    },
                    "growth": {"rate": 0.25, "capacity": 5, "civilizations": {"agrarian": 1.2}},
                }
            },
            farm_sources={"farm": "farm"},
        )
        res = preflight(Rules.from_dict(raw), book)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["errors"], [])
        self.assertEqual(res["civilizations"], ["agrarian", "cavalry", "maritime", "serfdom"])
        self.assertEqual(res["summary"], {"total": 12, "passed": 12, "failed": 0, "errors": 0})

    def test_civilization_disabled_and_legal_substitutions(self):
        """Legal civ substitutions pass while disabled core roles without substitutes fail."""
        raw = deepcopy(self.std_raw)
        raw["types"]["serf"] = dict(raw["types"]["villager"])
        raw["types"]["yurt"] = dict(raw["types"]["house"], cost=[0, 30, 0, 0])
        raw["types"]["eagle_scout"] = dict(
            raw["types"]["scout"],
            group="infantry",
            producer="barracks",
            cost=[20, 0, 50, 0],
        )
        raw["types"]["granary"] = {
            "hp": 700,
            "footprint": 3,
            "accepts": ["food"],
            "shield": 5,
            "age": 1,
            "cost": [0, 110, 0, 0],
            "seconds": 35,
        }
        raw["types"]["storehouse"] = {
            "hp": 800,
            "footprint": 3,
            "accepts": ["wood", "gold", "stone"],
            "shield": 5,
            "age": 1,
            "cost": [0, 125, 0, 0],
            "seconds": 40,
        }
        raw["types"]["farm"]["requires"] = []
        raw["types"]["farm"]["requires_any"] = ["mill", "granary"]
        raw["types"]["knight"]["producers"] = ["barracks"]
        raw["civilizations"] = {
            "nomad": {"free_housing": True, "disabled": ["house", "scout", "eagle_scout", "stable"]},
            "substitutes": {
                "replacements": {"villager": "serf"},
                "disabled": ["house", "scout", "stable", "mill", "lumber_camp", "mining_camp"],
            },
        }
        ok_res = preflight(Rules.from_dict(raw), self.book)
        self.assertTrue(ok_res["ok"], ok_res)

        # Disabled worker without any land gatherer substitute fails only that civ.
        raw_bad_worker = deepcopy(self.std_raw)
        raw_bad_worker["civilizations"]["no_worker"] = {"disabled": ["villager"]}
        res_worker = preflight(Rules.from_dict(raw_bad_worker), self.book)
        self.assertFalse(res_worker["ok"])
        ok_civs = {row["civ"] for row in res_worker["checks"] if row["ok"]}
        bad_rows = [row for row in res_worker["checks"] if not row["ok"]]
        self.assertEqual(ok_civs, {"agrarian", "cavalry", "maritime"})
        self.assertEqual({row["civ"] for row in bad_rows}, {"no_worker"})
        self.assertTrue(all("worker" in row["reason"] for row in bad_rows))

        # Disabled house without free_housing and without an age-1 substitute fails.
        raw_bad_house = deepcopy(self.std_raw)
        raw_bad_house["civilizations"] = {"no_house": {"disabled": ["house"]}}
        res_house = preflight(Rules.from_dict(raw_bad_house), self.book)
        self.assertFalse(res_house["ok"])
        self.assertTrue(all("housing" in row["reason"] for row in res_house["checks"]))

        # Disabled wood depot when base only accepts food fails.
        raw_bad_depot = deepcopy(self.std_raw)
        raw_bad_depot["types"]["town_center"]["accepts"] = ["food"]
        raw_bad_depot["civilizations"] = {"no_wood_dropoff": {"disabled": ["lumber_camp"]}}
        res_depot = preflight(Rules.from_dict(raw_bad_depot), self.book)
        self.assertFalse(res_depot["ok"])
        self.assertTrue(all("wood" in row["reason"] for row in res_depot["checks"]))

        # Disabled island transport fails on islands when crossing is enabled, passes when disabled.
        raw_no_ferry = deepcopy(self.std_raw)
        raw_no_ferry["civilizations"] = {"no_ferry": {"disabled": ["transport"]}}
        res_ferry = preflight(Rules.from_dict(raw_no_ferry), self.book)
        self.assertFalse(res_ferry["ok"])
        by_terrain = {row["terrain"]: row for row in res_ferry["checks"]}
        self.assertTrue(by_terrain["open"]["ok"])
        self.assertTrue(by_terrain["coast"]["ok"])
        self.assertFalse(by_terrain["islands"]["ok"])
        self.assertIn("transport", by_terrain["islands"]["reason"])

        no_crossing = deepcopy(self.book)
        no_crossing["crossing"] = {"enabled": False}
        res_ferry_off = preflight(Rules.from_dict(raw_no_ferry), no_crossing)
        self.assertTrue(res_ferry_off["ok"], res_ferry_off)

    def test_resource_and_gatherer_compatibility(self):
        """Missing opening resources or incompatible gatherers/harvest sources fail."""
        # Worker cannot gather wood while opening labor allocates wood.
        raw_food_only = deepcopy(self.ref_raw)
        raw_food_only["types"]["villager"]["gathers"] = ["food"]
        res_gathers = preflight(Rules.from_dict(raw_food_only), self.book)
        self.assertFalse(res_gathers["ok"])
        self.assertTrue(all("wood" in row["reason"] for row in res_gathers["checks"]))

        # Opening omits all wood sites while age-1 labor allocates wood.
        book_no_wood = deepcopy(self.book)
        book_no_wood["sites"] = [row for row in book_no_wood["sites"] if row[0] != "wood"]
        res_no_wood = preflight(Rules.load(REFERENCE), book_no_wood)
        self.assertFalse(res_no_wood["ok"])
        self.assertTrue(all("wood" in row["reason"] for row in res_no_wood["checks"]))

        # Harvest source gatherer mismatch when civ replaces villager with serf.
        raw_serf = deepcopy(self.std_raw)
        raw_serf["types"]["serf"] = dict(raw_serf["types"]["villager"])
        raw_serf["civilizations"] = {"serfdom": {"replacements": {"villager": "serf"}}}
        book_harvest = deepcopy(self.book)
        book_harvest["systems"] = {"harvest": {"farm_sources": {"farm": "farm"}}}
        book_harvest["site_sources"] = [
            "berry", "berry", "berry",
            "forest", "forest", "forest",
            "gold_vein", "gold_vein", "stone_vein",
            "deep_fish", "deep_fish",
        ]
        res_serf_bad = preflight(Rules.from_dict(raw_serf), book_harvest)
        self.assertFalse(res_serf_bad["ok"])
        self.assertTrue(all("serf" in row["reason"] for row in res_serf_bad["checks"]))

        # Fisher cannot gather food on coast/islands while open terrain has no water.
        raw_bad_fisher = deepcopy(self.ref_raw)
        raw_bad_fisher["types"]["fishing_ship"]["gathers"] = []
        res_fisher = preflight(Rules.from_dict(raw_bad_fisher), self.book)
        self.assertFalse(res_fisher["ok"])
        by_terrain = {row["terrain"]: row for row in res_fisher["checks"]}
        self.assertTrue(by_terrain["open"]["ok"])
        self.assertFalse(by_terrain["coast"]["ok"])
        self.assertFalse(by_terrain["islands"]["ok"])

    def test_zero_commands_and_locked_techs_are_not_failures(self):
        """A dynamic policy issuing 0 orders and currently unresearchable techs both pass."""
        quiet_book = deepcopy(self.book)
        quiet_book["stock"] = [0, 0, 0, 0]
        quiet_book["start"] = []
        quiet_book["develop"] = [[], [], [], []]
        for plan in quiet_book["plans"].values():
            plan["workers"] = [0, 0, 0, 0]
            plan["force"] = [0, 0, 0, 0]
            plan["fish"] = 0
        report = preflight(Rules.load(STANDARD), quiet_book)
        self.assertTrue(report["ok"], report)
        self.assertTrue(all(row["orders"] == [0, 0] for row in report["checks"]))

    def test_missing_files_never_silently_fall_back(self):
        """Missing, empty, or directory inputs fail explicitly without using bundled defaults."""
        with TemporaryDirectory() as folder:
            root = Path(folder)
            missing = root / "missing_secret_rules.json"
            for bad in (None, "", "   ", missing, root):
                with self.assertRaises((ValueError, FileNotFoundError, OSError)):
                    preflight(bad, OPENINGS)
                with self.assertRaises((ValueError, FileNotFoundError, OSError)):
                    preflight(REFERENCE, bad)

    def test_cli_output_exit_codes_and_path_redaction(self):
        """CLI writes new output files, fails non-zero on errors, and never leaks user paths."""
        with TemporaryDirectory() as folder:
            root = Path(folder)
            secret_dir = root / "private_local_profile"
            secret_dir.mkdir()
            rules_file = _write_json(secret_dir / "custom_rules.json", self.std_raw)
            book_file = _write_json(secret_dir / "custom_openings.json", self.book)
            out_file = secret_dir / "report.json"

            # 1) Valid run with --output creates new file and leaks no paths or full rules.
            ok_proc = _run_cli("--rules", str(rules_file), "--openings", str(book_file), "--output", str(out_file))
            self.assertEqual(ok_proc.returncode, 0, ok_proc.stderr)
            stdout_doc = json.loads(ok_proc.stdout)
            file_doc = json.loads(out_file.read_text(encoding="utf8"))
            self.assertEqual(stdout_doc, file_doc)
            self.assertTrue(file_doc["ok"])
            self.assertEqual(file_doc["rules_fingerprint"], Rules.load(rules_file).fingerprint)
            self.assertEqual(file_doc["openings_fingerprint"], digest(self.book))
            for blob in (ok_proc.stdout, ok_proc.stderr, out_file.read_text(encoding="utf8")):
                self.assertNotIn(str(secret_dir), blob)
                self.assertNotIn("custom_rules.json", blob)
                self.assertNotIn("custom_openings.json", blob)
                self.assertNotIn('"town_center"', blob)

            # 2) Existing --output is never overwritten and returns non-zero without path leak.
            original_bytes = out_file.read_bytes()
            dup_proc = _run_cli("--rules", str(rules_file), "--openings", str(book_file), "--output", str(out_file))
            self.assertNotEqual(dup_proc.returncode, 0)
            self.assertEqual(out_file.read_bytes(), original_bytes)
            self.assertNotIn(str(secret_dir), dup_proc.stdout + dup_proc.stderr)

            # 3) Missing file returns non-zero, creates no output file, leaks no path.
            missing_rules = secret_dir / "nope.json"
            missing_out = secret_dir / "should_not_exist.json"
            miss_proc = _run_cli("--rules", str(missing_rules), "--openings", str(book_file), "--output", str(missing_out))
            self.assertNotEqual(miss_proc.returncode, 0)
            self.assertFalse(missing_out.exists())
            self.assertNotIn(str(secret_dir), miss_proc.stdout + miss_proc.stderr)
            self.assertNotIn("nope.json", miss_proc.stdout + miss_proc.stderr)

            # 4) Empty string argument fails instead of falling back to bundled defaults.
            empty_proc = _run_cli("--rules", "", "--openings", str(book_file))
            self.assertNotEqual(empty_proc.returncode, 0)
            self.assertNotIn(str(secret_dir), empty_proc.stdout + empty_proc.stderr)

            # 5) Preflight failure writes report with ok=False and exits 1.
            bad_book = deepcopy(self.book)
            bad_book["upgrades"].append("unknown_tech")
            bad_book_file = _write_json(secret_dir / "bad_openings.json", bad_book)
            fail_out = secret_dir / "fail_report.json"
            fail_proc = _run_cli("--rules", str(rules_file), "--openings", str(bad_book_file), "--output", str(fail_out))
            self.assertEqual(fail_proc.returncode, 1)
            fail_doc = json.loads(fail_out.read_text(encoding="utf8"))
            self.assertFalse(fail_doc["ok"])
            self.assertEqual(fail_doc["rules_fingerprint"], Rules.load(rules_file).fingerprint)
            self.assertEqual(fail_doc["openings_fingerprint"], digest(bad_book))
            self.assertNotIn(str(secret_dir), fail_proc.stdout + fail_proc.stderr)


if __name__ == "__main__":
    unittest.main()
