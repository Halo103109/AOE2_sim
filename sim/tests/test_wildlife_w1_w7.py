"""W1 versioned wildlife release selection and W7 map generation constraints tests.

Public synthetic data only. Never reads or fabricates authentic game DAT/RMS data.
"""
from __future__ import annotations

from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from hashlib import sha256
from io import StringIO
import json
from math import dist, floor
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sim import Grid, Order, Slot, World, batch, converted, preflight, scenario, wildlife
from sim.__main__ import execute as cli_execute, parser as cli_parser
from sim.accounting import summarize
from sim.economy import audit
from sim.map import CARDINAL
from sim.match import Match, openings, play, setup
from sim.per import host_snapshot
from sim.per.host_catalog import Catalog
from sim.per.host_match import Package, ScriptMatch
from sim.per.sources import MappingSource
from sim.rules import Rules, digest
from sim.session import ReplayError, Session
from sim.session.__main__ import main as session_cli
from sim.session.codec import Limits, decode as session_decode, document as session_document
from sim.tests import studio_standin as standin
from sim.tests.test_native_profiles import _mock_native_runtime
from sim.viewer import frame
from sim.viewer.__main__ import generate as viewer_generate, parser as viewer_parser
from tools import rl_training_eligibility as eligibility

SIM = Path(__file__).resolve().parents[1]
RULES = Rules.load(SIM / "standard.json")
REF_RULES = Rules.load(SIM / "reference.json")
BASE = json.loads((SIM / "combined.json").read_text(encoding="utf8"))
DEMO_BOOK = wildlife.opening(BASE)


def _rewrite_release_file(rel_dir: Path, filename: str, mutate_fn) -> None:
    """Mutate one file inside a release dir and optionally re-hash release.json if requested."""
    path = rel_dir / filename
    doc = json.loads(path.read_text(encoding="utf8"))
    mutate_fn(doc)
    raw = (json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf8")
    path.write_bytes(raw)


def _resign_release(rel_dir: Path, *, cascade: bool = False, recompute_summary: bool = False) -> None:
    """Recompute release.json file hashes (and optionally coverage/summary digests)."""
    meta = json.loads((rel_dir / "release.json").read_text(encoding="utf8"))
    wdoc = json.loads((rel_dir / "wildlife.json").read_text(encoding="utf8"))
    wsha = digest(wdoc)
    meta["wildlife_sha256"] = wsha
    if cascade:
        cov = json.loads((rel_dir / "wildlife.coverage.json").read_text(encoding="utf8"))
        cov["wildlife_sha256"] = wsha
        if isinstance(cov.get("sim_verification"), dict) and "wildlife_sha256" in cov["sim_verification"]:
            cov["sim_verification"]["wildlife_sha256"] = wsha
        (rel_dir / "wildlife.coverage.json").write_bytes(
            (json.dumps(cov, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf8")
        )
        if recompute_summary:
            summ = wildlife._recompute_summary(cov, digest(cov))
        else:
            summ = json.loads((rel_dir / "wildlife.summary.json").read_text(encoding="utf8"))
            summ["wildlife_sha256"] = wsha
            summ["coverage_sha256"] = digest(cov)
        (rel_dir / "wildlife.summary.json").write_bytes(
            (json.dumps(summ, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf8")
        )
    meta["files"] = {
        name: sha256((rel_dir / name).read_bytes()).hexdigest()
        for name in sorted(wildlife.RELEASE_FILES)
    }
    raw = (json.dumps(meta, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf8")
    (rel_dir / "release.json").write_bytes(raw)


def _write_synthetic_bot_release(
    parent: Path,
    *,
    rules: Rules = RULES,
    build: int = 999116,
    opening_book=BASE,
    sim_verification="full",
):
    """Construct a public synthetic release matching current AOE2_BOT tools/sim_wildlife.py output.

    Includes mixed RMS + table map audits, resolved includes, file_digests, BOT-style species/alias
    records (with optional unknown alarm_radius + notice), full hunter fields (range/damage/reload),
    and harvest_checks. Synthetic public data only — never real DAT/RMS.
    """
    rules_sha = rules.fingerprint
    rel_sub = f"releases/{build}/bot-wildlife-{rules_sha[:12]}"
    folder = parent / rel_sub
    folder.mkdir(parents=True, exist_ok=True)

    open_groups = [
        {"species": ["sheep", "goat"], "count": 4, "distance": [4, 5], "spread": 1.5, "terrains": ["open"]},
        {"species": "deer", "count": 4, "distance": [11, 16], "spread": 2, "terrains": ["open"]},
        {"species": ["boar", "javelina"], "count": 1, "distance": [10, 14], "spread": 0, "terrains": ["open"]},
        {"species": ["wolf", "jaguar"], "count": 2, "distance": [16, 21], "spread": 2, "terrains": ["open"]},
    ]
    coast_groups = [
        {"species": ["sheep", "goat"], "count": 4, "distance": [4, 5], "spread": 1.5, "terrains": ["coast"]},
        {"species": "deer", "count": 4, "distance": [11, 16], "spread": 2, "terrains": ["coast"]},
    ]
    islands_groups = [
        {"species": ["sheep", "goat"], "count": 4, "distance": [4, 5], "spread": 1.5, "terrains": ["islands"]},
        {"species": "deer", "count": 3, "distance": [7, 10], "spread": 2, "terrains": ["islands"]},
    ]
    all_groups = [*coast_groups, *islands_groups, *open_groups]

    wildlife_doc = {
        "schema": wildlife.SCHEMA,
        "label": f"Build {build} / synthetic-bot-wildlife (uncalibrated)",
        "provenance": {
            "kind": "converted",
            "build": str(build),
            "rules_sha256": rules_sha,
            "note": "Public synthetic BOT converter output for regression testing; uncalibrated.",
        },
        "hunters": {"villager": {"range": 3, "damage": 3, "reload": 2.0}},
        "species": {
            "sheep": {"behavior": "herd", "food": 120, "speed": 0.7, "capture_radius": 4},
            "goat": {"as": "sheep"},
            "deer": {"behavior": "prey", "food": 150, "hp": 6, "speed": 1.2, "flee_distance": 3, "armor": 0},
            "boar": {
                "behavior": "defensive", "food": 300, "hp": 60, "speed": 0.9,
                "attack": 6, "reload": 2, "reach": 0.6, "leash": 12, "armor": 0,
            },
            "javelina": {"as": "boar"},
            "wolf": {
                "behavior": "predator", "hp": 20, "speed": 1.0,
                "attack": 3, "reload": 2, "reach": 0.5, "leash": 8, "sight": 5, "armor": 0,
            },
            "jaguar": {"as": "wolf"},
        },
        "sources": {"sheep": "herd", "deer": "hunt", "boar": "hunt"},
        "replaces": ["herd", "hunt"],
        "groups": all_groups,
    }
    wildlife_sha = digest(wildlife_doc)
    dat_sha = sha256(b"synthetic-bot-dat-116").hexdigest()
    source_sha = sha256(b"synthetic-bot-source-116").hexdigest()
    supplement_sha = sha256(b"synthetic-bot-supplement-116").hexdigest()
    bindings_sha = sha256(b"synthetic-bot-bindings-116").hexdigest()
    opening_sha = digest(opening_book) if opening_book is not None else None

    def rec(val, origin, ref, *, notes=()):
        return {"value": val, "origin": origin, "source_ref": ref, "raw_value": val, "notes": list(notes)}

    species_audit = {
        "sheep": {
            "unit_id": 594, "internal_name": "SHEEP", "behavior": "herd", "alias_of": None,
            "harvest_source": "herd", "civ_variants": {}, "missing_in_civs": [], "aux": {},
            "fields": {
                "food": rec(120, "direct_source", "dat:unit:594.resource_storages"),
                "speed": rec(0.7, "direct_source", "dat:unit:594.speed"),
                "capture_radius": rec(4, "engine_approximation", "supplement:behavior_parameters:sheep.capture_radius"),
            },
        },
        "goat": {
            "unit_id": 1060, "internal_name": "GOAT", "behavior": "herd", "alias_of": "sheep",
            "harvest_source": "herd", "civ_variants": {}, "missing_in_civs": [], "aux": {},
            "alias_resolution": {"canonical": "sheep", "origin": "provable_derivation", "exported_as_alias": True},
            "fields": {
                "food": rec(120, "direct_source", "dat:unit:1060.resource_storages"),
                "speed": rec(0.7, "direct_source", "dat:unit:1060.speed"),
                "capture_radius": rec(4, "engine_approximation", "supplement:behavior_parameters:goat.capture_radius"),
            },
        },
        "deer": {
            "unit_id": 65, "internal_name": "DEER", "behavior": "prey", "alias_of": None,
            "harvest_source": "hunt", "civ_variants": {}, "missing_in_civs": [], "aux": {},
            "fields": {
                "food": rec(150, "direct_source", "dat:unit:65.resource_storages"),
                "speed": rec(1.2, "direct_source", "dat:unit:65.speed"),
                "hp": rec(6, "direct_source", "dat:unit:65.hit_points"),
                "flee_distance": rec(3, "engine_approximation", "supplement:behavior_parameters:deer.flee_distance"),
                "armor": rec(0, "direct_source", "dat:unit:65.type_50.armours.3"),
                "alarm_radius": rec(None, "unknown", "supplement:behavior_parameters:deer.alarm_radius",
                                    notes=("not_in_dat_requires_authorized_supplement",)),
            },
        },
        "boar": {
            "unit_id": 48, "internal_name": "BOAR", "behavior": "defensive", "alias_of": None,
            "harvest_source": "hunt", "civ_variants": {}, "missing_in_civs": [], "aux": {},
            "fields": {
                "food": rec(300, "direct_source", "dat:unit:48.resource_storages"),
                "speed": rec(0.9, "direct_source", "dat:unit:48.speed"),
                "hp": rec(60, "direct_source", "dat:unit:48.hit_points"),
                "attack": rec(6, "direct_source", "dat:unit:48.type_50.attacks.4"),
                "reload": rec(2, "direct_source", "dat:unit:48.type_50.reload_time"),
                "reach": rec(0.6, "engine_approximation", "dat:unit:48.type_50.max_range+collision"),
                "leash": rec(12, "engine_approximation", "supplement:behavior_parameters:boar.leash"),
                "armor": rec(0, "direct_source", "dat:unit:48.type_50.armours.3"),
            },
        },
        "javelina": {
            "unit_id": 822, "internal_name": "JAVELINA", "behavior": "defensive", "alias_of": "boar",
            "harvest_source": "hunt", "civ_variants": {}, "missing_in_civs": [], "aux": {},
            "alias_resolution": {"canonical": "boar", "origin": "provable_derivation", "exported_as_alias": True},
            "fields": {
                "food": rec(300, "direct_source", "dat:unit:822.resource_storages"),
                "speed": rec(0.9, "direct_source", "dat:unit:822.speed"),
                "hp": rec(60, "direct_source", "dat:unit:822.hit_points"),
                "attack": rec(6, "direct_source", "dat:unit:822.type_50.attacks.4"),
                "reload": rec(2, "direct_source", "dat:unit:822.type_50.reload_time"),
                "reach": rec(0.6, "engine_approximation", "dat:unit:822.type_50.max_range+collision"),
                "leash": rec(12, "engine_approximation", "supplement:behavior_parameters:javelina.leash"),
                "armor": rec(0, "direct_source", "dat:unit:822.type_50.armours.3"),
            },
        },
        "wolf": {
            "unit_id": 126, "internal_name": "WOLF", "behavior": "predator", "alias_of": None,
            "harvest_source": None, "civ_variants": {}, "missing_in_civs": [], "aux": {},
            "fields": {
                "hp": rec(20, "direct_source", "dat:unit:126.hit_points"),
                "speed": rec(1.0, "direct_source", "dat:unit:126.speed"),
                "attack": rec(3, "direct_source", "dat:unit:126.type_50.attacks.4"),
                "reload": rec(2, "direct_source", "dat:unit:126.type_50.reload_time"),
                "reach": rec(0.5, "engine_approximation", "dat:unit:126.type_50.max_range+collision"),
                "leash": rec(8, "engine_approximation", "supplement:behavior_parameters:wolf.leash"),
                "sight": rec(5, "direct_source", "dat:unit:126.line_of_sight"),
                "armor": rec(0, "direct_source", "dat:unit:126.type_50.armours.4"),
            },
        },
        "jaguar": {
            "unit_id": 812, "internal_name": "JAGUAR", "behavior": "predator", "alias_of": "wolf",
            "harvest_source": None, "civ_variants": {}, "missing_in_civs": [], "aux": {},
            "alias_resolution": {"canonical": "wolf", "origin": "provable_derivation", "exported_as_alias": True},
            "fields": {
                "hp": rec(20, "direct_source", "dat:unit:812.hit_points"),
                "speed": rec(1.0, "direct_source", "dat:unit:812.speed"),
                "attack": rec(3, "direct_source", "dat:unit:812.type_50.attacks.4"),
                "reload": rec(2, "direct_source", "dat:unit:812.type_50.reload_time"),
                "reach": rec(0.5, "engine_approximation", "dat:unit:812.type_50.max_range+collision"),
                "leash": rec(8, "engine_approximation", "supplement:behavior_parameters:jaguar.leash"),
                "sight": rec(5, "direct_source", "dat:unit:812.line_of_sight"),
                "armor": rec(0, "direct_source", "dat:unit:812.type_50.armours.4"),
            },
        },
    }

    hunters_audit = {
        "villager": {
            "unit_ids": [122, 216],
            "attack_type": "pierce",
            "fields": {
                "range": rec(3, "direct_source", "dat:workers:122+216.type_50.max_range"),
                "damage": rec(3, "engine_approximation", "dat:workers:122+216.type_50.attacks.3"),
                "reload": rec(2.0, "direct_source", "dat:workers:122+216.type_50.reload_time"),
            },
        }
    }

    src_root = parent / "_synthetic_rms_sources"
    inc_root = src_root / "includes"
    inc_root.mkdir(parents=True, exist_ok=True)
    open_rms_path = src_root / "open.rms"
    coast_rms_path = src_root / "coast.rms"
    inc_path = inc_root / "shared_consts.inc"
    open_rms_path.write_text(
        "/* Synthetic public open.rms without includes */\n"
        "#const SYN_SHEEP 594\n"
        "<OBJECTS_GENERATION>\n"
        "create_object SYN_SHEEP { number_of_objects 4 min_distance_to_players 4 max_distance_to_players 5 "
        "group_placement_radius 1.5 set_gaia_object_only set_place_for_every_player }\n",
        encoding="utf8",
    )
    inc_path.write_text("#const SYN_HERD 594\n#const SYN_DEER 65\n", encoding="utf8")
    coast_rms_path.write_text(
        "/* Synthetic public coast.rms with authorized include */\n"
        "#include_drs shared_consts.inc\n"
        "<OBJECTS_GENERATION>\n"
        "if TINY_MAP\n"
        "create_object SYN_HERD { number_of_objects 4 min_distance_to_players 4 max_distance_to_players 5 "
        "group_placement_radius 1.5 set_gaia_object_only set_place_for_every_player }\n"
        "endif\n",
        encoding="utf8",
    )
    open_rms_sha = sha256(open_rms_path.read_bytes()).hexdigest()
    coast_rms_sha = sha256(coast_rms_path.read_bytes()).hexdigest()
    inc_sha = sha256(inc_path.read_bytes()).hexdigest()
    islands_sha = sha256(b"synthetic-islands-table").hexdigest()

    maps_audit = {
        "open": {
            "terrain": "open",
            "source_kind": "rms",
            "source_name": "open.rms",
            "source_sha256": open_rms_sha,
            "file_digests": {"open.rms": open_rms_sha},
            "resolved_includes": [],
            "resolved_defines": {},
            "groups": [
                {
                    "group": g,
                    "source_ref": f"rms:open:open.rms:G{idx}#0",
                    "source_sha256": open_rms_sha,
                    "unit_ids": [594],
                    "species_weights": {"exact_uniform": True},
                    "scaling": None,
                    "field_origins": {
                        "species": "direct_source", "count": "direct_source",
                        "distance": "direct_source", "spread": "direct_source",
                        "repeats": "provable_derivation",
                    },
                    "unmodeled_conditions": [],
                }
                for idx, g in enumerate(open_groups)
            ],
            "neutral_wildlife": [],
            "non_wildlife_objects": 0,
            "notices": [],
            "blockers": [],
        },
        "coast": {
            "terrain": "coast",
            "source_kind": "rms",
            "source_name": "coast.rms",
            "source_sha256": coast_rms_sha,
            "file_digests": {"coast.rms": coast_rms_sha, "shared_consts.inc": inc_sha},
            "resolved_includes": [
                {
                    "directive": "#include_drs",
                    "target": "shared_consts.inc",
                    "resolved": "shared_consts.inc",
                    "sha256": inc_sha,
                }
            ],
            "resolved_defines": {"TINY_MAP": True},
            "groups": [
                {
                    "group": g,
                    "source_ref": f"rms:coast:coast.rms:C{idx}#0",
                    "source_sha256": coast_rms_sha,
                    "unit_ids": [594],
                    "species_weights": {"exact_uniform": True},
                    "scaling": None,
                    "field_origins": {
                        "species": "direct_source", "count": "direct_source",
                        "distance": "direct_source", "spread": "direct_source",
                        "repeats": "provable_derivation",
                    },
                    "unmodeled_conditions": [],
                }
                for idx, g in enumerate(coast_groups)
            ],
            "neutral_wildlife": [],
            "non_wildlife_objects": 0,
            "notices": [],
            "blockers": [],
        },
        "islands": {
            "terrain": "islands",
            "source_kind": "table",
            "source_name": "synthetic_islands.rms",
            "source_sha256": islands_sha,
            "evidence": "synthetic-bot-table:islands",
            "groups": [
                {
                    "group": g,
                    "source_ref": f"table:islands:synthetic_islands.rms#{idx}",
                    "source_sha256": islands_sha,
                    "field_origins": {
                        "species": "direct_source", "count": "direct_source",
                        "distance": "direct_source", "spread": "direct_source",
                    },
                    "unmodeled_conditions": [],
                }
                for idx, g in enumerate(islands_groups)
            ],
            "notices": [],
        },
    }

    if sim_verification == "full":
        sim_v = {
            "available": True,
            "ok": True,
            "rules_fingerprint": rules_sha,
            "wildlife_sha256": wildlife_sha,
            "terrains_checked": [
                {"terrain": t, "reconciliation_ok": True} for t in ("coast", "islands", "open")
            ],
        }
    else:
        sim_v = deepcopy(sim_verification)

    coverage = {
        "schema": wildlife.COVERAGE_SCHEMA,
        "build": build,
        "publishable": True,
        "version_matched": True,
        "calibrated": False,
        "training_eligible": False,
        "meaning": wildlife.COVERAGE_MEANING,
        "source_sha256": source_sha,
        "dat_sha256": dat_sha,
        "rules_sha256": rules_sha,
        "supplement_rules_sha256": rules_sha,
        "supplement_rules_binding": {
            "status": "matched",
            "matched": True,
            "supplement_rules_sha256": rules_sha,
            "target_rules_sha256": rules_sha,
        },
        "bindings_sha256": bindings_sha,
        "supplement_sha256": supplement_sha,
        "opening_sha256": opening_sha,
        "wildlife_sha256": wildlife_sha,
        "required_terrains": ["open", "coast", "islands"],
        "missing_terrains": [],
        "species": species_audit,
        "hunters": hunters_audit,
        "harvest_checks": {"herd": {"role": "herd", "unit_key": "villager"}},
        "maps": maps_audit,
        "blockers": [],
        "notices": ["optional_behavior_field_unknown:deer.alarm_radius"],
        "sim_verification": sim_v,
    }
    summary = wildlife._recompute_summary(coverage, digest(coverage))

    def enc(obj):
        return (json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf8")

    payload = {
        "wildlife.json": enc(wildlife_doc),
        "wildlife.coverage.json": enc(coverage),
        "wildlife.summary.json": enc(summary),
    }
    meta = {
        "schema": wildlife.RELEASE_SCHEMA,
        "build": build,
        "calibrated": False,
        "training_eligible": False,
        "rules_sha256": rules_sha,
        "source_sha256": source_sha,
        "dat_sha256": dat_sha,
        "wildlife_sha256": wildlife_sha,
        "files": {k: sha256(v).hexdigest() for k, v in sorted(payload.items())},
    }
    payload[wildlife.MANIFEST] = enc(meta)
    for name, raw in payload.items():
        (folder / name).write_bytes(raw)
    pin = converted.pin_for_release(
        folder,
        rules,
        opening_book=opening_book,
        rms_sources={
            "open": open_rms_path,
            "coast": {"path": coast_rms_path, "includes_dir": inc_root},
        },
        relative_path=rel_sub,
        label=wildlife_doc["label"],
    )
    return folder, pin


def _reachable(w: World, owner: int) -> set[tuple[int, int]]:
    unit = next(u for u in w.units.values() if u.owner == owner and u.kind == "villager")
    start = (floor(unit.x), floor(unit.y))
    seen, stack = {start}, [start]
    while stack:
        x, y = stack.pop()
        for dx, dy in CARDINAL:
            cell = (x + dx, y + dy)
            if cell not in seen and w.grid.open(*cell, "land"):
                seen.add(cell)
                stack.append(cell)
    return seen


class W1VersionedRelease(unittest.TestCase):
    def test_production_wildlife_digests_table_is_empty_and_live_pins_untouched(self):
        self.assertEqual(converted.WILDLIFE_DIGESTS, {})
        self.assertEqual(converted.LIVE, "02d7d0dd0c1b8c9a21fe63f88185b1c8cf659e550277a1bf2e76cb50d5c27c82")
        self.assertEqual(converted.BOOK, "acc8b1d5bf26dac995cdbe29312482e86eadbf95865c295b182a99d545299209")
        self.assertEqual(converted.INDEX, "3f449ea2eab25f0898f4e864afb0fd08cb6658043a4670b9536f9c80bab3e692")
        self.assertEqual(converted.CIVS, "37727884d5c54799dfc85f7bb53a41ba5564a61e8b48c17ef3f2efc5cb2c10d5")
        self.assertEqual(converted.WEAPONS, "8e848f75c99d9583407997719b17aaf6ae367d99aa3a89d4866a6988414f51a0")

    def test_release_manifest_coverage_positive_and_negative_cases(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            rel_dir, pin = standin.write_wildlife_release(root)

            # Unpinned candidate release is rejected by default (require_verified=True).
            with self.assertRaisesRegex(ValueError, "未核验"):
                wildlife.load_release(rel_dir, rules=RULES)
            with self.assertRaisesRegex(ValueError, "未核验"):
                wildlife.resolve(rel_dir, rules=RULES)
            with self.assertRaisesRegex(ValueError, "未核验"):
                wildlife.resolve(rel_dir / "release.json", rules=RULES)
            with self.assertRaisesRegex(ValueError, "未核验"):
                wildlife.resolve(rel_dir / "wildlife.json", rules=RULES)

            # Inspectable read-only with require_verified=False, still marked verified=False.
            inspected = wildlife.load_release(rel_dir, rules=RULES, require_verified=False)
            self.assertFalse(inspected.verified)
            self.assertFalse(inspected.calibrated)
            self.assertFalse(inspected.training_eligible)
            self.assertNotIn("release", inspected.profile["provenance"])

            # Pinned release passes and binds verified=True, calibrated=False, training_eligible=False.
            with standin.pinned(wildlife_pin=pin):
                for target in (rel_dir, rel_dir / "release.json", rel_dir / "wildlife.json"):
                    with self.subTest(target=target.name):
                        loaded = wildlife.load_release(target, rules=RULES)
                        self.assertTrue(loaded.verified)
                        self.assertFalse(loaded.calibrated)
                        self.assertFalse(loaded.training_eligible)
                        self.assertEqual(loaded.rules_sha256, RULES.fingerprint)
                        self.assertEqual(loaded.release_sha256, pin.release_sha256)
                        self.assertIn("release", loaded.profile["provenance"])
                        book = wildlife.opening(BASE, target, rules=RULES)
                        w, _ = setup(Match(limit_s=6), seed=1, rules=RULES, book=book)
                        audit(w)
                        rep = w.systems.wildlife.report(w)
                        self.assertTrue(rep["verified"])
                        self.assertFalse(rep["calibrated"])
                        self.assertFalse(rep["training_eligible"])

                # Cross-version rules rejected even when release is valid for standard.json.
                with self.assertRaisesRegex(ValueError, "规则指纹不符"):
                    wildlife.load_release(rel_dir, rules=REF_RULES)

                # Empty path, whitespace, nonexistent, empty directory, extra file, symlink.
                for bad in ("", "   ", root / "does-not-exist"):
                    with self.subTest(bad=bad), self.assertRaises((ValueError, FileNotFoundError)):
                        wildlife.resolve(bad, rules=RULES)
                empty_dir = root / "empty"
                empty_dir.mkdir()
                with self.assertRaisesRegex(ValueError, "release.json"):
                    wildlife.load_release(empty_dir, rules=RULES)

                # Extra unlisted file in release dir rejected.
                extra_file = rel_dir / "extra.txt"
                extra_file.write_text("stray", encoding="utf8")
                with self.assertRaisesRegex(ValueError, "未登记|不完整"):
                    wildlife.load_release(rel_dir, rules=RULES)
                extra_file.unlink()

                # Symlink release dir rejected.
                link_dir = root / "link-release"
                link_dir.symlink_to(rel_dir)
                with self.assertRaisesRegex(ValueError, "符号链接"):
                    wildlife.load_release(link_dir, rules=RULES)
                link_dir.unlink()

                # Tamper each release artifact and verify rejection.
                originals = {p.name: p.read_bytes() for p in rel_dir.iterdir()}
                for fname in ("wildlife.json", "wildlife.coverage.json", "wildlife.summary.json"):
                    with self.subTest(tampered=fname):
                        (rel_dir / fname).write_bytes(originals[fname] + b" ")
                        with self.assertRaisesRegex(ValueError, "摘要"):
                            wildlife.load_release(rel_dir, rules=RULES)
                        (rel_dir / fname).write_bytes(originals[fname])

                # Missing coverage file rejected.
                (rel_dir / "wildlife.coverage.json").unlink()
                with self.assertRaisesRegex(ValueError, "不完整"):
                    wildlife.load_release(rel_dir, rules=RULES)
                (rel_dir / "wildlife.coverage.json").write_bytes(originals["wildlife.coverage.json"])

                # Re-signed release with different content (including synchronized coverage/summary) still fails pin check.
                _rewrite_release_file(rel_dir, "wildlife.json", lambda d: d["species"]["wolf"].update(speed=1.15))
                _rewrite_release_file(
                    rel_dir,
                    "wildlife.coverage.json",
                    lambda c: (
                        c["species"]["wolf"]["fields"]["speed"].update(value=1.15),
                        c["species"]["jaguar"]["fields"]["speed"].update(value=1.15),
                    ),
                )
                _resign_release(rel_dir, cascade=True, recompute_summary=True)
                with self.assertRaisesRegex(ValueError, "摘要"):
                    wildlife.load_release(rel_dir, rules=RULES)
                for name, raw in originals.items():
                    (rel_dir / name).write_bytes(raw)

            # Negative coverage / summary / manifest qualification invariants (checked even with require_verified=False).
            neg_cases = [
                ("calibrated_true_manifest", lambda d: _rewrite_release_file(d, "release.json", lambda m: m.update(calibrated=True))),
                ("training_true_manifest", lambda d: _rewrite_release_file(d, "release.json", lambda m: m.update(training_eligible=True))),
                ("coverage_unpublishable", lambda d: (
                    _rewrite_release_file(d, "wildlife.coverage.json", lambda c: c.update(publishable=False)),
                    _resign_release(d),
                )),
                ("coverage_unmatched", lambda d: (
                    _rewrite_release_file(d, "wildlife.coverage.json", lambda c: c.update(version_matched=False)),
                    _resign_release(d),
                )),
                ("coverage_blockers", lambda d: (
                    _rewrite_release_file(d, "wildlife.coverage.json", lambda c: c.update(blockers=[{"code": "x"}])),
                    _resign_release(d),
                )),
                ("coverage_missing_terrain", lambda d: (
                    _rewrite_release_file(d, "wildlife.coverage.json", lambda c: c.update(missing_terrains=["islands"])),
                    _resign_release(d),
                )),
                ("coverage_training_true", lambda d: (
                    _rewrite_release_file(d, "wildlife.coverage.json", lambda c: c.update(training_eligible=True)),
                    _resign_release(d),
                )),
                ("summary_digest_mismatch", lambda d: (
                    _rewrite_release_file(d, "wildlife.summary.json", lambda s: s.update(coverage_sha256="0" * 64)),
                    _resign_release(d),
                )),
                ("summary_binding_unmatched", lambda d: (
                    _rewrite_release_file(d, "wildlife.summary.json", lambda s: s.update(rules_binding_status="mismatch")),
                    _resign_release(d),
                )),
                ("wildlife_kind_illustrative", lambda d: (
                    _rewrite_release_file(d, "wildlife.json", lambda w: w.update(provenance={"kind": "illustrative"})),
                    _resign_release(d),
                )),
            ]
            for label, mutator in neg_cases:
                with self.subTest(neg=label):
                    cdir = root / f"neg-{label}"
                    rdir, _ = standin.write_wildlife_release(cdir)
                    mutator(rdir)
                    with self.assertRaises(ValueError):
                        wildlife.load_release(rdir, rules=RULES, require_verified=False)

    def test_unified_entry_points_cli_viewer_preflight_batch_session_and_eligibility(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            standin.write(root)
            rel_dir, pin = standin.write_wildlife_release(root)
            wrong_rel, _ = standin.write_wildlife_release(
                root, rules=REF_RULES, relative_path="releases/999113/wrong-ref"
            )
            base_book_path = root / "combined.json"
            base_book_path.write_text(json.dumps(BASE), encoding="utf8")

            # 1. CLI empty string --wildlife "" is explicitly rejected (no silent demo fallback).
            empty_proc = subprocess.run(
                [sys.executable, "-E", "-S", "-B", "-X", "utf8", "-m", "sim", "match",
                 "--rules", str(SIM / "standard.json"), "--openings", str(base_book_path),
                 "--wildlife", "", "--seconds", "2", "--stdout-only"],
                capture_output=True, text=True, encoding="utf-8", check=False,
            )
            self.assertNotEqual(empty_proc.returncode, 0)
            self.assertTrue(empty_proc.stderr.strip())

            # Unverified release dir rejected by unmodified CLI process.
            unver_proc = subprocess.run(
                [sys.executable, "-E", "-S", "-B", "-X", "utf8", "-m", "sim", "match",
                 "--rules", str(SIM / "standard.json"), "--openings", str(base_book_path),
                 "--wildlife", str(rel_dir), "--seconds", "2", "--stdout-only"],
                capture_output=True, text=True, encoding="utf-8", check=False,
            )
            self.assertNotEqual(unver_proc.returncode, 0)
            self.assertIn("未核验", unver_proc.stderr)

            # Explicit demo modes (--wildlife, --wildlife demo, --wildlife illustrative) succeed.
            for argv_tail in (["--wildlife"], ["--wildlife", "demo"], ["--wildlife", "illustrative"]):
                args = cli_parser().parse_args([
                    "match", "--rules", str(SIM / "standard.json"), "--openings", str(base_book_path),
                    "--seconds", "2", "--seed", "1", *argv_tail,
                ])
                res = cli_execute(args)
                self.assertEqual(res["systems"]["wildlife"]["provenance"]["kind"], "illustrative")
                self.assertFalse(res["systems"]["wildlife"]["verified"])
                self.assertFalse(res["systems"]["wildlife"]["training_eligible"])

            # 2. With pinned stand-in release, all entry points accept verified release and reject bad ones.
            with standin.pinned(wildlife_pin=pin):
                pair = converted.load("match", root)
                arena_pair = converted.load("arena", root)

                # CLI match via converted pair + explicit release / converted / illustrative.
                args_conv = cli_parser().parse_args([
                    "match", "--rules", str(pair.rules_path), "--openings", str(pair.options_path),
                    "--seconds", "4", "--seed", "3", "--wildlife", "converted",
                ])
                res_conv = cli_execute(args_conv, pair=pair)
                self.assertTrue(res_conv["systems"]["wildlife"]["verified"])
                self.assertFalse(res_conv["systems"]["wildlife"]["calibrated"])
                self.assertFalse(res_conv["systems"]["wildlife"]["training_eligible"])

                # Viewer match with verified release vs wrong release.
                v_args = viewer_parser().parse_args([
                    "match", "--rules", str(pair.rules_path), "--openings", str(pair.options_path),
                    "--seconds", "4", "--seed", "3", "--wildlife", str(rel_dir),
                ])
                v_rec = viewer_generate(v_args, pair=pair)
                self.assertTrue(v_rec["frames"])
                self.assertTrue(v_rec["frames"][0]["views"]["ref"]["wildlife"])

                v_bad = viewer_parser().parse_args([
                    "match", "--rules", str(pair.rules_path), "--openings", str(pair.options_path),
                    "--seconds", "4", "--seed", "3", "--wildlife", str(wrong_rel),
                ])
                with self.assertRaisesRegex(ValueError, "规则指纹不符"):
                    viewer_generate(v_bad, pair=pair)

                # Preflight with verified release, demo, wrong release, and empty string.
                pf_ok = preflight.preflight(RULES, BASE, wildlife=rel_dir)
                self.assertTrue(pf_ok["ok"], pf_ok)
                self.assertTrue(pf_ok["wildlife"]["verified"])
                self.assertFalse(pf_ok["wildlife"]["calibrated"])
                self.assertFalse(pf_ok["wildlife"]["training_eligible"])
                self.assertEqual(pf_ok["wildlife"]["release_sha256"], pin.release_sha256)

                pf_demo = preflight.preflight(RULES, BASE, wildlife="illustrative")
                self.assertTrue(pf_demo["ok"], pf_demo)
                self.assertFalse(pf_demo["wildlife"]["verified"])

                pf_wrong = preflight.preflight(RULES, BASE, wildlife=wrong_rel)
                self.assertFalse(pf_wrong["ok"])
                self.assertFalse(pf_wrong["wildlife"]["verified"])
                self.assertTrue(pf_wrong["errors"])

                with self.assertRaises(ValueError):
                    preflight.preflight(RULES, BASE, wildlife="")

                # Batch jobs with verified release, demo, wrong release, empty string.
                cfg = dict(limit_s=4, hz=2, interval=2)
                b_res = batch.run_batch([
                    dict(id="rel_ok", mode="match", seed=1, config=cfg, book=BASE, wildlife=str(rel_dir)),
                    dict(id="demo_ok", mode="match", seed=1, config=cfg, book=BASE, wildlife="illustrative"),
                    dict(id="rel_wrong", mode="match", seed=1, config=cfg, book=BASE, wildlife=str(wrong_rel)),
                    dict(id="rel_empty", mode="match", seed=1, config=cfg, book=BASE, wildlife=""),
                    dict(id="arena_bad", mode="arena", seed=1, config=dict(left="knight:1", right="pikeman:1"),
                         wildlife="illustrative"),
                ], rules=RULES)
                b_rows = {r["id"]: r for r in b_res["rows"]}
                self.assertEqual(b_rows["rel_ok"]["status"], "ok")
                self.assertTrue(b_rows["rel_ok"]["result"]["systems"]["wildlife"]["verified"])
                self.assertEqual(b_rows["demo_ok"]["status"], "ok")
                self.assertFalse(b_rows["demo_ok"]["result"]["systems"]["wildlife"]["verified"])
                for bad_id in ("rel_wrong", "rel_empty", "arena_bad"):
                    self.assertEqual(b_rows[bad_id]["status"], "unsupported", b_rows[bad_id])

                # converted.bind_jobs binds verified wildlife and rejects bad/unverified wildlife.
                bound = converted.bind_jobs([
                    dict(id="c1", mode="match", seed=1, config=cfg, wildlife="converted"),
                    dict(id="c2", mode="match", seed=1, config=cfg, wildlife="illustrative"),
                ], pair, arena_pair)
                self.assertNotIn("wildlife", bound[0])
                self.assertIn("release", bound[0]["book"]["systems"]["wildlife"]["provenance"])
                self.assertEqual(bound[1]["book"]["systems"]["wildlife"]["provenance"]["kind"], "illustrative")
                with self.assertRaises(ValueError):
                    converted.bind_jobs([dict(id="bad", mode="match", seed=1, config=cfg, wildlife=str(wrong_rel))],
                                        pair, arena_pair)

                # Session CLI + save/load/fork + tampered release archive + rl_training_eligibility.
                out_ok = root / "verified.session.json"
                with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                    session_cli([
                        "new", "match", str(out_ok), "--rules", str(SIM / "standard.json"),
                        "--book", str(base_book_path), "--wildlife", str(rel_dir), "--seed", "5",
                    ])
                sess = Session.load(out_ok)
                sess.control(manual=(1, 2))
                sess.step({1: [], 2: []})
                blob = sess.dumps()
                reloaded = Session.loads(blob)
                self.assertEqual(reloaded.checksum, sess.checksum)
                forked = reloaded.fork()
                sess.step({1: [], 2: []})
                forked.step({1: [], 2: []})
                self.assertEqual(forked.checksum, sess.checksum)
                self.assertTrue(forked.referee_report()["systems"]["wildlife"]["verified"])
                self.assertFalse(forked.referee_report()["systems"]["wildlife"]["training_eligible"])

                # Export learning evidence -> training_eligible stays False and verify() passes.
                ev = eligibility.export(forked.dumps(), family="public-standin-w1")
                self.assertFalse(ev["referee"]["training_eligible"])
                self.assertEqual(eligibility.verify(ev, forked.dumps(), family="public-standin-w1"), [])

                # Tamper release_sha256 in saved archive -> ReplayError on load.
                limits = Limits()
                env = session_decode(blob, limits)
                tampered = deepcopy(env["payload"])
                tampered["start"]["book"]["systems"]["wildlife"]["provenance"]["release"]["release_sha256"] = "0" * 64
                with self.assertRaises(ReplayError):
                    Session.loads(session_document(tampered, limits))

                # Tamper a species value in a verified archive -> config_sha256 mismatch -> ReplayError.
                tampered_sp = deepcopy(env["payload"])
                tampered_sp["start"]["book"]["systems"]["wildlife"]["species"]["wolf"]["hp"] = 99
                with self.assertRaises(ReplayError):
                    Session.loads(session_document(tampered_sp, limits))

                # PER host_snapshot round-trip and tamper check on verified release.
                verified_book = wildlife.opening(BASE, rel_dir, rules=RULES)
                pkg = Package(MappingSource({"ai.per": b"(defrule (true) => (do-nothing))"}), "ai.per")
                cat = Catalog(RULES)
                sm = ScriptMatch(Match(limit_s=16), {1: pkg, 2: pkg}, catalog=cat, book=verified_book, seed=3)
                sm.step()
                snap = host_snapshot.dumps(sm)
                restored_sm = host_snapshot.loads(
                    ScriptMatch(Match(limit_s=16), {1: pkg, 2: pkg}, catalog=cat, book=verified_book, seed=3),
                    snap,
                )
                sm.step()
                restored_sm.step()
                self.assertEqual(restored_sm._game.checksum, sm._game.checksum)

            # Outside standin.pinned() (empty WILDLIFE_DIGESTS), loading the verified-release archive fails closed.
            with self.assertRaises(ReplayError):
                Session.loads(blob)

    def test_forged_release_block_in_standalone_file_is_rejected(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            rel_dir, pin = standin.write_wildlife_release(root)
            forged = wildlife.load()
            # Incomplete release dict (missing groups/sources/replaces digests) is rejected immediately.
            incomplete = deepcopy(forged)
            incomplete["provenance"] = dict(
                kind="converted",
                build=str(pin.build),
                rules_sha256=RULES.fingerprint,
                release=dict(
                    schema=wildlife.RELEASE_SCHEMA,
                    build=pin.build,
                    release_sha256=pin.release_sha256,
                    wildlife_sha256=pin.wildlife_sha256,
                    wildlife_file_sha256=pin.wildlife_file_sha256,
                    coverage_sha256=pin.coverage_sha256,
                    coverage_file_sha256=pin.coverage_file_sha256,
                    summary_file_sha256=pin.summary_file_sha256,
                    dat_sha256=pin.dat_sha256,
                    source_sha256=pin.source_sha256,
                    calibrated=False,
                    training_eligible=False,
                ),
            )
            with self.assertRaisesRegex(ValueError, "missing required fields"):
                wildlife.opening(BASE, incomplete, rules=RULES)

            # Complete forged release dict (wrong label/note/species vs pinned wildlife_sha256) is rejected.
            forged["provenance"] = dict(
                kind="converted",
                build=str(pin.build),
                rules_sha256=RULES.fingerprint,
                release=dict(
                    schema=wildlife.RELEASE_SCHEMA,
                    build=pin.build,
                    release_sha256=pin.release_sha256,
                    wildlife_sha256=pin.wildlife_sha256,
                    wildlife_file_sha256=pin.wildlife_file_sha256,
                    coverage_sha256=pin.coverage_sha256,
                    coverage_file_sha256=pin.coverage_file_sha256,
                    summary_file_sha256=pin.summary_file_sha256,
                    dat_sha256=pin.dat_sha256,
                    source_sha256=pin.source_sha256,
                    groups_sha256=pin.groups_sha256,
                    sources_sha256=pin.sources_sha256,
                    replaces_sha256=pin.replaces_sha256,
                    rms_reference_audit=pin.rms_reference_audit,
                    calibrated=False,
                    training_eligible=False,
                ),
            )
            # Without pin in WILDLIFE_DIGESTS -> rejected (digest mismatch against release binding).
            with self.assertRaisesRegex(ValueError, "摘要不符|未核验"):
                wildlife.opening(BASE, forged, rules=RULES)
            # Even with matching content copied verbatim from release, missing pin is rejected as 未核验.
            exact_doc = wildlife.load_release(rel_dir, rules=RULES, pin=pin).profile
            with self.assertRaisesRegex(ValueError, "未核验"):
                wildlife.opening(BASE, exact_doc, rules=RULES)
            # Even WITH pin in WILDLIFE_DIGESTS, altered species/label causes digest mismatch -> rejected.
            with standin.pinned(wildlife_pin=pin):
                with self.assertRaisesRegex(ValueError, "摘要不符"):
                    wildlife.opening(BASE, forged, rules=RULES)

    def test_full_release_config_binding_rejects_groups_sources_replaces_mutations(self):
        """Mutating ONLY groups (including clearing), sources, or replaces cannot keep verified status."""
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            standin.write(root)
            rel_dir, pin = standin.write_wildlife_release(root)
            base_book_path = root / "combined.json"
            base_book_path.write_text(json.dumps(BASE), encoding="utf8")

            with standin.pinned(wildlife_pin=pin):
                pair = converted.load("match", root)
                arena_pair = converted.load("arena", root)
                resolved = wildlife.resolve(rel_dir, rules=RULES)
                self.assertTrue(resolved.verified)
                self.assertFalse(resolved.calibrated)
                self.assertFalse(resolved.training_eligible)

                # Untampered control evidence across direct API, CLI, batch, preflight, Session, viewer.
                clean_prof_path = root / "clean_profile.json"
                clean_prof_path.write_text(json.dumps(resolved.profile), encoding="utf8")
                clean_resolved = wildlife.resolve(resolved.profile, rules=RULES)
                self.assertTrue(clean_resolved.verified)
                clean_book = wildlife.opening(BASE, resolved, rules=RULES)
                clean_w, _ = setup(Match(limit_s=4), seed=3, rules=RULES, book=clean_book)
                self.assertTrue(clean_w.systems.wildlife.verified)
                self.assertFalse(clean_w.systems.wildlife.card()["calibrated"])
                self.assertFalse(clean_w.systems.wildlife.card()["training_eligible"])

                def mutate_groups_clear(d):
                    d["groups"] = []

                def mutate_groups_edit(d):
                    d["groups"][0]["count"] = 2

                def mutate_groups_delete(d):
                    del d["groups"]

                def mutate_sources_remap(d):
                    d["sources"]["deer"] = "herd"

                def mutate_sources_clear(d):
                    d["sources"] = {}

                def mutate_replaces_clear(d):
                    d["replaces"] = []

                def mutate_replaces_partial(d):
                    d["replaces"] = ["herd"]

                mutations = [
                    ("groups_clear", mutate_groups_clear),
                    ("groups_edit", mutate_groups_edit),
                    ("groups_delete", mutate_groups_delete),
                    ("sources_remap", mutate_sources_remap),
                    ("sources_clear", mutate_sources_clear),
                    ("replaces_clear", mutate_replaces_clear),
                    ("replaces_partial", mutate_replaces_partial),
                ]

                for name, mutator in mutations:
                    with self.subTest(mutation=name):
                        bad_prof = deepcopy(resolved.profile)
                        mutator(bad_prof)
                        bad_path = root / f"tampered_{name}.json"
                        bad_path.write_text(json.dumps(bad_prof), encoding="utf8")

                        # 1. Direct API (with rules and without rules).
                        with self.assertRaises(ValueError):
                            wildlife.resolve(bad_prof, rules=RULES)
                        with self.assertRaises(ValueError):
                            wildlife.resolve(bad_prof)
                        with self.assertRaises(ValueError):
                            wildlife.resolve(bad_path, rules=RULES)
                        with self.assertRaises(ValueError):
                            wildlife.opening(BASE, bad_prof, rules=RULES)
                        with self.assertRaises(ValueError):
                            wildlife.opening(BASE, bad_prof)
                        with self.assertRaises(ValueError):
                            wildlife.opening(BASE, bad_path, rules=RULES)

                        # Mutated ResolvedWildlife / WildlifeRelease wrapper in-place also rejected.
                        bad_res = wildlife.resolve(rel_dir, rules=RULES)
                        mutator(bad_res.profile)
                        with self.assertRaises(ValueError):
                            wildlife.resolve(bad_res, rules=RULES)
                        with self.assertRaises(ValueError):
                            wildlife.opening(BASE, bad_res, rules=RULES)
                        bad_rel_obj = wildlife.load_release(rel_dir, rules=RULES)
                        mutator(bad_rel_obj.profile)
                        with self.assertRaises(ValueError):
                            wildlife.resolve(bad_rel_obj, rules=RULES)

                        # 2. Preflight.
                        pf = preflight.preflight(RULES, BASE, wildlife=bad_path)
                        self.assertFalse(pf["ok"])
                        self.assertFalse(pf["wildlife"]["verified"])

                        # 3. CLI match (in-process execute + viewer + session CLI).
                        args = cli_parser().parse_args([
                            "match", "--rules", str(SIM / "standard.json"), "--openings", str(base_book_path),
                            "--seconds", "2", "--seed", "1", "--wildlife", str(bad_path),
                        ])
                        with self.assertRaises(ValueError):
                            cli_execute(args)
                        v_args = viewer_parser().parse_args([
                            "match", "--rules", str(SIM / "standard.json"), "--openings", str(base_book_path),
                            "--seconds", "2", "--seed", "1", "--wildlife", str(bad_path),
                        ])
                        with self.assertRaises(ValueError):
                            viewer_generate(v_args)
                        out_sess = root / f"sess_{name}.json"
                        with redirect_stdout(StringIO()), redirect_stderr(StringIO()), self.assertRaises(SystemExit) as ctx:
                            session_cli([
                                "new", "match", str(out_sess), "--rules", str(SIM / "standard.json"),
                                "--book", str(base_book_path), "--wildlife", str(bad_path),
                            ])
                        self.assertEqual(ctx.exception.code, 2)
                        self.assertFalse(out_sess.exists())

                        # 4. Batch (inline dict, path, and converted.bind_jobs).
                        cfg = dict(limit_s=4, hz=2, interval=2)
                        b_res = batch.run_batch([
                            dict(id="dict_bad", mode="match", seed=1, config=cfg, book=BASE, wildlife=bad_prof),
                            dict(id="path_bad", mode="match", seed=1, config=cfg, book=BASE, wildlife=str(bad_path)),
                        ], rules=RULES)
                        for row in b_res["rows"]:
                            self.assertEqual(row["status"], "unsupported", row)
                        with self.assertRaises(ValueError):
                            converted.bind_jobs(
                                [dict(id="bind_bad", mode="match", seed=1, config=cfg, wildlife=str(bad_path))],
                                pair,
                                arena_pair,
                            )

                # Even if provenance.release is stripped after modifying groups, verified MUST be False.
                stripped = deepcopy(resolved.profile)
                stripped["groups"] = []
                del stripped["provenance"]["release"]
                res_stripped = wildlife.resolve(stripped, rules=RULES)
                self.assertFalse(res_stripped.verified)
                with self.assertRaises(ValueError):
                    wildlife.resolve(stripped, rules=RULES, require_verified=True)
                book_stripped = wildlife.opening(BASE, stripped, rules=RULES)
                w_stripped, _ = setup(Match(limit_s=4), seed=1, rules=RULES, book=book_stripped)
                self.assertFalse(w_stripped.systems.wildlife.verified)

                # Stripping provenance.release on a ResolvedWildlife marked verified=True fails closed.
                inconsistent_res = wildlife.resolve(rel_dir, rules=RULES)
                del inconsistent_res.profile["provenance"]["release"]
                with self.assertRaises(ValueError):
                    wildlife.resolve(inconsistent_res, rules=RULES)

                # Release-bound profile passed without Rules is rejected fail-closed.
                with self.assertRaises(ValueError):
                    wildlife.resolve(resolved.profile)
                with self.assertRaises(ValueError):
                    wildlife.opening(BASE, resolved.profile)

    def test_derived_opening_binding_rejects_book_tampering_across_api_cli_batch_session_and_snapshot(self):
        """Mutating derived book groups/harvest/sites/opening binding fails closed across all paths."""
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            rel_dir, pin = standin.write_wildlife_release(root)

            with standin.pinned(wildlife_pin=pin):
                good_book = wildlife.opening(BASE, rel_dir, rules=RULES)
                ob = good_book["systems"]["wildlife"]["provenance"]["opening"]
                self.assertEqual(ob["schema"], wildlife.OPENING_SCHEMA)
                self.assertEqual(ob["rule"], wildlife.OPENING_RULE)
                self.assertEqual(ob["base_opening_sha256"], digest(BASE))
                self.assertEqual(ob["groups_sha256"], pin.groups_sha256)
                self.assertEqual(ob["sources_sha256"], pin.sources_sha256)
                self.assertEqual(ob["replaces_sha256"], pin.replaces_sha256)

                # Positive evidence: normal unmodified derived opening works everywhere with verified=True.
                good_book_path = root / "good_derived_book.json"
                good_book_path.write_text(json.dumps(good_book), encoding="utf8")
                good_sess = Session.match(Match(limit_s=24), seed=7, rules=RULES, book=good_book, manual=(1, 2))
                good_sess.step({1: [], 2: []})
                good_blob = good_sess.dumps()
                reloaded_ok = Session.loads(good_blob)
                branched_ok = reloaded_ok.fork()
                good_sess.step({1: [], 2: []})
                branched_ok.step({1: [], 2: []})
                self.assertEqual(branched_ok.checksum, good_sess.checksum)
                self.assertTrue(branched_ok.referee_report()["systems"]["wildlife"]["verified"])
                self.assertFalse(branched_ok.referee_report()["systems"]["wildlife"]["calibrated"])
                self.assertFalse(branched_ok.referee_report()["systems"]["wildlife"]["training_eligible"])

                # Build diverse tampered derived books.
                def book_groups_cleared():
                    b = deepcopy(good_book)
                    b["wildlife"]["groups"] = []
                    return b

                def book_groups_edited():
                    b = deepcopy(good_book)
                    b["wildlife"]["groups"][0]["count"] = 2
                    return b

                def book_wildlife_deleted():
                    b = deepcopy(good_book)
                    del b["wildlife"]
                    return b

                def book_opening_stripped():
                    b = deepcopy(good_book)
                    del b["systems"]["wildlife"]["provenance"]["opening"]
                    return b

                def book_harvest_mutated_and_rehashed():
                    b = deepcopy(good_book)
                    b["systems"]["harvest"]["sources"]["boar"]["prep_seconds"] = 7
                    b["systems"]["wildlife"]["provenance"]["opening"]["harvest_sha256"] = digest(b["systems"]["harvest"])
                    b["systems"]["wildlife"]["provenance"]["opening"]["derived_opening_sha256"] = (
                        wildlife._derived_opening_digest(b)
                    )
                    return b

                def book_replaces_violated_and_rehashed():
                    b = deepcopy(good_book)
                    b["sites"].append(["food", -4, 4, 120])
                    b["site_sources"].append("herd")
                    if "site_groups" in b:
                        b["site_groups"].append(None)
                    if "site_reservations" in b:
                        b["site_reservations"].append(None)
                    if "site_blocking" in b:
                        b["site_blocking"].append(False)
                    b["systems"]["wildlife"]["provenance"]["opening"]["sites_sha256"] = wildlife._opening_sites_digest(b)
                    b["systems"]["wildlife"]["provenance"]["opening"]["derived_opening_sha256"] = (
                        wildlife._derived_opening_digest(b)
                    )
                    return b

                def book_groups_edited_and_rehashed():
                    b = deepcopy(good_book)
                    b["wildlife"]["groups"] = []
                    b["systems"]["wildlife"]["provenance"]["opening"]["groups_sha256"] = digest([])
                    b["systems"]["wildlife"]["provenance"]["opening"]["derived_opening_sha256"] = (
                        wildlife._derived_opening_digest(b)
                    )
                    return b

                def book_harvest_omitted_from_derived_and_rehashed():
                    b = deepcopy(good_book)
                    b["systems"]["harvest"]["sources"]["boar"]["prep_seconds"] = 7
                    ob_mut = b["systems"]["wildlife"]["provenance"]["opening"]
                    ob_mut["derived_sources"] = [s for s in ob_mut["derived_sources"] if s != "boar"]
                    ob_mut["harvest_sha256"] = digest(b["systems"]["harvest"])
                    ob_mut["derived_opening_sha256"] = wildlife._derived_opening_digest(b)
                    return b

                tampered_books = [
                    ("groups_cleared", book_groups_cleared()),
                    ("groups_edited", book_groups_edited()),
                    ("wildlife_deleted", book_wildlife_deleted()),
                    ("opening_stripped", book_opening_stripped()),
                    ("harvest_rehashed", book_harvest_mutated_and_rehashed()),
                    ("harvest_omitted_derived", book_harvest_omitted_from_derived_and_rehashed()),
                    ("replaces_rehashed", book_replaces_violated_and_rehashed()),
                    ("groups_rehashed", book_groups_edited_and_rehashed()),
                ]

                cfg_batch = dict(limit_s=4, hz=2, interval=2)
                for label, bad_book in tampered_books:
                    with self.subTest(book_tamper=label):
                        bad_book_path = root / f"bad_book_{label}.json"
                        bad_book_path.write_text(json.dumps(bad_book), encoding="utf8")

                        # Direct API: verify_opening, setup, play.
                        with self.assertRaises(ValueError):
                            wildlife.verify_opening(bad_book, RULES)
                        with self.assertRaises(ValueError):
                            setup(Match(limit_s=4), seed=1, rules=RULES, book=bad_book)
                        with self.assertRaises(ValueError):
                            play(Match(limit_s=4), seed=1, rules=RULES, book=bad_book)

                        # Preflight.
                        pf = preflight.preflight(RULES, bad_book)
                        self.assertFalse(pf["ok"], pf)
                        self.assertTrue(pf["errors"])

                        # Batch.
                        b_res = batch.run_batch(
                            [dict(id=f"b_{label}", mode="match", seed=1, config=cfg_batch, book=bad_book)],
                            rules=RULES,
                        )
                        self.assertEqual(b_res["rows"][0]["status"], "unsupported")

                        # CLI match, viewer, session new.
                        with self.assertRaises(ValueError):
                            cli_execute(cli_parser().parse_args([
                                "match", "--rules", str(SIM / "standard.json"),
                                "--openings", str(bad_book_path), "--seconds", "2", "--seed", "1",
                            ]))
                        with self.assertRaises(ValueError):
                            viewer_generate(viewer_parser().parse_args([
                                "match", "--rules", str(SIM / "standard.json"),
                                "--openings", str(bad_book_path), "--seconds", "2", "--seed", "1",
                            ]))
                        out_bad_s = root / f"bad_s_{label}.json"
                        with redirect_stdout(StringIO()), redirect_stderr(StringIO()), self.assertRaises(SystemExit) as ctx:
                            session_cli([
                                "new", "match", str(out_bad_s), "--rules", str(SIM / "standard.json"),
                                "--book", str(bad_book_path), "--seed", "1",
                            ])
                        self.assertEqual(ctx.exception.code, 2)
                        self.assertFalse(out_bad_s.exists())

                        # Session create directly.
                        with self.assertRaises(ValueError):
                            Session.match(Match(limit_s=12), seed=1, rules=RULES, book=bad_book)

                        # Tampering saved Session archive start.book and re-signing envelope -> ReplayError!
                        limits = Limits()
                        env = session_decode(good_blob, limits)
                        tampered_payload = deepcopy(env["payload"])
                        tampered_payload["start"]["book"] = deepcopy(bad_book)
                        with self.assertRaises(ReplayError):
                            Session.loads(session_document(tampered_payload, limits))

                # Direct World with bare runtime release config (missing provenance.opening) -> rejected!
                bare_wcfg = deepcopy(good_book["systems"]["wildlife"])
                del bare_wcfg["provenance"]["opening"]
                with self.assertRaises(ValueError):
                    World(
                        Grid.plain(24, 18), [Slot(1), Slot(2)], rules=RULES, hz=2,
                        systems={"harvest": deepcopy(good_book["systems"]["harvest"]), "wildlife": bare_wcfg},
                    )

                # Direct World with verified systems.wildlife + tampered harvest -> rejected!
                bad_harvest = deepcopy(good_book["systems"]["harvest"])
                bad_harvest["sources"]["boar"]["prep_seconds"] = 3
                with self.assertRaises(ValueError):
                    World(
                        Grid.plain(24, 18), [Slot(1), Slot(2)], rules=RULES, hz=2,
                        systems={"harvest": bad_harvest, "wildlife": deepcopy(good_book["systems"]["wildlife"])},
                    )

                # Hand-authored scenario cannot claim verified release/opening provenance!
                scn = {
                    "schema": "sim.scenario.v1",
                    "map": {"width": 24, "height": 18},
                    "slots": [{"id": 1}, {"id": 2}],
                    "hz": 2,
                    "limit_s": 10,
                    "units": [
                        {"label": "v1", "owner": 1, "kind": "villager", "pos": [8.5, 8.5]},
                        {"label": "v2", "owner": 2, "kind": "villager", "pos": [15.5, 8.5]},
                    ],
                    "systems": {
                        "harvest": deepcopy(good_book["systems"]["harvest"]),
                        "wildlife": deepcopy(good_book["systems"]["wildlife"]),
                    },
                }
                with self.assertRaisesRegex(ValueError, "scenario"):
                    scenario.reset(scn, rules=RULES)

                # Direct populate() with altered groups on a verified world -> rejected!
                w_ok, _ = setup(Match(limit_s=6), seed=2, rules=RULES, book=good_book)
                homes = {
                    k: next(u.pos for u in w_ok.units.values() if u.owner == k and u.kind == "town_center")
                    for k in w_ok.players
                }
                with self.assertRaisesRegex(ValueError, "groups"):
                    wildlife.populate(w_ok, Match(limit_s=6), homes, {"groups": []}, 2)

                # Modifying book groups and stripping release+opening can NEVER be recognized as verified
                # even across save -> restore -> fork!
                downgraded = deepcopy(good_book)
                downgraded["wildlife"]["groups"] = []
                del downgraded["systems"]["wildlife"]["provenance"]["release"]
                del downgraded["systems"]["wildlife"]["provenance"]["opening"]
                ds = Session.match(Match(limit_s=24), seed=7, rules=RULES, book=downgraded, manual=(1, 2))
                ds.step({1: [], 2: []})
                ds_fork = Session.loads(ds.dumps()).fork()
                ds_fork.step({1: [], 2: []})
                self.assertFalse(ds_fork.referee_report()["systems"]["wildlife"]["verified"])
                self.assertNotIn("release", ds_fork.referee_report()["systems"]["wildlife"]["provenance"])

                # PER host_snapshot: swapping an unverified/downgraded snapshot or tampering opening fails closed!
                pkg = Package(MappingSource({"ai.per": b"(defrule (true) => (do-nothing))"}), "ai.per")
                cat = Catalog(RULES)
                sm_ok = ScriptMatch(Match(limit_s=16), {1: pkg, 2: pkg}, catalog=cat, book=good_book, seed=3)
                sm_ok.step()
                snap_ok = host_snapshot.dumps(sm_ok)
                # Tamper base_opening_sha256 in snapshot state table -> ReplayError!
                limits = Limits()
                snap_env = session_decode(snap_ok, limits)
                tampered_snap = deepcopy(snap_env["payload"])
                tampered_state_text = json.dumps(tampered_snap["state"]).replace(
                    ob["base_opening_sha256"], "f" * 64
                )
                tampered_snap["state"] = json.loads(tampered_state_text)
                with self.assertRaises(ReplayError):
                    host_snapshot.loads(
                        ScriptMatch(Match(limit_s=16), {1: pkg, 2: pkg}, catalog=cat, book=good_book, seed=3),
                        session_document(tampered_snap, limits),
                    )
                # Snapshot from downgraded book refused by verified template!
                sm_down = ScriptMatch(Match(limit_s=16), {1: pkg, 2: pkg}, catalog=cat, book=downgraded, seed=3)
                sm_down.step()
                with self.assertRaises(ReplayError):
                    host_snapshot.loads(
                        ScriptMatch(Match(limit_s=16), {1: pkg, 2: pkg}, catalog=cat, book=good_book, seed=3),
                        host_snapshot.dumps(sm_down),
                    )

    def test_release_report_semantics_fail_closed_even_when_digests_recomputed(self):
        """Missing supplement_rules_binding, missing required terrain map evidence, bad enums, or summary drift fail closed."""
        with TemporaryDirectory() as tmp:
            root = Path(tmp)

            def make_case(name, mutate_fn):
                cdir = root / f"sem-{name}"
                rdir, _ = standin.write_wildlife_release(cdir)
                mutate_fn(rdir)
                with self.subTest(semantic_case=name), self.assertRaises(ValueError):
                    wildlife.load_release(rdir, rules=RULES, require_verified=False)

            def resign_raw(rdir: Path, cov_fn, sum_fn=None):
                cov_p = rdir / "wildlife.coverage.json"
                sum_p = rdir / "wildlife.summary.json"
                cov = json.loads(cov_p.read_text(encoding="utf8"))
                cov_fn(cov)
                cov_raw = (json.dumps(cov, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf8")
                cov_p.write_bytes(cov_raw)
                summ = json.loads(sum_p.read_text(encoding="utf8"))
                summ["coverage_sha256"] = digest(cov)
                if sum_fn is not None:
                    sum_fn(summ, cov)
                sum_raw = (json.dumps(summ, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf8")
                sum_p.write_bytes(sum_raw)
                meta_p = rdir / "release.json"
                meta = json.loads(meta_p.read_text(encoding="utf8"))
                meta["files"] = {
                    fname: sha256((rdir / fname).read_bytes()).hexdigest()
                    for fname in sorted(wildlife.RELEASE_FILES)
                }
                meta_p.write_bytes(
                    (json.dumps(meta, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf8")
                )

            # 1. Missing or null coverage.supplement_rules_binding (even with recomputed coverage/file SHAs).
            make_case("missing_supplement_rules_binding", lambda d: resign_raw(
                d, lambda c: c.pop("supplement_rules_binding")
            ))
            make_case("null_supplement_rules_binding", lambda d: resign_raw(
                d, lambda c: c.update(supplement_rules_binding=None)
            ))
            make_case("supplement_rules_binding_extra_key", lambda d: resign_raw(
                d, lambda c: c["supplement_rules_binding"].update(extra=True)
            ))
            make_case("supplement_rules_binding_unmatched", lambda d: resign_raw(
                d, lambda c: c["supplement_rules_binding"].update(status="mismatch", matched=False),
                lambda s, c: s.update(rules_binding_status="mismatch"),
            ))

            # 2. Missing map evidence for each required terrain (open/coast/islands), even when missing_terrains=[],
            #    file SHAs, coverage SHA, AND summary.covered_terrains (both kept=3 AND recomputed=2) are consistent!
            for missing_t in ("open", "coast", "islands"):
                def drop_terrain_keep_covered3(d, t=missing_t):
                    def mut_cov(c):
                        c["maps"].pop(t)
                        c["missing_terrains"] = []
                    def mut_sum(s, c):
                        s["map_summary"]["covered_terrains"] = len(c["required_terrains"])
                        s["map_summary"]["table_sources"] = len(c["maps"])
                        s["map_summary"]["total_groups"] = sum(len(m["groups"]) for m in c["maps"].values())
                        mo = Counter()
                        for m in c["maps"].values():
                            for g in m["groups"]:
                                for o in g["field_origins"].values():
                                    mo[o] += 1
                        s["map_origins"] = {k: mo[k] for k in wildlife.ORIGINS}
                    resign_raw(d, mut_cov, mut_sum)

                def drop_terrain_recompute_covered2(d, t=missing_t):
                    def mut_cov(c):
                        c["maps"].pop(t)
                        c["missing_terrains"] = []
                    def mut_sum(s, c):
                        s["map_summary"]["covered_terrains"] = len(c["maps"])
                        s["map_summary"]["table_sources"] = len(c["maps"])
                        s["map_summary"]["total_groups"] = sum(len(m["groups"]) for m in c["maps"].values())
                        mo = Counter()
                        for m in c["maps"].values():
                            for g in m["groups"]:
                                for o in g["field_origins"].values():
                                    mo[o] += 1
                        s["map_origins"] = {k: mo[k] for k in wildlife.ORIGINS}
                    resign_raw(d, mut_cov, mut_sum)

                make_case(f"missing_map_{missing_t}_covered3", drop_terrain_keep_covered3)
                make_case(f"missing_map_{missing_t}_covered2", drop_terrain_recompute_covered2)

            # 3. Map audit corruption / enum violations / wildlife.json group cross-check mismatch.
            make_case("map_terrain_key_mismatch", lambda d: resign_raw(
                d, lambda c: c["maps"]["islands"].update(terrain="open")
            ))
            make_case("map_bad_source_kind", lambda d: resign_raw(
                d, lambda c: c["maps"]["open"].update(source_kind="illustrative")
            ))
            make_case("map_error_status", lambda d: resign_raw(
                d, lambda c: c["maps"]["open"].update(status="error")
            ))
            make_case("map_missing_table_evidence", lambda d: resign_raw(
                d, lambda c: c["maps"]["open"].pop("evidence")
            ))
            make_case("map_group_unknown_origin", lambda d: resign_raw(
                d, lambda c: c["maps"]["open"]["groups"][0]["field_origins"].update(count="unknown"),
                lambda s, c: s.update(wildlife._recompute_summary(c, digest(c))),
            ))
            make_case("map_group_invalid_origin_enum", lambda d: resign_raw(
                d, lambda c: c["maps"]["open"]["groups"][0]["field_origins"].update(count="illustrative")
            ))
            make_case("map_groups_disagree_with_wildlife", lambda d: resign_raw(
                d, lambda c: c["maps"]["open"]["groups"].pop(),
                lambda s, c: s.update(wildlife._recompute_summary(c, digest(c))),
            ))
            make_case("required_terrains_duplicate", lambda d: resign_raw(
                d, lambda c: c.update(required_terrains=["open", "open", "coast"])
            ))
            make_case("required_terrains_unknown", lambda d: resign_raw(
                d, lambda c: c.update(required_terrains=["open", "arabia"])
            ))

            # 4. Enums, qualification, species/hunter provenance, sim_verification, and summary cross-checks.
            make_case("coverage_bad_meaning", lambda d: resign_raw(
                d, lambda c: c.update(meaning="calibrated_equivalence"),
                lambda s, c: s.update(meaning="calibrated_equivalence"),
            ))
            make_case("species_required_origin_unknown", lambda d: resign_raw(
                d, lambda c: c["species"]["boar"]["fields"]["hp"].update(origin="unknown"),
                lambda s, c: s.update(wildlife._recompute_summary(c, digest(c))),
            ))
            make_case("species_invalid_origin_enum", lambda d: resign_raw(
                d, lambda c: c["species"]["boar"]["fields"]["hp"].update(origin="illustrative")
            ))
            make_case("species_value_disagrees_with_wildlife", lambda d: resign_raw(
                d, lambda c: c["species"]["boar"]["fields"]["hp"].update(value=99)
            ))
            make_case("species_behavior_disagrees", lambda d: resign_raw(
                d, lambda c: c["species"]["boar"].update(behavior="prey")
            ))
            make_case("alias_resolution_false", lambda d: resign_raw(
                d, lambda c: c["species"]["goat"]["alias_resolution"].update(exported_as_alias=False)
            ))
            make_case("hunter_origin_unknown", lambda d: resign_raw(
                d, lambda c: c["hunters"]["villager"]["fields"]["range"].update(origin="unknown"),
                lambda s, c: s.update(wildlife._recompute_summary(c, digest(c))),
            ))
            make_case("sim_verification_failed", lambda d: resign_raw(
                d, lambda c: c["sim_verification"].update(available=True, ok=False),
                lambda s, c: s.update(wildlife._recompute_summary(c, digest(c))),
            ))
            make_case("sim_verification_impossible_ok", lambda d: resign_raw(
                d, lambda c: c["sim_verification"].update(available=False, ok=True),
                lambda s, c: s.update(wildlife._recompute_summary(c, digest(c))),
            ))
            make_case("summary_field_origins_tampered", lambda d: resign_raw(
                d, lambda c: None, lambda s, c: s["field_origins"].update(direct_source=0)
            ))
            make_case("summary_extra_field", lambda d: resign_raw(
                d, lambda c: None, lambda s, c: s.update(extra_flag=True)
            ))
            make_case("summary_bool_for_int_blocker_count", lambda d: resign_raw(
                d, lambda c: None, lambda s, c: s.update(blocker_count=False)
            ))
            make_case("coverage_extra_field", lambda d: resign_raw(
                d, lambda c: c.update(extra_top=1)
            ))

    def test_synthetic_bot_converter_release_passes_with_pin_and_keeps_unqualified_flags(self):
        """A realistic BOT tools/sim_wildlife.py publish artifact passes synthetic pin and enforces fail-closed rules."""
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Both full sim_verification + opening_sha256 AND verify_sim=False + opening_sha256=None pass!
            cases = [
                ("with_sim_verify_and_opening", BASE, "full"),
                ("without_sim_verify_or_opening", None, None),
                ("unavailable_sim_verify", BASE, {"available": False, "ok": False, "reason": "sim_wildlife_module_unavailable"}),
            ]
            for label, obook, sim_v in cases:
                with self.subTest(bot_case=label):
                    croot = root / label
                    bot_dir, bot_pin = _write_synthetic_bot_release(
                        croot, rules=RULES, opening_book=obook, sim_verification=sim_v
                    )
                    # Unpinned -> rejected by default.
                    with self.assertRaisesRegex(ValueError, "未核验"):
                        wildlife.load_release(bot_dir, rules=RULES)
                    # Wrong rules -> rejected even with require_verified=False.
                    with self.assertRaisesRegex(ValueError, "规则指纹不符"):
                        wildlife.load_release(bot_dir, rules=REF_RULES, require_verified=False)

                    # Pinned via synthetic pin -> release verified; opening_verified only when opening_book is pinned!
                    expect_open_verified = obook is not None
                    with standin.pinned(wildlife_pin=bot_pin):
                        rel = wildlife.load_release(bot_dir, rules=RULES)
                        self.assertTrue(rel.verified)
                        self.assertEqual(rel.rms_reference_audit, "source_verified")
                        self.assertFalse(rel.rms_sources_verified)
                        self.assertFalse(rel.calibrated)
                        self.assertFalse(rel.training_eligible)
                        derived = wildlife.opening(BASE, bot_dir, rules=RULES)
                        w, _ = setup(Match(terrain="open", limit_s=6), seed=5, rules=RULES, book=derived)
                        audit(w)
                        rep = w.systems.wildlife.report(w)
                        self.assertTrue(rep["release_verified"])
                        self.assertEqual(rep["opening_verified"], expect_open_verified)
                        self.assertEqual(rep["verified"], expect_open_verified)
                        self.assertEqual(rep["rms_reference_audit"], "source_verified")
                        self.assertFalse(rep["calibrated"])
                        self.assertFalse(rep["training_eligible"])
                        pf = preflight.preflight(RULES, BASE, wildlife=bot_dir)
                        self.assertTrue(pf["ok"], pf)
                        self.assertTrue(pf["wildlife"]["release_verified"])
                        self.assertEqual(pf["wildlife"]["opening_verified"], expect_open_verified)
                        self.assertEqual(pf["wildlife"]["verified"], expect_open_verified)
                        self.assertEqual(pf["wildlife"]["rms_reference_audit"], "source_verified")
                        self.assertFalse(pf["wildlife"]["calibrated"])
                        self.assertFalse(pf["wildlife"]["training_eligible"])

                        # Session save/load/fork + learning evidence keeps training_eligible=False.
                        sess = Session.match(Match(limit_s=12), seed=5, rules=RULES, book=derived, manual=(1, 2))
                        sess.step({1: [], 2: []})
                        reloaded = Session.loads(sess.dumps()).fork()
                        reloaded.step({1: [], 2: []})
                        s_rep = reloaded.referee_report()["systems"]["wildlife"]
                        self.assertTrue(s_rep["release_verified"])
                        self.assertEqual(s_rep["opening_verified"], expect_open_verified)
                        self.assertEqual(s_rep["verified"], expect_open_verified)
                        ev = eligibility.export(reloaded.dumps(), family="synthetic-bot-116")
                        self.assertFalse(ev["referee"]["training_eligible"])
                        self.assertEqual(eligibility.verify(ev, reloaded.dumps(), family="synthetic-bot-116"), [])

                        # Corrupting RMS file_digests or dropping an RMS include breaks verification.
                        orig = (bot_dir / "wildlife.coverage.json").read_bytes()
                        (bot_dir / "wildlife.coverage.json").write_bytes(orig + b" ")
                        with self.assertRaisesRegex(ValueError, "摘要"):
                            wildlife.load_release(bot_dir, rules=RULES)
                        (bot_dir / "wildlife.coverage.json").write_bytes(orig)

    def test_derived_opening_independent_evidence_rejects_resealed_tampering_and_preserves_custom_base(self):
        """Re-sealing tampered pinned derived openings fails closed; different base openings remain usable with explicit separation."""
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            rel_dir, pin = standin.write_wildlife_release(root)

            def append_site(book, row, source_name):
                book["sites"].append(list(row))
                book["site_sources"].append(source_name)
                if "site_groups" in book:
                    book["site_groups"].append(None)
                if "site_reservations" in book:
                    book["site_reservations"].append(None)
                if "site_blocking" in book:
                    book["site_blocking"].append(False)

            def reseal(book, *, verified_flag=None):
                ob = book["systems"]["wildlife"]["provenance"]["opening"]
                if verified_flag is not None:
                    ob["verified"] = verified_flag
                ob["harvest_sha256"] = digest(book["systems"]["harvest"])
                ob["sites_sha256"] = wildlife._opening_sites_digest(book)
                ob["derived_opening_sha256"] = wildlife._derived_opening_digest(book, ob)
                return book

            with standin.pinned(wildlife_pin=pin):
                good_book = wildlife.opening(BASE, rel_dir, rules=RULES)
                self.assertTrue(good_book["systems"]["wildlife"]["provenance"]["opening"]["verified"])

                # 1. Positive control: legitimate pinned opening verifies cleanly with and without base_opening.
                wildlife.verify_opening(good_book, RULES)
                wildlife.verify_opening(good_book, RULES, base_opening=BASE, require_opening_verified=True)
                w_good, _ = setup(Match(limit_s=4), seed=5, rules=RULES, book=good_book)
                self.assertTrue(w_good.systems.wildlife.release_verified)
                self.assertTrue(w_good.systems.wildlife.opening_verified)
                self.assertTrue(w_good.systems.wildlife.verified)

                # Direct World() without match.setup CANNOT claim release-bound verified opening!
                with self.assertRaisesRegex(ValueError, "match.setup"):
                    World(
                        Grid.plain(24, 18), [Slot(1), Slot(2)], rules=RULES, hz=2,
                        systems={
                            "harvest": deepcopy(good_book["systems"]["harvest"]),
                            "wildlife": deepcopy(good_book["systems"]["wildlife"]),
                        },
                    )

                # 2. Construct ALL #118-1 re-sealed attacks starting from good_book.
                def attack_canonical_boar():
                    b = deepcopy(good_book)
                    append_site(b, ["food", -3.5, 2.5, 300], "boar")
                    return reseal(b)

                def attack_harvest_multiplier():
                    b = deepcopy(good_book)
                    b["systems"]["harvest"]["sources"]["hunt"]["gatherer_multipliers"] = {"villager": 2.5}
                    for sp_k in ("deer", "boar"):
                        b["systems"]["harvest"]["sources"][sp_k] = deepcopy(b["systems"]["harvest"]["sources"]["hunt"])
                        b["systems"]["harvest"]["sources"][sp_k]["prep_seconds"] = 0
                    return reseal(b)

                def attack_berry_rate():
                    b = deepcopy(good_book)
                    b["systems"]["harvest"]["sources"]["berry"]["rate"] = 9.0
                    return reseal(b)

                def attack_delete_site():
                    b = deepcopy(good_book)
                    for key in wildlife._SITE_ARRAY_KEYS:
                        if key in b:
                            b[key].pop()
                    return reseal(b)

                def attack_add_site():
                    b = deepcopy(good_book)
                    append_site(b, ["gold", -5.5, 3.5, 800], "gold")
                    return reseal(b)

                def attack_zero_base_sha():
                    b = deepcopy(good_book)
                    b["systems"]["wildlife"]["provenance"]["opening"]["base_opening_sha256"] = "0" * 64
                    return reseal(b)

                def attack_derived_sources_custom_boar():
                    b = deepcopy(good_book)
                    append_site(b, ["food", -3.5, 2.5, 300], "boar")
                    b["systems"]["harvest"]["sources"]["boar"]["rate"] = 12.0
                    ob = b["systems"]["wildlife"]["provenance"]["opening"]
                    ob["derived_sources"] = [s for s in ob["derived_sources"] if s != "boar"]
                    return reseal(b)

                def attack_downgrade_keeping_pinned_base():
                    b = deepcopy(good_book)
                    append_site(b, ["food", -3.5, 2.5, 300], "boar")
                    return reseal(b, verified_flag=False)

                # Save a valid session & host_snapshot from good_book for tamper-on-restore checks.
                good_sess = Session.match(Match(limit_s=24), seed=7, rules=RULES, book=good_book, manual=(1, 2))
                good_sess.step({1: [], 2: []})
                good_blob = good_sess.dumps()
                pkg = Package(MappingSource({"ai.per": b"(defrule (true) => (do-nothing))"}), "ai.per")
                cat = Catalog(RULES)
                good_sm = ScriptMatch(Match(limit_s=16), {1: pkg, 2: pkg}, catalog=cat, book=good_book, seed=3)
                good_sm.step()

                resealed_attacks = [
                    ("append_canonical_boar", attack_canonical_boar()),
                    ("harvest_multiplier", attack_harvest_multiplier()),
                    ("berry_rate", attack_berry_rate()),
                    ("delete_site", attack_delete_site()),
                    ("add_site", attack_add_site()),
                    ("zero_base_sha", attack_zero_base_sha()),
                    ("derived_sources_custom_boar", attack_derived_sources_custom_boar()),
                    ("downgrade_keeping_pinned_base", attack_downgrade_keeping_pinned_base()),
                ]
                cfg_batch = dict(limit_s=4, hz=2, interval=2)
                limits = Limits()

                for name, bad_book in resealed_attacks:
                    with self.subTest(resealed_attack=name):
                        bad_path = root / f"resealed_{name}.json"
                        bad_path.write_text(json.dumps(bad_book), encoding="utf8")

                        # Direct API (both with and without base_opening).
                        with self.assertRaises(ValueError):
                            wildlife.verify_opening(bad_book, RULES)
                        with self.assertRaises(ValueError):
                            wildlife.verify_opening(bad_book, RULES, base_opening=BASE)
                        with self.assertRaises(ValueError):
                            setup(Match(limit_s=4), seed=5, rules=RULES, book=bad_book)
                        with self.assertRaises(ValueError):
                            play(Match(limit_s=4), seed=5, rules=RULES, book=bad_book)

                        # CLI match, viewer, session new.
                        with self.assertRaises(ValueError):
                            cli_execute(cli_parser().parse_args([
                                "match", "--rules", str(SIM / "standard.json"),
                                "--openings", str(bad_path), "--seconds", "2", "--seed", "1",
                            ]))
                        with self.assertRaises(ValueError):
                            viewer_generate(viewer_parser().parse_args([
                                "match", "--rules", str(SIM / "standard.json"),
                                "--openings", str(bad_path), "--seconds", "2", "--seed", "1",
                            ]))
                        out_bad_s = root / f"sess_resealed_{name}.json"
                        with redirect_stdout(StringIO()), redirect_stderr(StringIO()), self.assertRaises(SystemExit) as ctx:
                            session_cli([
                                "new", "match", str(out_bad_s), "--rules", str(SIM / "standard.json"),
                                "--book", str(bad_path), "--seed", "1",
                            ])
                        self.assertEqual(ctx.exception.code, 2)
                        self.assertFalse(out_bad_s.exists())

                        # Batch & Preflight.
                        b_res = batch.run_batch(
                            [dict(id=f"r_{name}", mode="match", seed=1, config=cfg_batch, book=bad_book)],
                            rules=RULES,
                        )
                        self.assertEqual(b_res["rows"][0]["status"], "unsupported")
                        pf = preflight.preflight(RULES, bad_book)
                        self.assertFalse(pf["ok"], pf)
                        self.assertFalse(pf["wildlife"]["verified"])
                        self.assertFalse(pf["wildlife"]["opening_verified"])

                        # Session create & re-signed Session archive tampering.
                        with self.assertRaises(ValueError):
                            Session.match(Match(limit_s=12), seed=1, rules=RULES, book=bad_book)
                        env = session_decode(good_blob, limits)
                        tampered_payload = deepcopy(env["payload"])
                        tampered_payload["start"]["book"] = deepcopy(bad_book)
                        with self.assertRaises(ReplayError):
                            Session.loads(session_document(tampered_payload, limits))

                        # ScriptMatch rejects tampered book.
                        with self.assertRaises(ValueError):
                            ScriptMatch(Match(limit_s=16), {1: pkg, 2: pkg}, catalog=cat, book=bad_book, seed=3)

                # 3. Downgrading verified=False + zero base_opening_sha256 + extra boar site:
                #    NEVER claims opening verified anywhere, and fails base_opening re-derivation + snapshot restore!
                downgraded_boar = deepcopy(good_book)
                append_site(downgraded_boar, ["food", -3.5, 2.5, 300], "boar")
                downgraded_boar["systems"]["wildlife"]["provenance"]["opening"]["base_opening_sha256"] = "0" * 64
                reseal(downgraded_boar, verified_flag=False)

                with self.assertRaises(ValueError):
                    wildlife.verify_opening(downgraded_boar, RULES, require_opening_verified=True)
                with self.assertRaises(ValueError):
                    wildlife.verify_opening(downgraded_boar, RULES, base_opening=BASE)
                w_down, _ = setup(Match(limit_s=4), seed=5, rules=RULES, book=downgraded_boar)
                # Both mirrored seats actually got the extra boar, AND opening_verified/verified are strictly False!
                self.assertEqual(w_down.systems.wildlife.tally["boar/placed"], w_good.systems.wildlife.tally["boar/placed"] + 2)
                self.assertTrue(w_down.systems.wildlife.release_verified)
                self.assertFalse(w_down.systems.wildlife.opening_verified)
                self.assertFalse(w_down.systems.wildlife.verified)
                pf_down = preflight.preflight(RULES, downgraded_boar)
                self.assertTrue(pf_down["wildlife"]["release_verified"])
                self.assertFalse(pf_down["wildlife"]["opening_verified"])
                self.assertFalse(pf_down["wildlife"]["verified"])
                # Replacing start.book in good_blob with downgraded_boar -> ReplayError!
                env_d = session_decode(good_blob, limits)
                tp_d = deepcopy(env_d["payload"])
                tp_d["start"]["book"] = deepcopy(downgraded_boar)
                with self.assertRaises(ReplayError):
                    Session.loads(session_document(tp_d, limits))
                # Swapping host_snapshot from downgraded_boar into good_book template -> ReplayError!
                sm_down = ScriptMatch(Match(limit_s=16), {1: pkg, 2: pkg}, catalog=cat, book=downgraded_boar, seed=3)
                sm_down.step()
                with self.assertRaises(ReplayError):
                    host_snapshot.loads(
                        ScriptMatch(Match(limit_s=16), {1: pkg, 2: pkg}, catalog=cat, book=good_book, seed=3),
                        host_snapshot.dumps(sm_down),
                    )

                # 4. Legitimate DIFFERENT base opening converted via wildlife.opening remains usable across ALL paths
                #    with explicit separation (release_verified=True, opening_verified=False, verified=False) AND
                #    exact re-derivation verification when base_opening=other_base is supplied!
                other_base = deepcopy(BASE)
                other_base["stock"] = [250, 250, 120, 180]
                append_site(other_base, ["food", -6.5, 4.5, 125], "berry")
                other_base_path = root / "other_base.json"
                other_base_path.write_text(json.dumps(other_base), encoding="utf8")

                other_book = wildlife.opening(other_base, rel_dir, rules=RULES)
                self.assertFalse(other_book["systems"]["wildlife"]["provenance"]["opening"]["verified"])
                wildlife.verify_opening(other_book, RULES)
                wildlife.verify_opening(other_book, RULES, base_opening=other_base)
                with self.assertRaises(ValueError):
                    wildlife.verify_opening(other_book, RULES, require_opening_verified=True)
                with self.assertRaises(ValueError):
                    wildlife.verify_opening(other_book, RULES, base_opening=BASE)
                # Tampering other_book (extra boar / multiplier / zero base sha) fails base_opening re-derivation!
                tampered_other = deepcopy(other_book)
                append_site(tampered_other, ["food", -3.5, 2.5, 300], "boar")
                reseal(tampered_other, verified_flag=False)
                with self.assertRaisesRegex(ValueError, "重算不符"):
                    wildlife.verify_opening(tampered_other, RULES, base_opening=other_base)
                # Forging verified=True on other_book fails closed even without base_opening!
                forged_other_true = reseal(deepcopy(other_book), verified_flag=True)
                with self.assertRaises(ValueError):
                    wildlife.verify_opening(forged_other_true, RULES)

                # Direct API, CLI, batch, preflight, Session save/load/fork, host_snapshot all work on other_book!
                w_other, _ = setup(Match(limit_s=4), seed=5, rules=RULES, book=other_book)
                audit(w_other)
                self.assertTrue(w_other.systems.wildlife.release_verified)
                self.assertFalse(w_other.systems.wildlife.opening_verified)
                self.assertFalse(w_other.systems.wildlife.verified)
                rep_other = w_other.systems.wildlife.report(w_other)
                self.assertTrue(rep_other["release_verified"])
                self.assertFalse(rep_other["opening_verified"])
                self.assertFalse(rep_other["verified"])

                cli_other = cli_execute(cli_parser().parse_args([
                    "match", "--rules", str(SIM / "standard.json"),
                    "--openings", str(other_base_path), "--wildlife", str(rel_dir),
                    "--seconds", "4", "--seed", "5",
                ]))
                self.assertTrue(cli_other["systems"]["wildlife"]["release_verified"])
                self.assertFalse(cli_other["systems"]["wildlife"]["opening_verified"])
                self.assertFalse(cli_other["systems"]["wildlife"]["verified"])

                b_other = batch.run_batch(
                    [dict(id="other_ok", mode="match", seed=5, config=cfg_batch, book=other_base, wildlife=str(rel_dir))],
                    rules=RULES,
                )
                self.assertEqual(b_other["rows"][0]["status"], "ok")
                bw = b_other["rows"][0]["result"]["systems"]["wildlife"]
                self.assertTrue(bw["release_verified"])
                self.assertFalse(bw["opening_verified"])
                self.assertFalse(bw["verified"])

                pf_other = preflight.preflight(RULES, other_base, wildlife=rel_dir)
                self.assertTrue(pf_other["ok"], pf_other)
                self.assertTrue(pf_other["wildlife"]["release_verified"])
                self.assertFalse(pf_other["wildlife"]["opening_verified"])
                self.assertFalse(pf_other["wildlife"]["verified"])

                s_other = Session.match(Match(limit_s=24), seed=5, rules=RULES, book=other_book, manual=(1, 2))
                s_other.step({1: [], 2: []})
                s_other_reload = Session.loads(s_other.dumps()).fork()
                s_other.step({1: [], 2: []})
                s_other_reload.step({1: [], 2: []})
                self.assertEqual(s_other_reload.checksum, s_other.checksum)
                s_other_w = s_other_reload.referee_report()["systems"]["wildlife"]
                self.assertTrue(s_other_w["release_verified"])
                self.assertFalse(s_other_w["opening_verified"])
                self.assertFalse(s_other_w["verified"])

                sm_other = ScriptMatch(Match(limit_s=16), {1: pkg, 2: pkg}, catalog=cat, book=other_book, seed=3)
                sm_other.step()
                snap_other = host_snapshot.dumps(sm_other)
                sm_other_restored = host_snapshot.loads(
                    ScriptMatch(Match(limit_s=16), {1: pkg, 2: pkg}, catalog=cat, book=other_book, seed=3),
                    snap_other,
                )
                sm_other.step()
                sm_other_restored.step()
                self.assertEqual(sm_other_restored._game.checksum, sm_other._game.checksum)
                self.assertTrue(sm_other_restored._game._world.systems.wildlife.release_verified)
                self.assertFalse(sm_other_restored._game._world.systems.wildlife.opening_verified)
                self.assertFalse(sm_other_restored._game._world.systems.wildlife.verified)

    def test_rms_reference_integrity_audit_scope_and_pin_admission(self):
        """Deleting or corrupting RMS resolved_includes/file_digests fails pin admission even after recomputing summary/release."""
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            bot_dir, _ = _write_synthetic_bot_release(root / "base", rules=RULES, opening_book=BASE)
            src_root = root / "base" / "_synthetic_rms_sources"
            rms_sources = {
                "open": src_root / "open.rms",
                "coast": {"path": src_root / "coast.rms", "includes_dir": src_root / "includes"},
            }

            # 1. Positive controls: no-include RMS (open), RMS with #include_drs (coast), and table (islands) pass!
            rel_report = wildlife.load_release(bot_dir, rules=RULES, require_verified=False)
            self.assertEqual(rel_report.rms_reference_audit, "report_only")
            self.assertFalse(rel_report.rms_sources_verified)
            self.assertFalse(rel_report.verified)
            # Without raw RMS sources, pin_for_release refuses by default (cannot mask pin admission behind a self-sealed report).
            with self.assertRaisesRegex(ValueError, "RMS 源未独立核验"):
                converted.pin_for_release(bot_dir, RULES, opening_book=BASE)
            # Opting into require_rms_source_check=False yields an explicitly restricted report_only pin
            # that cannot pin derived_opening_sha256 and cannot pass require_verified=True!
            pin_restricted = converted.pin_for_release(
                bot_dir, RULES, opening_book=BASE, require_rms_source_check=False
            )
            self.assertEqual(pin_restricted.rms_reference_audit, "report_only")
            self.assertIsNone(pin_restricted.derived_opening_sha256)
            with self.assertRaisesRegex(ValueError, "RMS 引用审核受限"):
                wildlife.load_release(bot_dir, rules=RULES, pin=pin_restricted, require_verified=True)
            rel_restricted = wildlife.load_release(bot_dir, rules=RULES, pin=pin_restricted, require_verified=False)
            self.assertFalse(rel_restricted.verified)
            self.assertEqual(rel_restricted.rms_reference_audit, "report_only")

            # With independent raw RMS sources, full source verification passes by default!
            rel_src = wildlife.load_release(bot_dir, rules=RULES, require_verified=False, rms_sources=rms_sources)
            self.assertEqual(rel_src.rms_reference_audit, "source_verified")
            self.assertTrue(rel_src.rms_sources_verified)
            pin_src = converted.pin_for_release(
                bot_dir, RULES, opening_book=BASE, rms_sources=rms_sources
            )
            self.assertEqual(pin_src.rms_reference_audit, "source_verified")
            self.assertEqual(pin_src.opening_sha256, digest(BASE))
            self.assertIsNotNone(pin_src.derived_opening_sha256)
            # At runtime without raw RMS files, the source_verified pin validates cleanly.
            rel_runtime = wildlife.load_release(bot_dir, rules=RULES, pin=pin_src, require_verified=True)
            self.assertTrue(rel_runtime.verified)
            self.assertEqual(rel_runtime.rms_reference_audit, "source_verified")
            self.assertFalse(rel_runtime.rms_sources_verified)

            # Pure no-include RMS source positive control (open.rms without any #include directives).
            no_inc_root = root / "pure_no_include_rms"
            no_inc_dir, _ = _write_synthetic_bot_release(no_inc_root, rules=RULES, opening_book=BASE)
            no_inc_src = no_inc_root / "_synthetic_rms_sources"
            no_inc_cov_p = no_inc_dir / "wildlife.coverage.json"
            no_inc_cov = json.loads(no_inc_cov_p.read_text(encoding="utf8"))
            # Replace coast map with a table source so the only RMS map is no-include open.rms.
            coast_tbl_sha = sha256(b"synthetic-coast-table").hexdigest()
            no_inc_cov["maps"]["coast"] = {
                "terrain": "coast",
                "source_kind": "table",
                "source_name": "synthetic_coast.json",
                "source_sha256": coast_tbl_sha,
                "evidence": "synthetic-table:coast",
                "groups": [
                    {
                        "group": row["group"],
                        "source_ref": f"table:coast:synthetic_coast.json#{idx}",
                        "source_sha256": coast_tbl_sha,
                        "field_origins": {
                            "species": "direct_source", "count": "direct_source",
                            "distance": "direct_source", "spread": "direct_source",
                        },
                        "unmodeled_conditions": [],
                    }
                    for idx, row in enumerate(no_inc_cov["maps"]["coast"]["groups"])
                ],
                "notices": [],
            }
            no_inc_cov_p.write_bytes(
                (json.dumps(no_inc_cov, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf8")
            )
            (no_inc_dir / "wildlife.summary.json").write_bytes(
                (json.dumps(wildlife._recompute_summary(no_inc_cov, digest(no_inc_cov)), ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf8")
            )
            _resign_release(no_inc_dir)
            rel_no_inc_rep = wildlife.load_release(no_inc_dir, rules=RULES, require_verified=False)
            self.assertEqual(rel_no_inc_rep.rms_reference_audit, "report_only")
            self.assertEqual(rel_no_inc_rep.summary["map_summary"]["resolved_include_files"], 0)
            pin_no_inc = converted.pin_for_release(
                no_inc_dir, RULES, opening_book=BASE, rms_sources={"open": no_inc_src / "open.rms"}
            )
            self.assertEqual(pin_no_inc.rms_reference_audit, "source_verified")
            rel_no_inc_ver = wildlife.load_release(no_inc_dir, rules=RULES, pin=pin_no_inc, require_verified=True)
            self.assertTrue(rel_no_inc_ver.verified)
            self.assertEqual(rel_no_inc_ver.rms_reference_audit, "source_verified")

            # Table-only release reports table_only and passes default pin_for_release without rms_sources.
            table_dir, table_pin = standin.write_wildlife_release(root / "table_only")
            self.assertEqual(table_pin.rms_reference_audit, "table_only")
            rel_table = wildlife.load_release(table_dir, rules=RULES, pin=table_pin, require_verified=True)
            self.assertTrue(rel_table.verified)
            self.assertEqual(rel_table.rms_reference_audit, "table_only")
            self.assertFalse(rel_table.rms_sources_verified)
            # Cross-kind pin audit mode mismatch is rejected.
            bad_table_pin = converted.WildlifePin(
                **{f: getattr(table_pin, f) for f in converted.WildlifePin.__dataclass_fields__ if f != "rms_reference_audit"},
                rms_reference_audit="source_verified",
            )
            with self.assertRaisesRegex(ValueError, "table_only"):
                wildlife.load_release(table_dir, rules=RULES, pin=bad_table_pin, require_verified=False)
            bad_rms_pin = converted.WildlifePin(
                **{f: getattr(pin_src, f) for f in converted.WildlifePin.__dataclass_fields__ if f != "rms_reference_audit"},
                rms_reference_audit="table_only",
            )
            with self.assertRaisesRegex(ValueError, "table_only"):
                wildlife.load_release(bot_dir, rules=RULES, pin=bad_rms_pin, require_verified=False)

            def copy_and_resign_cov(name, cov_mutator):
                case_root = root / f"rms_case_{name}"
                cdir, _ = _write_synthetic_bot_release(case_root, rules=RULES, opening_book=BASE)
                cov_p = cdir / "wildlife.coverage.json"
                sum_p = cdir / "wildlife.summary.json"
                meta_p = cdir / "release.json"
                cov = json.loads(cov_p.read_text(encoding="utf8"))
                cov_mutator(cov)
                cov_raw = (json.dumps(cov, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf8")
                cov_p.write_bytes(cov_raw)
                # Recompute summary identically to BOT summarize(coverage), handling null resolved_includes in test mutator.
                cov_for_sum = deepcopy(cov)
                for m_val in cov_for_sum.get("maps", {}).values():
                    if isinstance(m_val, dict) and m_val.get("resolved_includes") is None:
                        m_val["resolved_includes"] = []
                summ = wildlife._recompute_summary(cov_for_sum, digest(cov))
                sum_raw = (json.dumps(summ, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf8")
                sum_p.write_bytes(sum_raw)
                meta = json.loads(meta_p.read_text(encoding="utf8"))
                meta["files"] = {
                    fname: sha256((cdir / fname).read_bytes()).hexdigest()
                    for fname in sorted(wildlife.RELEASE_FILES)
                }
                meta_p.write_bytes(
                    (json.dumps(meta, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf8")
                )
                return cdir, case_root / "_synthetic_rms_sources"

            # 2. Exact #118-2 repro & semantic negative cases: ALL MUST fail load_release AND pin_for_release!
            neg_rms_cases = [
                ("drop_both_resolved_includes_and_file_digests", lambda c: (
                    c["maps"]["coast"].pop("resolved_includes"),
                    c["maps"]["coast"].pop("file_digests"),
                )),
                ("drop_resolved_includes_only", lambda c: c["maps"]["coast"].pop("resolved_includes")),
                ("drop_file_digests_only", lambda c: c["maps"]["coast"].pop("file_digests")),
                ("null_resolved_includes", lambda c: c["maps"]["coast"].update(resolved_includes=None)),
                ("null_file_digests", lambda c: c["maps"]["coast"].update(file_digests=None)),
                ("empty_file_digests", lambda c: c["maps"]["coast"].update(file_digests={})),
                ("empty_resolved_includes_leaving_extra_file_digest", lambda c: c["maps"]["coast"].update(
                    resolved_includes=[]
                )),
                ("drop_include_from_file_digests_keeping_resolved_includes", lambda c: c["maps"]["coast"]["file_digests"].pop(
                    "shared_consts.inc"
                )),
                ("include_sha256_disagrees_with_file_digests", lambda c: c["maps"]["coast"]["resolved_includes"][0].update(
                    sha256="a" * 64
                )),
                ("root_file_digest_disagrees_with_source_sha256", lambda c: c["maps"]["coast"]["file_digests"].update(
                    {"coast.rms": "b" * 64}
                )),
                ("include_uses_legacy_name_field", lambda c: c["maps"]["coast"].update(
                    resolved_includes=[{"directive": "#include_drs", "name": "shared_consts.inc",
                                        "sha256": c["maps"]["coast"]["file_digests"]["shared_consts.inc"]}]
                )),
                ("include_bad_directive", lambda c: c["maps"]["coast"]["resolved_includes"][0].update(
                    directive="#define"
                )),
                ("include_drs_id_on_plain_include", lambda c: c["maps"]["coast"]["resolved_includes"][0].update(
                    directive="#include", drs_id=54321
                )),
                ("include_bool_drs_id", lambda c: c["maps"]["coast"]["resolved_includes"][0].update(
                    drs_id=True
                )),
                ("include_target_disagrees_with_resolved", lambda c: c["maps"]["coast"]["resolved_includes"][0].update(
                    target="other.inc"
                )),
                ("include_parent_traversal", lambda c: c["maps"]["coast"]["resolved_includes"][0].update(
                    target="../shared_consts.inc"
                )),
                ("group_source_sha_mismatch", lambda c: c["maps"]["coast"]["groups"][0].update(
                    source_sha256="c" * 64
                )),
                ("group_source_ref_wrong_kind", lambda c: c["maps"]["coast"]["groups"][0].update(
                    source_ref="table:coast:coast.rms#0"
                )),
                ("table_group_source_ref_wrong_kind", lambda c: c["maps"]["islands"]["groups"][0].update(
                    source_ref="rms:islands:synthetic_islands.rms:G0#0"
                )),
                ("table_polluted_with_resolved_includes", lambda c: c["maps"]["islands"].update(
                    resolved_includes=[]
                )),
                ("rms_disguised_as_table_with_rms_fields", lambda c: (
                    c["maps"]["coast"].update(source_kind="table", evidence="fake"),
                )),
                ("rms_unresolved_include_notice", lambda c: (
                    c["maps"]["coast"]["notices"].append("unresolved_include:coast:missing.inc"),
                    c["notices"].append("unresolved_include:coast:missing.inc"),
                )),
                ("rms_missing_resolved_defines", lambda c: c["maps"]["coast"].pop("resolved_defines")),
                ("rms_non_wildlife_objects_bool", lambda c: c["maps"]["coast"].update(non_wildlife_objects=False)),
            ]
            for label, mut in neg_rms_cases:
                with self.subTest(rms_neg=label):
                    cdir, _ = copy_and_resign_cov(label, mut)
                    with self.assertRaises(ValueError):
                        wildlife.load_release(cdir, rules=RULES, require_verified=False)
                    with self.assertRaises(ValueError):
                        converted.pin_for_release(cdir, RULES)
                    with self.assertRaises(ValueError):
                        converted.pin_for_release(cdir, RULES, require_rms_source_check=False)

            # 3. Valid #include_drs with integer drs_id AND nested include path pass BOTH report & source checks!
            nested_root = root / "nested_valid"
            ndir, _ = _write_synthetic_bot_release(nested_root, rules=RULES, opening_book=BASE)
            nsrc = nested_root / "_synthetic_rms_sources"
            ninc = nsrc / "includes"
            (ninc / "nested").mkdir(parents=True, exist_ok=True)
            deep_p = ninc / "nested" / "deep.inc"
            deep_p.write_text("#const DEEP_FLAG 1\n", encoding="utf8")
            chain_p = ninc / "chain.inc"
            chain_p.write_text("#include\tnested/deep.inc\n#const SYN_HERD 594\n", encoding="utf8")
            coast_nested_p = nsrc / "coast.rms"
            coast_nested_p.write_text(
                "#include_drs\tchain.inc\t54321\n<OBJECTS_GENERATION>\n",
                encoding="utf8",
            )
            deep_sha = sha256(deep_p.read_bytes()).hexdigest()
            chain_sha = sha256(chain_p.read_bytes()).hexdigest()
            cn_sha = sha256(coast_nested_p.read_bytes()).hexdigest()
            cov_p = ndir / "wildlife.coverage.json"
            cov = json.loads(cov_p.read_text(encoding="utf8"))
            cov["maps"]["coast"]["source_sha256"] = cn_sha
            cov["maps"]["coast"]["file_digests"] = {
                "coast.rms": cn_sha,
                "chain.inc": chain_sha,
                "nested/deep.inc": deep_sha,
            }
            cov["maps"]["coast"]["resolved_includes"] = [
                {"directive": "#include", "target": "nested/deep.inc", "resolved": "nested/deep.inc", "sha256": deep_sha},
                {"directive": "#include_drs", "target": "chain.inc", "resolved": "chain.inc", "sha256": chain_sha, "drs_id": 54321},
            ]
            for g_row in cov["maps"]["coast"]["groups"]:
                g_row["source_sha256"] = cn_sha
            cov_p.write_bytes((json.dumps(cov, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf8"))
            (ndir / "wildlife.summary.json").write_bytes(
                (json.dumps(wildlife._recompute_summary(cov, digest(cov)), ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf8")
            )
            _resign_release(ndir)
            rel_nested = wildlife.load_release(
                ndir,
                rules=RULES,
                require_verified=False,
                rms_sources={"open": nsrc / "open.rms", "coast": {"path": coast_nested_p, "includes_dir": ninc}},
            )
            self.assertEqual(rel_nested.rms_reference_audit, "source_verified")
            self.assertTrue(rel_nested.rms_sources_verified)

            # 4. Self-sealed report lying that coast.rms had NO includes (resolved_includes=[], file_digests={coast.rms})
            #    is refused by default pin_for_release, restricted to report_only if forced (cannot become verified=True),
            #    and REJECTED immediately when real coast.rms is checked!
            lied_dir, lied_src = copy_and_resign_cov(
                "self_sealed_hidden_include",
                lambda c: (
                    c["maps"]["coast"].update(
                        resolved_includes=[],
                        file_digests={"coast.rms": c["maps"]["coast"]["source_sha256"]},
                    ),
                ),
            )
            rel_lied = wildlife.load_release(lied_dir, rules=RULES, require_verified=False)
            self.assertEqual(rel_lied.rms_reference_audit, "report_only")
            self.assertFalse(rel_lied.rms_sources_verified)
            self.assertFalse(rel_lied.verified)
            with self.assertRaisesRegex(ValueError, "RMS 源未独立核验"):
                converted.pin_for_release(lied_dir, RULES)
            lied_pin = converted.pin_for_release(lied_dir, RULES, require_rms_source_check=False)
            self.assertEqual(lied_pin.rms_reference_audit, "report_only")
            with self.assertRaisesRegex(ValueError, "RMS 引用审核受限"):
                wildlife.load_release(lied_dir, rules=RULES, pin=lied_pin, require_verified=True)
            with self.assertRaisesRegex(ValueError, "引用完整性不符"):
                wildlife.load_release(
                    lied_dir,
                    rules=RULES,
                    require_verified=False,
                    rms_sources={
                        "open": lied_src / "open.rms",
                        "coast": {"path": lied_src / "coast.rms", "includes_dir": lied_src / "includes"},
                    },
                )
            with self.assertRaisesRegex(ValueError, "引用完整性不符"):
                converted.pin_for_release(
                    lied_dir,
                    RULES,
                    rms_sources={
                        "open": lied_src / "open.rms",
                        "coast": {"path": lied_src / "coast.rms", "includes_dir": lied_src / "includes"},
                    },
                )

    def test_partial_certification_rejected_when_full_verification_required(self):
        """Partial certification (release-only pin or valid alternate base) is rejected whenever full verification is requested."""
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            standin.write(root)
            rel_ro, pin_ro = standin.write_wildlife_release(
                root, opening_book=None, relative_path="releases/999113/ro-strict"
            )
            rel_full, pin_full = standin.write_wildlife_release(
                root, opening_book=BASE, relative_path="releases/999113/full-strict"
            )
            alt_base = deepcopy(BASE)
            alt_base["stock"] = [250, 250, 120, 180]
            alt_base_path = root / "alt_base.json"
            alt_base_path.write_text(json.dumps(alt_base), encoding="utf8")
            base_path = root / "base.json"
            base_path.write_text(json.dumps(BASE), encoding="utf8")

            # 1. Release-only pin: full verification APIs / converted mode / preflight strict reject; release_only succeeds explicitly.
            with standin.pinned(wildlife_pin=pin_ro):
                pair_ro = converted.load("match", root)
                arena_pair = converted.load("arena", root)
                # Direct wildlife.opening strict flags reject partial certification.
                with self.assertRaisesRegex(ValueError, "开局未核验"):
                    wildlife.opening(BASE, rel_ro, rules=RULES, require_verified=True)
                with self.assertRaisesRegex(ValueError, "开局未核验"):
                    wildlife.opening(BASE, rel_ro, rules=RULES, require_opening_verified=True)
                with patch.dict(os.environ, {converted.WILDLIFE_KEY: str(rel_ro)}):
                    with self.assertRaisesRegex(ValueError, "开局未核验"):
                        wildlife.opening(BASE, "converted", rules=RULES)
                    with self.assertRaisesRegex(ValueError, "开局未核验"):
                        wildlife.opening(BASE, "release_only", rules=RULES, require_verified=True)
                    ro_direct = wildlife.opening(BASE, "release_only", rules=RULES)
                    self.assertFalse(ro_direct["systems"]["wildlife"]["provenance"]["opening"]["verified"])

                    # Preflight with wildlife="converted" rejects partial certification, while wildlife="release_only" passes!
                    pf_conv = preflight.preflight(RULES, BASE, wildlife="converted")
                    self.assertFalse(pf_conv["ok"])
                    self.assertFalse(pf_conv["wildlife"]["ok"])
                    self.assertTrue(pf_conv["wildlife"]["release_verified"])
                    self.assertFalse(pf_conv["wildlife"]["opening_verified"])
                    self.assertFalse(pf_conv["wildlife"]["verified"])

                    pf_ro = preflight.preflight(RULES, BASE, wildlife="release_only")
                    self.assertTrue(pf_ro["ok"], pf_ro)
                    self.assertEqual(pf_ro["wildlife"]["mode"], "release_only")
                    self.assertTrue(pf_ro["wildlife"]["release_verified"])
                    self.assertFalse(pf_ro["wildlife"]["opening_verified"])
                    self.assertFalse(pf_ro["wildlife"]["verified"])

                    pf_ro_strict = preflight.preflight(RULES, BASE, wildlife="release_only", require_verified_wildlife=True)
                    self.assertFalse(pf_ro_strict["ok"])
                    self.assertFalse(pf_ro_strict["wildlife"]["ok"])

                # Preflight with explicit release path + require_verified_wildlife=True rejects partial certification!
                pf_path_strict = preflight.preflight(RULES, BASE, wildlife=rel_ro, require_verified_wildlife=True)
                self.assertFalse(pf_path_strict["ok"])
                self.assertTrue(pf_path_strict["wildlife"]["release_verified"])
                self.assertFalse(pf_path_strict["wildlife"]["opening_verified"])
                self.assertFalse(pf_path_strict["wildlife"]["verified"])

                # Preflight on pre-derived partial book with require_verified_wildlife=True rejects!
                ro_book = wildlife.opening(BASE, rel_ro, rules=RULES)
                pf_book_strict = preflight.preflight(RULES, ro_book, require_verified_wildlife=True)
                self.assertFalse(pf_book_strict["ok"])
                self.assertTrue(pf_book_strict["wildlife"]["release_verified"])
                self.assertFalse(pf_book_strict["wildlife"]["opening_verified"])
                self.assertFalse(pf_book_strict["wildlife"]["verified"])

                # Preflight with disabled / illustrative + require_verified_wildlife=True rejects!
                self.assertFalse(preflight.preflight(RULES, BASE, require_verified_wildlife=True)["ok"])
                self.assertFalse(preflight.preflight(RULES, BASE, wildlife="illustrative", require_verified_wildlife=True)["ok"])

                # converted.wildlife_opening & bind_jobs: mode="auto" -> illustrative; mode="converted" -> reject; mode="release_only" -> ok.
                auto_book = converted.wildlife_opening(pair_ro)
                self.assertEqual(auto_book["systems"]["wildlife"]["provenance"]["kind"], "illustrative")
                self.assertEqual(digest(auto_book), digest(converted.wildlife_opening(pair_ro, mode="illustrative")))
                with self.assertRaisesRegex(ValueError, "开局未核验"):
                    converted.wildlife_opening(pair_ro, mode="converted")
                with self.assertRaisesRegex(ValueError, "开局未核验"):
                    converted.wildlife_opening(pair_ro, source=rel_ro)
                ro_pair_book = converted.wildlife_opening(pair_ro, mode="release_only")
                self.assertEqual(ro_pair_book["systems"]["wildlife"]["provenance"]["kind"], "converted")
                self.assertFalse(ro_pair_book["systems"]["wildlife"]["provenance"]["opening"]["verified"])

                cfg_b = dict(limit_s=4, hz=2, interval=2)
                with self.assertRaisesRegex(ValueError, "开局未核验"):
                    converted.bind_jobs([dict(id="b1", mode="match", seed=1, config=cfg_b, wildlife="converted")], pair_ro, arena_pair)
                bound_ro = converted.bind_jobs(
                    [dict(id="b2", mode="match", seed=1, config=cfg_b, wildlife="release_only")],
                    pair_ro,
                    arena_pair,
                )
                self.assertEqual(digest(bound_ro[0]["book"]), digest(ro_pair_book))

                # CLI match / viewer / session new under configured pair: 'converted' rejected, 'release_only' succeeds!
                with self.assertRaisesRegex(ValueError, "开局未核验"):
                    cli_execute(
                        cli_parser().parse_args([
                            "match", "--rules", str(pair_ro.rules_path), "--openings", str(pair_ro.options_path),
                            "--seconds", "4", "--seed", "2", "--wildlife", "converted",
                        ]),
                        pair=pair_ro,
                    )
                cli_ro = cli_execute(
                    cli_parser().parse_args([
                        "match", "--rules", str(pair_ro.rules_path), "--openings", str(pair_ro.options_path),
                        "--seconds", "4", "--seed", "2", "--wildlife", "release_only",
                    ]),
                    pair=pair_ro,
                )
                self.assertTrue(cli_ro["systems"]["wildlife"]["release_verified"])
                self.assertFalse(cli_ro["systems"]["wildlife"]["opening_verified"])
                self.assertFalse(cli_ro["systems"]["wildlife"]["verified"])

                v_ro = viewer_generate(
                    viewer_parser().parse_args([
                        "match", "--rules", str(pair_ro.rules_path), "--openings", str(pair_ro.options_path),
                        "--seconds", "4", "--seed", "2", "--wildlife", "release_only",
                    ]),
                    pair=pair_ro,
                )
                self.assertTrue(v_ro["frames"][0]["views"]["ref"]["wildlife"])

                # Session created from release_only preserves exact mode across save/load/fork,
                # and refuses silent upgrade if pin later becomes full-verified!
                sess_ro = Session.match(Match(limit_s=12), seed=3, rules=RULES, book=ro_pair_book, manual=(1, 2))
                sess_ro.step({1: [], 2: []})
                blob_ro = sess_ro.dumps()
                reloaded_ro = Session.loads(blob_ro).fork()
                sess_ro.step({1: [], 2: []})
                reloaded_ro.step({1: [], 2: []})
                self.assertEqual(reloaded_ro.checksum, sess_ro.checksum)
                s_ro_w = reloaded_ro.referee_report()["systems"]["wildlife"]
                self.assertTrue(s_ro_w["release_verified"])
                self.assertFalse(s_ro_w["opening_verified"])
                self.assertFalse(s_ro_w["verified"])

            # Loading the release_only session archive when pin is removed or replaced with full pin -> ReplayError!
            with self.assertRaises(ReplayError):
                Session.loads(blob_ro)

            # 2. Full matched pin: full verification passes; alternate base still rejects full verification; release_only rejects full match!
            with standin.pinned(wildlife_pin=pin_full):
                with self.assertRaises(ReplayError):
                    Session.loads(blob_ro)

                pair_full = converted.load("match", root)
                with self.assertRaisesRegex(ValueError, "完整核验"):
                    converted.wildlife_opening(pair_full, mode="release_only")

                # Full match passes strict preflight & CLI --require-verified-wildlife.
                with patch.dict(os.environ, {converted.WILDLIFE_KEY: str(rel_full)}):
                    pf_full_conv = preflight.preflight(RULES, BASE, wildlife="converted", require_verified_wildlife=True)
                    self.assertTrue(pf_full_conv["ok"], pf_full_conv)
                    self.assertEqual(pf_full_conv["wildlife"]["mode"], "converted")
                    self.assertTrue(pf_full_conv["wildlife"]["verified"])

                    pf_full_ro = preflight.preflight(RULES, BASE, wildlife="release_only")
                    self.assertFalse(pf_full_ro["ok"])

                    # Alternate base under full pin: wildlife="converted" & require_verified_wildlife=True REJECT,
                    # while wildlife="release_only" and wildlife=rel_full (non-strict) SUCCEED with explicit partial status!
                    pf_alt_conv = preflight.preflight(RULES, alt_base, wildlife="converted")
                    self.assertFalse(pf_alt_conv["ok"])
                    self.assertTrue(pf_alt_conv["wildlife"]["release_verified"])
                    self.assertFalse(pf_alt_conv["wildlife"]["opening_verified"])
                    self.assertFalse(pf_alt_conv["wildlife"]["verified"])

                    pf_alt_ro = preflight.preflight(RULES, alt_base, wildlife="release_only")
                    self.assertTrue(pf_alt_ro["ok"], pf_alt_ro)
                    self.assertEqual(pf_alt_ro["wildlife"]["mode"], "release_only")
                    self.assertTrue(pf_alt_ro["wildlife"]["release_verified"])
                    self.assertFalse(pf_alt_ro["wildlife"]["opening_verified"])
                    self.assertFalse(pf_alt_ro["wildlife"]["verified"])

                    pf_alt_strict = preflight.preflight(RULES, alt_base, wildlife=rel_full, require_verified_wildlife=True)
                    self.assertFalse(pf_alt_strict["ok"])
                    self.assertTrue(pf_alt_strict["wildlife"]["release_verified"])
                    self.assertFalse(pf_alt_strict["wildlife"]["opening_verified"])

                with self.assertRaisesRegex(ValueError, "开局未核验"):
                    wildlife.opening(alt_base, rel_full, rules=RULES, require_verified=True)

                # Preflight CLI --require-verified-wildlife exits 0 on full match and 1 on alternate base!
                buf_ok = StringIO()
                with redirect_stdout(buf_ok):
                    preflight.main([
                        "--rules", str(SIM / "standard.json"), "--openings", str(base_path),
                        "--wildlife", str(rel_full), "--require-verified-wildlife",
                    ])
                self.assertTrue(json.loads(buf_ok.getvalue())["ok"])

                buf_bad = StringIO()
                with redirect_stdout(buf_bad), self.assertRaises(SystemExit) as ctx_pf:
                    preflight.main([
                        "--rules", str(SIM / "standard.json"), "--openings", str(alt_base_path),
                        "--wildlife", str(rel_full), "--require-verified-wildlife",
                    ])
                self.assertEqual(ctx_pf.exception.code, 1)
                pf_cli_bad = json.loads(buf_bad.getvalue())
                self.assertFalse(pf_cli_bad["ok"])
                self.assertTrue(pf_cli_bad["wildlife"]["release_verified"])
                self.assertFalse(pf_cli_bad["wildlife"]["opening_verified"])

    def test_studio_cli_refuses_empty_or_unverified_wildlife_before_listening(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            standin.write(root)
            rel_dir, _ = standin.write_wildlife_release(root)
            for flag_val in ("", str(rel_dir), str(root / "missing")):
                with self.subTest(wildlife=flag_val):
                    proc = subprocess.run(
                        [sys.executable, "-B", "-X", "utf8", "-m", "sim.studio", "--profiles", str(root),
                         "--wildlife", flag_val, "--no-browser", "--builtin-only"],
                        capture_output=True, text=True, encoding="utf-8", check=False, timeout=30,
                    )
                    self.assertNotEqual(proc.returncode, 0)
                    self.assertNotIn("http://", proc.stdout)


class W7WeightsScalingAndPlacement(unittest.TestCase):
    def test_omitting_w7_fields_preserves_exact_baseline_digests_and_checksums(self):
        self.assertEqual(digest(DEMO_BOOK), "9a4c8dbc77c854eb9426fde02d2fea993ccc563ed6e1a49f37860691c10f8b7d")
        self.assertEqual(
            digest(DEMO_BOOK["systems"]["wildlife"]),
            "2bdade83ea2317e9965723695d62f3e724e35083e1845166bb47459a38f4c0e1",
        )
        baseline = {
            ("open", 0): "9e3dfdbf3a886a73facad3725e504bf3d0f32615a48386ad66f6187050a5e451",
            ("open", 5): "6e7fede24008a2fdee497e12b8be3e5c078a91fa7d7caacefe348417e15ddaf7",
            ("open", 17): "5a58a8a09e607a442f31c71432052c379828e5afd9241cf66f784a9188e4f5f7",
            ("coast", 0): "fc60088a5fe3f7c4eef1af1f853f5047f6c684c1a932d12c90c41a7e76e2ac22",
            ("coast", 5): "ba9ffed58aa08c95ba6c10b17705be53bdc475ef43a7d8f7a1ecfae13ef5dade",
            ("coast", 17): "2b08967f94c60df05c8911c5c792d440c146748e0b3a2e9107ba4ca1b49dc84b",
            ("islands", 0): "ea8ae8090420a4a21ab144ab0bb5905cfcbee670d11804926b431b76f27c5a51",
            ("islands", 5): "6c76801d85b2b06f497ccc66c5cfbbb82a1586f2da4b88b6861a619fbd1a5307",
            ("islands", 17): "bc542c5d9614015a836bef2b27101c506cfc9edb3347dcb6b7097420cf8de03b",
        }
        for (terrain, seed), want in baseline.items():
            with self.subTest(terrain=terrain, seed=seed):
                w, _ = setup(Match(terrain=terrain), seed=seed, rules=RULES, book=DEMO_BOOK)
                self.assertEqual(w.checksum(), want)

    def test_duplicate_species_weights_aggregate_67_33_deterministically_not_50_50(self):
        def make_book(groups):
            prof = wildlife.load()
            prof["groups"] = groups
            return wildlife.opening(BASE, prof, rules=RULES)

        # 34 sheep + 33 sheep + 33 goat MUST aggregate to 67/33, identical to [67, 33] and dict and float forms.
        dup_list = make_book([
            {"species": ["sheep", "sheep", "goat"], "weights": [34, 33, 33], "count": 4, "distance": [4, 5], "spread": 1.5},
            {"species": ["sheep", "goat", "sheep"], "weights": [34, 33, 33], "count": 2, "distance": [10, 14], "spread": 1},
        ])
        agg_list = make_book([
            {"species": ["sheep", "goat"], "weights": [67, 33], "count": 4, "distance": [4, 5], "spread": 1.5},
            {"species": ["sheep", "goat"], "weights": [67, 33], "count": 2, "distance": [10, 14], "spread": 1},
        ])
        dict_form = make_book([
            {"species": ["sheep", "goat"], "weights": {"sheep": 67, "goat": 33}, "count": 4, "distance": [4, 5], "spread": 1.5},
            {"species": ["sheep", "goat"], "weights": {"sheep": 67, "goat": 33}, "count": 2, "distance": [10, 14], "spread": 1},
        ])
        float_form = make_book([
            {"species": ["sheep", "sheep", "goat"], "weights": [0.34, 0.33, 0.33], "count": 4, "distance": [4, 5], "spread": 1.5},
            {"species": ["sheep", "goat"], "weights": [0.67, 0.33], "count": 2, "distance": [10, 14], "spread": 1},
        ])

        # Exact deterministic equivalence across all 4 representations AND consistent species across both groups!
        counts = Counter()
        for seed in range(180):
            w_dup, _ = setup(Match(), seed=seed, rules=RULES, book=dup_list)
            picked = {a.species for a in w_dup.livestock.animals.values()}
            self.assertEqual(len(picked), 1, f"both herd groups on seed {seed} should share one species")
            sp = next(iter(picked))
            counts[sp] += 1
            if seed < 12:
                for alt_name, alt_book in (("agg", agg_list), ("dict", dict_form), ("float", float_form)):
                    w_alt, _ = setup(Match(), seed=seed, rules=RULES, book=alt_book)
                    self.assertEqual(
                        w_dup.livestock.referee(w_dup),
                        w_alt.livestock.referee(w_alt),
                        f"seed {seed} mismatch vs {alt_name}",
                    )
                    self.assertEqual(w_dup.checksum(), w_alt.checksum())
                # Mirror symmetry with weighted draw.
                w_rev, _ = setup(Match(), seed=seed, rules=RULES, book=dup_list, reverse=True)
                self.assertEqual(
                    [(k, r[1], (w_dup.grid.width - r[4][0], r[4][1])) for k, r in w_dup.livestock.referee(w_dup)],
                    [(k, r[1], r[4]) for k, r in w_rev.livestock.referee(w_rev)],
                )

        # Empirical ratio over 180 seeds: expected 120.6 sheep (~67%), strictly well above 50% (90).
        self.assertGreater(counts["sheep"], 104, f"expected ~67% sheep, not 50/50: {counts}")
        self.assertLess(counts["sheep"], 140, f"expected ~67% sheep: {counts}")
        self.assertGreater(counts["goat"], 40, f"expected ~33% goat: {counts}")

        # Invalid weight forms rejected.
        for bad_group in (
            {"species": ["sheep", "goat"], "weights": [67], "count": 2, "distance": [4, 5]},
            {"species": ["sheep", "goat"], "weights": [0, 100], "count": 2, "distance": [4, 5]},
            {"species": ["sheep", "goat"], "weights": [-1, 100], "count": 2, "distance": [4, 5]},
            {"species": ["sheep", "goat"], "weights": [True, 1], "count": 2, "distance": [4, 5]},
            {"species": ["sheep", "goat"], "weights": [None, 33], "count": 2, "distance": [4, 5]},
            {"species": ["sheep", "goat"], "weights": None, "count": 2, "distance": [4, 5]},
            {"species": ["sheep", "sheep", "goat"], "weights": {"sheep": 67, "goat": 33}, "count": 2, "distance": [4, 5]},
            {"species": ["sheep", "goat"], "weights": {"sheep": 67}, "count": 2, "distance": [4, 5]},
            {"species": ["sheep", "goat"], "weights": {"sheep": 67, "goat": 33, "turkey": 1}, "count": 2, "distance": [4, 5]},
        ):
            with self.subTest(bad_group=bad_group), self.assertRaises(ValueError):
                make_book([bad_group])

    def test_provable_seat_and_map_size_scaling_refuses_unknown_or_conflicting_rules(self):
        def make_book(groups):
            prof = wildlife.load()
            prof["groups"] = groups
            return wildlife.opening(BASE, prof, rules=RULES)

        # Explicit seats & map_size predicates + provable by_seats & by_area scaling.
        book_seats = make_book([
            {
                "species": "sheep", "count": 2, "distance": [4, 6], "spread": 1.5,
                "scale": {"target": "repeats", "by_seats": {"2": 1, "3": 2}},
            },
            {
                "species": "deer", "count": 3, "distance": [10, 14], "spread": 2,
                "seats": [3, 4],
            },
        ])
        w2, _ = setup(Match(teams=(None, None)), seed=7, rules=RULES, book=book_seats)
        self.assertEqual(w2.livestock.tally["sheep/placed"], 4)   # 2 seats * 1 repeat * 2
        self.assertEqual(w2.livestock.tally.get("deer/placed", 0), 0)  # seats=[3,4] skipped for 2 seats

        w3, _ = setup(Match(teams=(1, 1, 2)), seed=7, rules=RULES, book=book_seats)
        self.assertEqual(w3.livestock.tally["sheep/placed"], 12)  # 3 seats * 2 repeats * 2
        self.assertEqual(w3.livestock.tally["deer/placed"], 9)    # 3 seats * 3

        # Uncovered seat count raises UnknownParameter (never guesses original scaling formula!).
        with self.assertRaises(wildlife.UnknownParameter):
            setup(Match(teams=(1, 1, 2, 2)), seed=7, rules=RULES, book=book_seats)

        # Provable map_size filter and by_area count scaling.
        area2 = w2.grid.width * w2.grid.height
        area3 = w3.grid.width * w3.grid.height
        self.assertNotEqual(area2, area3)
        lo_area, hi_area = min(area2, area3), max(area2, area3)
        book_area = make_book([
            {
                "species": "sheep", "count": 2, "distance": [4, 6], "spread": 2,
                "scale": {
                    "target": "count",
                    "by_area": [
                        {"min_area": 1, "max_area": lo_area, "value": 2},
                        {"min_area": lo_area + 1, "max_area": hi_area, "value": 4},
                    ],
                },
            },
            {
                "species": "boar", "count": 1, "distance": [10, 14], "spread": 0,
                "map_size": {"min_area": lo_area + 1},
            },
        ])
        wa2, _ = setup(Match(teams=(None, None)), seed=9, rules=RULES, book=book_area)
        wa3, _ = setup(Match(teams=(1, 1, 2)), seed=9, rules=RULES, book=book_area)
        self.assertEqual(wa2.livestock.tally["sheep/placed"], 4 if area2 == lo_area else 8)
        self.assertEqual(wa3.livestock.tally["sheep/placed"], 12 if area3 == hi_area else 6)
        self.assertEqual(wa2.livestock.tally.get("boar/placed", 0), 0 if area2 == lo_area else 2)
        self.assertEqual(wa3.livestock.tally.get("boar/placed", 0), 3 if area3 == hi_area else 0)

        # Uncovered map area raises UnknownParameter (never guesses).
        with self.assertRaises(wildlife.UnknownParameter):
            setup(Match(teams=(None, None), spacing=60), seed=9, rules=RULES, book=book_area)

        # Conflicting, null, overlapping, unknown, or out-of-lattice scaling/RMS directives rejected.
        bad_groups = [
            {"species": "sheep", "count": 2, "distance": [4, 5], "scale": None},
            {"species": "sheep", "count": 2, "distance": [4, 5],
             "scale": {"target": "repeats", "by_seats": {"2": 1}, "by_area": [{"min_area": 1, "max_area": 9999, "value": 1}]}},
            {"species": "sheep", "count": 2, "distance": [4, 5], "repeats": 2,
             "scale": {"target": "repeats", "by_seats": {"2": 2}}},
            {"species": "sheep", "count": 2, "distance": [4, 5], "spread": 0,
             "scale": {"target": "count", "by_seats": {"2": 2}}},  # 2 > lattice_capacity(0) = 1
            {"species": "sheep", "count": 2, "distance": [4, 5],
             "scale": {"target": "repeats", "by_area": [
                 {"min_area": 1, "max_area": 5000, "value": 1},
                 {"min_area": 5000, "max_area": 9000, "value": 2},
             ]}},
            {"species": "sheep", "count": 2, "distance": [4, 5], "set_scaling_to_map_size": True},
            {"species": "sheep", "count": 2, "distance": [4, 5], "actor_area": 1},
            {"species": "sheep", "count": 2, "distance": [4, 5], "terrain_to_place_on": "GRASS"},
            {"species": "sheep", "count": 2, "distance": [4, 5], "group_variance": 1},
            {"species": "sheep", "count": 2, "distance": [4, 5], "seats": [4, 2]},
            {"species": "sheep", "count": 2, "distance": [4, 5], "map_size": {}},
            {"species": "sheep", "count": 2, "distance": [4, 5], "map_size": {"min_width": 80, "max_width": 60}},
            {"species": "sheep", "count": 2, "distance": [4, 5], "avoid_forest_zone": None},
            {"species": "sheep", "count": 2, "distance": [4, 5], "avoid_cliff_zone": -1},
            {"species": "sheep", "count": 2, "distance": [4, 5], "min_group_separation": -0.5},
            {"species": "sheep", "count": 2, "distance": [4, 5], "min_distance_to_map_edge": None},
        ]
        for bad in bad_groups:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                make_book([bad])

    def test_placement_constraints_bounds_separation_forest_cliff_reachability_and_fairness(self):
        prof = wildlife.load()
        prof["groups"] = [
            {
                "species": ["sheep", "sheep", "goat"],
                "weights": [34, 33, 33],
                "count": 3,
                "distance": [5, 8],
                "spread": 1.5,
                "min_group_separation": 6,
                "avoid_forest_zone": 2,
                "avoid_cliff_zone": 2,
                "min_distance_to_map_edge": 5,
            },
            {
                "species": "deer",
                "count": 3,
                "distance": [10, 15],
                "spread": 2,
                "min_group_separation": 6,
                "avoid_forest_zone": 2,
                "avoid_cliff_zone": 2,
                "min_distance_to_map_edge": 5,
            },
            {
                "species": ["boar", "javelina"],
                "weights": [70, 30],
                "count": 1,
                "repeats": 2,
                "distance": [10, 15],
                "spread": 0,
                "min_group_separation": 6,
                "avoid_forest_zone": 2,
                "avoid_cliff_zone": 2,
                "min_distance_to_map_edge": 5,
            },
        ]
        book = wildlife.opening(BASE, prof, rules=RULES)

        for teams in ((None, None), (1, 1, 2), (1, 1, 2, 2)):
            for seed in (3, 17):
                with self.subTest(teams=teams, seed=seed):
                    w, _ = setup(Match(teams=teams, spacing=42), seed=seed, rules=RULES, book=book)
                    w_rev, _ = setup(Match(teams=teams, spacing=42), seed=seed, rules=RULES, book=book, reverse=True)
                    audit(w)
                    audit(w_rev)
                    self.assertEqual(w.livestock.unplaced, [])
                    self.assertEqual(w_rev.livestock.unplaced, [])

                    # Exact mirror symmetry across all W7 constraints!
                    here = w.livestock.referee(w)
                    there = w_rev.livestock.referee(w_rev)
                    self.assertEqual(
                        [(k, r[1], (w.grid.width - r[4][0], r[4][1]), r[7]) for k, r in here],
                        [(k, r[1], r[4], r[7]) for k, r in there],
                    )

                    homes = {k: next(u.pos for u in w.units.values() if u.owner == k and u.kind == "town_center")
                             for k in w.players}
                    forest_cells = set(w.grid.forest)
                    cliff_cells = {
                        (x, y)
                        for y, row in enumerate(w.grid.rows)
                        for x, ch in enumerate(row)
                        if ch == "#"
                    }
                    self.assertTrue(forest_cells, "combined.json landscape should contain real forests")
                    self.assertTrue(cliff_cells, "combined.json landscape should contain real cliffs")

                    shares = {k: Counter() for k in homes}
                    food_per_seat = Counter()
                    by_seat_species = {k: {} for k in homes}
                    for uid, (_, sp, _, _, pos, *_) in here:
                        cx, cy = floor(pos[0]), floor(pos[1])
                        # Map edge margin >= 5
                        self.assertGreaterEqual(pos[0], 5.0)
                        self.assertLessEqual(pos[0], w.grid.width - 5.0)
                        self.assertGreaterEqual(pos[1], 5.0)
                        self.assertLessEqual(pos[1], w.grid.height - 5.0)
                        # Dry land & reachable from owning seat's starting villager
                        self.assertEqual(w.grid.rows[cy][cx], ".")
                        nearest = min(homes, key=lambda k: dist(homes[k], pos))
                        self.assertIn((cx, cy), _reachable(w, nearest))
                        # Avoid forest zone 2: Chebyshev distance > 2 from every forest tile
                        for fx, fy in forest_cells:
                            self.assertGreater(max(abs(cx - fx), abs(cy - fy)), 2)
                        # Avoid cliff zone 2: Chebyshev distance > 2 from every cliff tile
                        for qx, qy in cliff_cells:
                            self.assertGreater(max(abs(cx - qx), abs(cy - qy)), 2)
                        shares[nearest][sp] += 1
                        food_per_seat[nearest] += w.nodes[uid].amount
                        by_seat_species[nearest].setdefault(sp, []).append(pos)

                    # Team & seat fairness: identical species counts and food totals per seat.
                    self.assertEqual(len({tuple(sorted(s.items())) for s in shares.values()}), 1, shares)
                    self.assertEqual(len(set(food_per_seat.values())), 1, food_per_seat)

                    # Min group separation >= 6 between distinct species groups (and across seats!).
                    all_groups = []
                    for k, sp_map in by_seat_species.items():
                        for sp, pts in sp_map.items():
                            # Boar has repeats=2 (2 single-animal groups per seat), so each boar is its own group.
                            if sp in ("boar", "javelina"):
                                for p in pts:
                                    all_groups.append([p])
                            else:
                                all_groups.append(pts)
                    for i, ga in enumerate(all_groups):
                        for gb in all_groups[i + 1:]:
                            for pa in ga:
                                for pb in gb:
                                    self.assertGreaterEqual(dist(pa, pb), 6.0 - 1e-9)

    def test_failed_group_never_adds_partial_food_and_records_unplaced_cleanly(self):
        prof = wildlife.load()
        prof["groups"] = [
            {"species": "sheep", "count": 2, "distance": [4, 5], "spread": 1.5},
            # Impossible edge margin for a standard map: fails for all seats, zero partial food!
            {"species": "deer", "count": 3, "distance": [8, 12], "spread": 2, "min_distance_to_map_edge": 80},
            # Impossible min_group_separation with repeats=2: both repeats fail cleanly and are recorded!
            {"species": "boar", "count": 1, "repeats": 2, "distance": [10, 12], "spread": 0,
             "min_group_separation": 200},
        ]
        book = wildlife.opening(BASE, prof, rules=RULES)
        w, _ = setup(Match(teams=(1, 1, 2)), seed=5, rules=RULES, book=book, trace=True)
        audit(w)
        self.assertEqual(w.livestock.unplaced, ["deer:1", "boar:2#0", "boar:2#1"])
        self.assertEqual(w.livestock.tally["sheep/placed"], 6)
        self.assertEqual(w.livestock.tally.get("deer/placed", 0), 0)
        self.assertEqual(w.livestock.tally.get("boar/placed", 0), 0)
        unplaced_events = [e for e in w.events if e["event"] == "wildlife_unplaced"]
        self.assertEqual(len(unplaced_events), 3)
        self.assertEqual(unplaced_events[0]["species"], "deer")
        self.assertEqual((unplaced_events[1]["species"], unplaced_events[1]["repeat"]), ("boar", 0))
        self.assertEqual((unplaced_events[2]["species"], unplaced_events[2]["repeat"]), ("boar", 1))

    def test_short_recording_branch_ledger_seat_visibility_and_mock_native_parity(self):
        prof = wildlife.load()
        prof["groups"] = [
            {
                "species": ["sheep", "sheep", "goat"],
                "weights": [34, 33, 33],
                "count": 4,
                "distance": [4, 5],
                "spread": 1.5,
                "avoid_forest_zone": 1,
                "avoid_cliff_zone": 1,
                "min_distance_to_map_edge": 3,
            },
            {
                "species": "deer",
                "count": 3,
                "distance": [10, 14],
                "spread": 2,
                "min_group_separation": 5,
                "avoid_forest_zone": 1,
                "avoid_cliff_zone": 1,
            },
            {
                "species": ["boar", "javelina"],
                "weights": [65, 35],
                "count": 1,
                "distance": [10, 14],
                "spread": 0,
                "min_group_separation": 5,
                "avoid_forest_zone": 1,
                "avoid_cliff_zone": 1,
            },
            {
                "species": ["wolf", "jaguar"],
                "weights": [60, 40],
                "count": 2,
                "distance": [16, 21],
                "spread": 2,
                "min_group_separation": 5,
            },
        ]
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            rel_dir, pin = standin.write_wildlife_release(root, profile=prof)
            with standin.pinned(wildlife_pin=pin):
                book = wildlife.opening(BASE, rel_dir, rules=RULES)

                # 1. Short recording + Session save/load/fork + food/resource ledger + seat visibility.
                game = Session.match(Match(limit_s=120), seed=17, rules=RULES, book=book, manual=(1, 2))
                v1 = game.observe(1)
                v2 = game.observe(2)
                # Seat visibility: each seat sees only animals within sight, never enemy side's far wildlife.
                ref_count = len(game._world.systems.wildlife.referee(game._world))
                self.assertGreater(len(v1.wildlife), 0)
                self.assertLess(len(v1.wildlife), ref_count)
                self.assertNotIn("predator", {r[2] for r in v1.wildlife})
                self.assertNotIn("predator", {r[2] for r in v2.wildlife})
                # Issue gather orders on own herd so food is collected & decayed properly.
                herd_h = next(r[0] for r in v1.wildlife if r[2] == "herd")
                villagers = [u.id for u in v1.own if u.kind == "villager"]
                game.step({1: [Order(u, "gather", herd_h) for u in villagers], 2: []}, ticks=6)
                blob = game.dumps()
                loaded = Session.loads(blob)
                branch = loaded.fork()
                for _ in range(8):
                    game.step({1: [], 2: []}, ticks=6)
                    loaded.step({1: [], 2: []}, ticks=6)
                    branch.step({1: [], 2: []}, ticks=6)
                self.assertEqual(loaded.checksum, game.checksum)
                self.assertEqual(branch.checksum, game.checksum)
                self.assertEqual(branch.observe(1), game.observe(1))
                rep = branch.referee_report()["systems"]["wildlife"]
                self.assertTrue(rep["verified"])
                self.assertFalse(rep["calibrated"])
                self.assertFalse(rep["training_eligible"])
                for name, row in rep["species"].items():
                    if "food_left" in row:
                        sp_food = branch._world.systems.wildlife.species[name].food
                        self.assertEqual(
                            row["food_left"] + row["food_collected"] + row["food_decayed"],
                            sp_food * row["placed"],
                        )
                self.assertEqual(summarize(branch._world)["reconciliation"]["errors"], [])
                # Seat frame via viewer never leaks hidden animals.
                p1 = frame(branch._world, 1)["views"]["1"]["wildlife"]
                pref = frame(branch._world)["views"]["ref"]["wildlife"]
                self.assertLess(len(p1), len(pref))

                # 2. Python vs mock-native runtime parity on both mirrors.
                fake_lib = root / "mock_native.so"
                fake_lib.write_bytes(b"mock")
                from sim import native as sim_native

                def run_pair(rev, use_mock):
                    if use_mock:
                        with _mock_native_runtime(), sim_native.use_native(fake_lib):
                            return play(Match(limit_s=30), seed=17, rules=RULES, book=book, reverse=rev)
                    return play(Match(limit_s=30), seed=17, rules=RULES, book=book, reverse=rev)

                for rev in (False, True):
                    self.assertEqual(run_pair(rev, False), run_pair(rev, True))


if __name__ == "__main__":
    unittest.main()
