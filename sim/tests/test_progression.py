"""Unit and integration tests for data-driven opening adaptation and prerequisite progression."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.economy import audit
from sim.match import Match, _validate, openings
from sim.progression import (
    age_techs,
    next_actions,
    next_age_plan,
    plan_target,
    prepare,
    reachable_items,
)
from sim.run import run
from sim.settlement import Governor

STANDARD = Path(__file__).resolve().parents[1] / "standard.json"
BUDGET = (2000, 2000, 2000, 2000)


def _standard_raw():
    return Rules.load(STANDARD).export()


def _spawn_workers(world, owner, count, start_x=3.5, y=3.5, kind="villager"):
    ids = []
    for i in range(count):
        ids.append(world.spawn(owner, kind, (start_x + (i % 8) * 1.1, y + (i // 8) * 1.1)))
    return ids


class ProgressionPrepareTests(unittest.TestCase):
    def setUp(self):
        self.ref = Rules.load()
        self.std = Rules.load(STANDARD)
        self.book = openings()

    def test_legacy_reference_preserves_book_and_never_mutates_input(self):
        original = deepcopy(self.book)
        prepared = prepare(self.ref, self.book, "")
        self.assertEqual(prepared, original)
        self.assertIsNot(prepared, self.book)
        self.assertIsNot(prepared["develop"], self.book["develop"])
        prepared["develop"][0].append("tower")
        prepared["plans"]["balanced"]["army"][0].append("militia")
        self.assertEqual(self.book, original)

        with self.assertRaises(ValueError):
            prepare(self.ref, self.book, "unknown_civ")

    def test_standard_rules_adapt_develop_and_upgrades_per_civ(self):
        custom_book = deepcopy(self.book)
        custom_book["upgrades"].extend(["bloodlines", "naval_drill"])
        custom_book["plans"]["balanced"]["fleet"][2] = ["war_galley", "heavy_fire_ship"]
        snapshot = deepcopy(custom_book)

        results = {}
        for civ in ("", "agrarian", "maritime", "cavalry"):
            adapted = prepare(self.std, custom_book, civ)
            _validate(adapted, self.std, list(adapted["plans"]))
            results[civ] = adapted

        # Original book is never mutated.
        self.assertEqual(custom_book, snapshot)

        # Standard rules require >= 2 Castle buildings (monastery/university/workshop) and >= 2 Feudal.
        for civ, adapted in results.items():
            self.assertGreaterEqual(
                len({"stable", "range", "market", "smith"} & set(adapted["develop"][1])),
                2,
                civ,
            )
            self.assertGreaterEqual(
                len({"monastery", "university", "workshop"} & set(adapted["develop"][2])),
                2,
                civ,
            )

        # Data-driven choice: cavalry civ has 0.85x stable build time, so stable wins the tie.
        self.assertIn("stable", results["cavalry"]["develop"][1])
        self.assertNotIn("bloodlines", results["maritime"]["upgrades"])
        self.assertIn("bloodlines", results["cavalry"]["upgrades"])
        # Cavalry disables naval_drill: upgrade is stripped and fleet falls back to base ship lines.
        self.assertNotIn("naval_drill", results["cavalry"]["upgrades"])
        self.assertEqual(results["cavalry"]["plans"]["balanced"]["fleet"][2], ["galley", "fire_ship"])

    def test_disabled_scout_fallbacks_cost_guard_and_omission(self):
        # 1) Disabled scout with no recon peer in rules -> omit scout, do not gift knight or random infantry.
        raw = _standard_raw()
        raw["civilizations"]["foot_only"] = {"disabled": ["scout", "stable"]}
        rules = Rules.from_dict(raw)
        adapted = prepare(rules, self.book, "foot_only")
        _validate(adapted, rules, list(adapted["plans"]))
        start_kinds = [row[0] for row in adapted["start"]]
        self.assertEqual(start_kinds, ["villager", "villager", "villager"])
        self.assertNotIn("scout", adapted["plans"]["rush"]["army"][1])
        self.assertNotIn("knight", adapted["plans"]["balanced"]["army"][2])

        # 2) Disabled scout with an eligible cheap recon peer -> auto-selected.
        raw_recon = _standard_raw()
        raw_recon["types"]["runner"] = {
            "hp": 45,
            "speed": 1.2,
            "sight": 8,
            "attack": 4,
            "group": "infantry",
            "age": 1,
            "producer": "barracks",
            "cost": [20, 0, 50, 0],
            "seconds": 28,
        }
        raw_recon["civilizations"]["meso_like"] = {"disabled": ["scout", "stable"]}
        rules_recon = Rules.from_dict(raw_recon)
        adapted_recon = prepare(rules_recon, self.book, "meso_like")
        _validate(adapted_recon, rules_recon, list(adapted_recon["plans"]))
        self.assertEqual([row[0] for row in adapted_recon["start"]], ["villager", "villager", "villager", "runner"])

        # 3) Configurable fallback rejects expensive/high-tier unit ("knight"), accepts cheap peer ("spearman").
        book_cfg = deepcopy(self.book)
        book_cfg["fallbacks"] = {"start": {"scout": ["knight", "spearman"]}}
        adapted_cfg = prepare(rules, book_cfg, "foot_only")
        self.assertEqual([row[0] for row in adapted_cfg["start"]], ["villager", "villager", "villager", "spearman"])

        # 4) Configurable fallback with ONLY expensive unit -> rejected and omitted.
        book_expensive = deepcopy(self.book)
        book_expensive["fallbacks"] = {"start": {"scout": ["knight"]}}
        adapted_expensive = prepare(rules, book_expensive, "foot_only")
        self.assertEqual([row[0] for row in adapted_expensive["start"]], ["villager", "villager", "villager"])

        # 5) Explicit empty fallback omits scout even when an auto recon peer exists.
        book_omit = deepcopy(self.book)
        book_omit["fallbacks"] = {"start": {"scout": []}}
        adapted_omit = prepare(rules_recon, book_omit, "meso_like")
        self.assertEqual([row[0] for row in adapted_omit["start"]], ["villager", "villager", "villager"])

        # 6) Same-medium replacement via civ.replacements maps scout directly.
        raw_rep = _standard_raw()
        raw_rep["types"]["camel_scout"] = dict(raw_rep["types"]["scout"], attack=4)
        raw_rep["civilizations"]["desert_like"] = {"replacements": {"scout": "camel_scout"}}
        rules_rep = Rules.from_dict(raw_rep)
        adapted_rep = prepare(rules_rep, self.book, "desert_like")
        self.assertEqual(
            [row[0] for row in adapted_rep["start"]],
            ["villager", "villager", "villager", "camel_scout"],
        )

    def test_different_footprint_dropoff_replaces_mill_and_combined_depot(self):
        # Mill (footprint=2) disabled; granary has footprint=3 so it cannot use civ.replacements.
        raw = _standard_raw()
        raw["types"]["granary"] = {
            "hp": 700,
            "footprint": 3,
            "accepts": ["food"],
            "housing": 5,
            "shield": 5,
            "age": 1,
            "cost": [0, 125, 0, 0],
            "seconds": 40,
        }
        raw["types"]["farm"]["requires"] = []
        raw["types"]["farm"]["requires_any"] = ["mill", "granary"]
        raw["techs"]["feudal"]["requires_any"] = [
            "mill",
            "granary",
            "lumber_camp",
            "mining_camp",
            "barracks",
            "dock",
        ]
        raw["civilizations"]["granary_civ"] = {"disabled": ["mill"]}
        rules = Rules.from_dict(raw)

        adapted = prepare(rules, self.book, "granary_civ")
        _validate(adapted, rules, list(adapted["plans"]))
        self.assertEqual(adapted["depots"]["food"], "granary")
        self.assertIn("granary", adapted["develop"][0])
        self.assertNotIn("mill", adapted["develop"][0])

        # Single combined food+wood drop-off (footprint=3): distinct min_required=2 still adds a 2nd building!
        raw2 = _standard_raw()
        raw2["types"]["storehouse"] = {
            "hp": 800,
            "footprint": 3,
            "accepts": ["food", "wood"],
            "shield": 5,
            "age": 1,
            "cost": [0, 125, 0, 0],
            "seconds": 40,
        }
        raw2["types"]["farm"]["requires"] = []
        raw2["types"]["farm"]["requires_any"] = ["mill", "storehouse"]
        raw2["techs"]["feudal"]["requires_any"] = [
            "mill",
            "lumber_camp",
            "storehouse",
            "mining_camp",
            "barracks",
            "dock",
        ]
        raw2["civilizations"]["depot_civ"] = {"disabled": ["mill", "lumber_camp"]}
        rules2 = Rules.from_dict(raw2)

        adapted2 = prepare(rules2, self.book, "depot_civ")
        _validate(adapted2, rules2, list(adapted2["plans"]))
        self.assertEqual(adapted2["depots"]["food"], "storehouse")
        self.assertEqual(adapted2["depots"]["wood"], "storehouse")
        self.assertIn("storehouse", adapted2["develop"][0])
        # Distinct count in feudal.requires_any must be >= 2 (storehouse + mining_camp).
        feudal_hits = set(adapted2["develop"][0]) & set(rules2.techs["feudal"].requires_any)
        self.assertGreaterEqual(len(feudal_hits), 2)

    def test_replacement_monastery_and_distinct_requires_any(self):
        # 1) Same-footprint replacement via civ.replacements.
        raw = _standard_raw()
        raw["types"]["shrine"] = dict(raw["types"]["monastery"], cost=[0, 150, 0, 0])
        raw["civilizations"]["shrine_civ"] = {"replacements": {"monastery": "shrine"}}
        rules = Rules.from_dict(raw)
        adapted = prepare(rules, self.book, "shrine_civ")
        _validate(adapted, rules, list(adapted["plans"]))
        self.assertIn("shrine", adapted["develop"][2])
        self.assertNotIn("monastery", adapted["develop"][2])

        # 2) Disabled monastery + different-footprint abbey in imperial.requires_any.
        raw2 = _standard_raw()
        raw2["types"]["abbey"] = dict(raw2["types"]["monastery"], footprint=4, cost=[0, 160, 0, 0])
        raw2["techs"]["imperial"]["requires_any"] = ["monastery", "abbey", "university", "workshop"]
        raw2["civilizations"]["abbey_civ"] = {"disabled": ["monastery"]}
        rules2 = Rules.from_dict(raw2)
        adapted2 = prepare(rules2, self.book, "abbey_civ")
        _validate(adapted2, rules2, list(adapted2["plans"]))
        self.assertIn("abbey", adapted2["develop"][2])
        self.assertNotIn("monastery", adapted2["develop"][2])

        # 3) Replacement collapsing monastery -> university must NOT double-count university as 2 distinct items.
        raw3 = _standard_raw()
        raw3["types"]["university"]["footprint"] = 3
        raw3["civilizations"]["merged_civ"] = {"replacements": {"monastery": "university"}}
        rules3 = Rules.from_dict(raw3)
        book_only_uni = deepcopy(self.book)
        book_only_uni["develop"][2] = ["monastery"]
        adapted3 = prepare(rules3, book_only_uni, "merged_civ")
        self.assertIn("university", adapted3["develop"][2])
        self.assertIn("workshop", adapted3["develop"][2])

    def test_no_houses_and_no_stable_with_alternate_producer(self):
        # 1) free_housing + disabled house.
        raw = _standard_raw()
        raw["civilizations"]["nomad_like"] = {"free_housing": True, "disabled": ["house"]}
        rules = Rules.from_dict(raw)
        adapted = prepare(rules, self.book, "nomad_like")
        _validate(adapted, rules, list(adapted["plans"]))
        self.assertNotEqual(adapted["house"], "house")
        self.assertNotIn(adapted["house"], rules.civilizations["nomad_like"].disabled)

        # 2) Disabled house without free_housing, with alternative yurt.
        raw_yurt = _standard_raw()
        raw_yurt["types"]["yurt"] = dict(raw_yurt["types"]["house"], cost=[0, 30, 0, 0])
        raw_yurt["civilizations"]["yurt_civ"] = {"disabled": ["house"]}
        rules_yurt = Rules.from_dict(raw_yurt)
        adapted_yurt = prepare(rules_yurt, self.book, "yurt_civ")
        self.assertEqual(adapted_yurt["house"], "yurt")

        # 3) No stable, but knight has alternate producer "barracks" -> knight stays in army!
        raw_alt = _standard_raw()
        raw_alt["types"]["knight"]["producers"] = ["barracks"]
        raw_alt["civilizations"]["no_stable"] = {"disabled": ["stable"]}
        rules_alt = Rules.from_dict(raw_alt)
        adapted_alt = prepare(rules_alt, self.book, "no_stable")
        _validate(adapted_alt, rules_alt, list(adapted_alt["plans"]))
        self.assertIn("knight", adapted_alt["plans"]["balanced"]["army"][2])
        self.assertNotIn("stable", adapted_alt["develop"][1])

        # Verify next_actions uses alternate producer "barracks" for knight and never asks for disabled "stable".
        w_alt = World(
            Grid.plain(24, 20),
            [Slot(1, stock=BUDGET, age=3, cap=100, civ="no_stable")],
            rules=rules_alt,
            hz=1,
        )
        w_alt.spawn(1, "town_center", (6, 6))
        w_alt.spawn(1, "workshop", (12.5, 6.5))
        w_alt.spawn(1, "monastery", (16.5, 6.5))
        acts_alt = next_actions(w_alt.observe(1), rules_alt, adapted_alt, "balanced")
        self.assertIn("barracks", acts_alt)
        self.assertNotIn("stable", acts_alt)

        # 4) Disabled lumber_camp with different-footprint logging_yard + topological develop ordering.
        raw_wood = _standard_raw()
        raw_wood["types"]["logging_yard"] = {
            "hp": 650,
            "footprint": 3,
            "accepts": ["wood"],
            "age": 1,
            "cost": [0, 110, 0, 0],
            "seconds": 35,
        }
        raw_wood["techs"]["feudal"]["requires_any"] = [
            "mill",
            "lumber_camp",
            "logging_yard",
            "mining_camp",
            "barracks",
            "dock",
        ]
        raw_wood["civilizations"]["wood_yard_civ"] = {"disabled": ["lumber_camp"]}
        rules_wood = Rules.from_dict(raw_wood)
        book_topo = deepcopy(self.book)
        book_topo["develop"][1] = ["stable", "smith"]  # barracks omitted before stable
        adapted_wood = prepare(rules_wood, book_topo, "wood_yard_civ")
        _validate(adapted_wood, rules_wood, list(adapted_wood["plans"]))
        self.assertEqual(adapted_wood["depots"]["wood"], "logging_yard")
        self.assertIn("logging_yard", adapted_wood["develop"][0])
        self.assertNotIn("lumber_camp", adapted_wood["develop"][0])
        self.assertIn("barracks", adapted_wood["develop"][1])
        self.assertLess(
            adapted_wood["develop"][1].index("barracks"),
            adapted_wood["develop"][1].index("stable"),
        )

        # 5) No stable and plan had ONLY cavalry -> auto-fills a reachable land combat unit.
        raw_cav_only = _standard_raw()
        raw_cav_only["civilizations"]["no_stable"] = {"disabled": ["stable", "scout"]}
        rules_cav_only = Rules.from_dict(raw_cav_only)
        cav_book = deepcopy(self.book)
        cav_book["plans"]["balanced"]["army"][2] = ["knight"]
        adapted_cav = prepare(rules_cav_only, cav_book, "no_stable")
        _validate(adapted_cav, rules_cav_only, list(adapted_cav["plans"]))
        self.assertTrue(adapted_cav["plans"]["balanced"]["army"][2])
        self.assertNotIn("knight", adapted_cav["plans"]["balanced"]["army"][2])

    def test_unreachable_age_and_multi_seat_isolation(self):
        raw = _standard_raw()
        raw["civilizations"]["stuck_feudal"] = {
            "disabled": ["stable", "range", "market"],  # only smith left, min_required=2
        }
        raw["civilizations"]["fast_nomad"] = {
            "free_housing": True,
            "disabled": ["house", "scout"],
        }
        rules = Rules.from_dict(raw)
        original = deepcopy(self.book)

        b1 = prepare(rules, self.book, "stuck_feudal")
        b2 = prepare(rules, self.book, "fast_nomad")
        b3 = prepare(rules, self.book, "")
        self.assertEqual(self.book, original)

        # stuck_feudal has no reachable path to castle_age, yet prepare succeeds cleanly.
        _validate(b1, rules, list(b1["plans"]))
        self.assertNotIn("stable", b1["develop"][1])
        self.assertNotIn("range", b1["develop"][1])
        self.assertNotIn("market", b1["develop"][1])

        # Seat books are fully independent.
        self.assertEqual([r[0] for r in b2["start"]], ["villager", "villager", "villager"])
        self.assertIn("scout", [r[0] for r in b3["start"]])
        b1["develop"][0].append("barracks")
        self.assertNotIn("barracks", b2["develop"][0])
        self.assertNotIn("barracks", b3["develop"][0])


class ProgressionNextActionsTests(unittest.TestCase):
    def setUp(self):
        self.std = Rules.load(STANDARD)
        self.book = openings()

    def test_completed_vs_inflight_and_bypass_paths(self):
        raw = _standard_raw()
        raw["civilizations"]["castle_only_imp"] = {"disabled": ["monastery", "university"]}
        rules = Rules.from_dict(raw)

        # Seat 1: standard civ in Age 3 with workshop done and workers ready.
        w = World(
            Grid.plain(40, 28),
            [
                Slot(1, stock=(1200, 500, 900, 700), age=3, cap=100),
                Slot(2, stock=(1200, 500, 900, 700), age=3, cap=100, civ="castle_only_imp"),
            ],
            rules=rules,
            hz=1,
        )
        tc1 = w.spawn(1, "town_center", (6, 6))
        w.spawn(1, "workshop", (12.5, 6.5))
        w.spawn(1, "barracks", (16.5, 6.5))
        w.spawn(1, "range", (20.5, 6.5))
        w.spawn(1, "stable", (24.5, 6.5))
        w.spawn(1, "mill", (12, 12))
        w.spawn(1, "lumber_camp", (15, 12))
        w.spawn(1, "mining_camp", (18, 12))
        for i in range(6):
            w.spawn(1, "house", (4 + i * 3, 20))
        _spawn_workers(w, 1, 28, start_x=3.5, y=14.5)

        # Seat 2 (opponent) builds monastery + university: must NOT satisfy Seat 1!
        tc2 = w.spawn(2, "town_center", (34, 6))
        w.spawn(2, "workshop", (28.5, 12.5))
        for i in range(6):
            w.spawn(2, "house", (22 + i * 3, 24))
        _spawn_workers(w, 2, 28, start_x=27.5, y=16.5)

        # Seat 1 needs 1 more Castle building: monastery (175W) < university (200W) < castle (650S).
        acts1 = next_actions(w.observe(1), rules, self.book, "balanced")
        self.assertEqual(acts1[0], "monastery")
        self.assertNotIn("imperial", acts1)

        # Seat 2 has monastery & university disabled -> must use bypass_any ("castle")!
        acts2 = next_actions(w.observe(2), rules, self.book, "balanced")
        self.assertIn("castle", acts2)
        self.assertNotIn("monastery", acts2)
        self.assertNotIn("university", acts2)

        # Seat 1 starts a monastery foundation (in-flight): do NOT re-emit monastery or extra university,
        # and do NOT emit imperial until monastery finishes!
        mon = w.spawn(1, "monastery", (28.5, 6.5), foundation=True)
        acts1_inflight = next_actions(w.observe(1), rules, self.book, "balanced")
        self.assertNotIn("monastery", acts1_inflight)
        self.assertNotIn("university", acts1_inflight)
        self.assertNotIn("castle", acts1_inflight)
        self.assertNotIn("imperial", acts1_inflight)

        # Replace foundation with completed monastery -> imperial unlocks immediately!
        w.kill(w.units[mon], 0)
        w.spawn(1, "monastery", (28.5, 6.5))
        acts1_ready = next_actions(w.observe(1), rules, self.book, "balanced")
        self.assertEqual(acts1_ready[0], "imperial")

        # Queue imperial in TC (in-flight) -> imperial is no longer emitted!
        self.assertEqual(w.issue({1: [Order(tc1, "research", item="imperial")]})[0][2], "")
        acts1_queued = next_actions(w.observe(1), rules, self.book, "balanced")
        self.assertNotIn("imperial", acts1_queued)

        # Seat 2 starts castle foundation (bypass in-flight) -> waits, does not re-emit castle.
        c2 = w.spawn(2, "castle", (32, 13), foundation=True)
        self.assertNotIn("castle", next_actions(w.observe(2), rules, self.book, "balanced"))
        self.assertNotIn("imperial", next_actions(w.observe(2), rules, self.book, "balanced"))
        w.kill(w.units[c2], 0)
        w.spawn(2, "castle", (32, 13))
        self.assertEqual(next_actions(w.observe(2), rules, self.book, "balanced")[0], "imperial")
        # Seat 2's castle does not alter Seat 1's view or TC2.
        self.assertEqual(w.issue({2: [Order(tc2, "research", item="imperial")]})[0][2], "")
        audit(w)

    def test_cheap_bypass_preferred_when_better_than_requires_any(self):
        raw = _standard_raw()
        raw["types"]["grand_hall"] = {
            "hp": 1500,
            "footprint": 3,
            "age": 3,
            "cost": [0, 100, 0, 0],
            "seconds": 30,
        }
        raw["techs"]["imperial"]["bypass_any"] = ["castle", "grand_hall"]
        rules = Rules.from_dict(raw)

        w = World(Grid.plain(24, 20), [Slot(1, stock=BUDGET, age=3, cap=100)], rules=rules, hz=1)
        w.spawn(1, "town_center", (6, 6))
        # No workshop/monastery/university yet: grand_hall (100W) beats any 2 of requires_any (375W).
        plan = next_age_plan(w.observe(1), rules, self.book)
        self.assertIsNotNone(plan)
        self.assertEqual(plan.steps, ("grand_hall", "imperial"))
        self.assertEqual(plan.actionable, ("grand_hall",))

    def test_unit_requiring_optional_tech_requires_any(self):
        raw = _standard_raw()
        raw["techs"]["drill_a"] = {
            "producer": "barracks",
            "age": 2,
            "seconds": 30,
            "cost": [100, 0, 40, 0],
        }
        raw["techs"]["drill_b"] = {
            "producer": "smith",
            "age": 2,
            "seconds": 35,
            "cost": [120, 0, 50, 0],
        }
        raw["types"]["lancer"] = {
            "hp": 60,
            "speed": 1.0,
            "attack": 8,
            "age": 2,
            "producer": "barracks",
            "requires_any": ["drill_a", "drill_b"],
            "min_required": 1,
            "cost": [50, 0, 25, 0],
            "seconds": 22,
        }
        raw["civilizations"]["alt_drill"] = {"disabled": ["drill_a"]}
        rules = Rules.from_dict(raw)

        book = deepcopy(self.book)
        book["plans"]["balanced"]["army"][1] = ["lancer"]

        # Seat 1: both drills enabled, barracks finished -> picks cheaper ready drill_a!
        w = World(
            Grid.plain(32, 20),
            [
                Slot(1, stock=(400, 400, 200, 0), age=2, cap=100),
                Slot(2, stock=(400, 400, 200, 0), age=2, cap=100, civ="alt_drill"),
            ],
            rules=rules,
            hz=1,
        )
        w.spawn(1, "town_center", (6, 6))
        b1 = w.spawn(1, "barracks", (12.5, 6.5))
        w.spawn(1, "smith", (16.5, 6.5))
        w.spawn(1, "market", (21, 6))
        w.spawn(1, "mill", (6, 12))
        w.spawn(1, "lumber_camp", (9, 12))
        w.spawn(1, "mining_camp", (12, 12))

        acts = next_actions(w.observe(1), rules, book, "balanced")
        self.assertIn("drill_a", acts)
        self.assertNotIn("drill_b", acts)

        # Queue drill_a (in-flight): neither drill_a nor drill_b should be recommended!
        self.assertEqual(w.issue({1: [Order(b1, "research", item="drill_a")]})[0][2], "")
        acts_queued = next_actions(w.observe(1), rules, book, "balanced")
        self.assertNotIn("drill_a", acts_queued)
        self.assertNotIn("drill_b", acts_queued)

        # Seat 2: drill_a disabled, no smith yet -> builds smith first, then researches drill_b!
        w.spawn(2, "town_center", (26, 14))
        w.spawn(2, "barracks", (20.5, 14.5))
        acts2_no_smith = next_actions(w.observe(2), rules, book, "balanced")
        self.assertIn("smith", acts2_no_smith)
        self.assertNotIn("drill_b", acts2_no_smith)
        self.assertNotIn("drill_a", acts2_no_smith)

        w.spawn(2, "smith", (16.5, 14.5))
        acts2_with_smith = next_actions(w.observe(2), rules, book, "balanced")
        self.assertIn("drill_b", acts2_with_smith)
        self.assertNotIn("drill_a", acts2_with_smith)

    def test_destroyed_prerequisite_buildings_trigger_immediate_rebuild(self):
        w = World(
            Grid.plain(32, 24),
            [Slot(1, stock=(600, 300, 150, 0), age=2, cap=100)],
            rules=self.std,
            hz=1,
        )
        tc = w.spawn(1, "town_center", (6, 6))
        mill = w.spawn(1, "mill", (11, 6))
        w.spawn(1, "lumber_camp", (14, 6))
        w.spawn(1, "mining_camp", (17, 6))
        barracks = w.spawn(1, "barracks", (12.5, 11.5))
        smith = w.spawn(1, "smith", (16.5, 11.5))
        w.spawn(1, "range", (20.5, 11.5))

        # Everything intact in Age 2 (workers < target and no surplus above castle_age): nothing needed.
        self.assertEqual(next_actions(w.observe(1), self.std, self.book, "balanced"), ())

        # Destroy mill -> mill is immediately requested (food depot in active labor!).
        w.kill(w.units[mill], 0)
        self.assertIn("mill", next_actions(w.observe(1), self.std, self.book, "balanced"))
        w.spawn(1, "mill", (11, 6))

        # Destroy smith -> castle_age drops to 1/2 Feudal buildings -> smith is requested!
        w.kill(w.units[smith], 0)
        self.assertIn("smith", next_actions(w.observe(1), self.std, self.book, "balanced"))
        w.spawn(1, "smith", (16.5, 11.5))

        # Destroy barracks -> spearman/develop prerequisite missing -> barracks is requested!
        w.kill(w.units[barracks], 0)
        self.assertIn("barracks", next_actions(w.observe(1), self.std, self.book, "balanced"))
        w.spawn(1, "barracks", (12.5, 11.5))

        # Destroy TC in Age 2: town_center has age=3, so it must NOT be emitted illegally in Age 2!
        w.kill(w.units[tc], 0)
        self.assertNotIn("town_center", next_actions(w.observe(1), self.std, self.book, "balanced"))

        # In Age 3, a missing town_center IS legally constructible and top priority!
        w3 = World(Grid.plain(24, 20), [Slot(1, stock=BUDGET, age=3, cap=100)], rules=self.std, hz=1)
        w3.spawn(1, "villager", (6.5, 6.5))
        self.assertEqual(next_actions(w3.observe(1), self.std, self.book, "balanced")[0], "town_center")

    def test_no_premature_age_up_resource_consumption(self):
        # Age 2 with workers at target (21) and castle_age (800F, 200G) unlocked,
        # but stock=(700, 300, 150, 0) is short of castle_age.
        w = World(
            Grid.plain(36, 26),
            [Slot(1, stock=(700, 300, 150, 0), age=2, cap=100)],
            rules=self.std,
            hz=1,
        )
        tc = w.spawn(1, "town_center", (6, 6))
        w.spawn(1, "mill", (11, 6))
        w.spawn(1, "lumber_camp", (14, 6))
        w.spawn(1, "mining_camp", (17, 6))
        w.spawn(1, "barracks", (12.5, 11.5))
        w.spawn(1, "smith", (16.5, 11.5))
        w.spawn(1, "market", (22, 11))
        for i in range(5):
            w.spawn(1, "house", (4 + i * 3, 22))
        _spawn_workers(w, 1, 21, start_x=3.5, y=16.5)

        book = deepcopy(self.book)
        book["plans"]["balanced"]["army"][1] = ["archer", "swordsman"]

        acts_saving = next_actions(w.observe(1), self.std, book, "balanced")
        # castle_age is top priority; range (wood-only, 0 overlap with 800F/200G) is still allowed!
        self.assertEqual(acts_saving[0], "castle_age")
        self.assertIn("range", acts_saving)
        # Food/gold techs MUST be suppressed so we do not spend castle_age resources!
        self.assertNotIn("weapons_drill", acts_saving)
        self.assertNotIn("fletching", acts_saving)
        self.assertNotIn("forging", acts_saving)

        # With surplus stock (950F, 300W, 250G) above castle_age (800F, 200G) -> surplus=(150F, 300W, 50G):
        # weapons_drill (100F, 40G) fits in surplus, leaving (50F, 10G), so fletching (100F, 50G) is still withheld!
        w.players[1].stock = [950, 300, 250, 0]
        acts_surplus = next_actions(w.observe(1), self.std, book, "balanced")
        self.assertEqual(acts_surplus[0], "castle_age")
        self.assertIn("weapons_drill", acts_surplus)
        self.assertNotIn("fletching", acts_surplus)
        self.assertNotIn("forging", acts_surplus)

        # Once castle_age is queued (in-flight), food/gold techs are immediately released!
        self.assertEqual(w.issue({1: [Order(tc, "research", item="castle_age")]})[0][2], "")
        acts_inflight = next_actions(w.observe(1), self.std, book, "balanced")
        self.assertNotIn("castle_age", acts_inflight)
        self.assertIn("weapons_drill", acts_inflight)

        # Worker gate check: before reaching worker target, castle_age is NOT emitted yet.
        w_early = World(
            Grid.plain(32, 24),
            [Slot(1, stock=(900, 300, 300, 0), age=2, cap=100)],
            rules=self.std,
            hz=1,
        )
        w_early.spawn(1, "town_center", (6, 6))
        w_early.spawn(1, "smith", (12.5, 6.5))
        w_early.spawn(1, "market", (18, 6))
        _spawn_workers(w_early, 1, 5, start_x=3.5, y=14.5)
        acts_early = next_actions(w_early.observe(1), self.std, self.book, "balanced")
        self.assertNotIn("castle_age", acts_early)

    def test_naval_transition_only_when_water_observed_and_respects_disabled(self):
        book = deepcopy(self.book)
        book["plans"]["balanced"]["fleet"][2] = ["war_galley", "heavy_fire_ship"]

        # Land-only map (no water resources or contacts) -> no dock or naval_drill!
        w_land = World(Grid.plain(32, 24), [Slot(1, stock=BUDGET, age=3, cap=100)], rules=self.std, hz=1)
        w_land.spawn(1, "town_center", (6, 6))
        w_land.spawn(1, "workshop", (12.5, 6.5))
        w_land.spawn(1, "monastery", (16.5, 6.5))
        acts_land = next_actions(w_land.observe(1), self.std, book, "balanced")
        self.assertNotIn("dock", acts_land)
        self.assertNotIn("naval_drill", acts_land)

        # Coastal map with observed water resource:
        # Step 1: emits dock (not naval_drill yet because dock doesn't exist).
        w_sea = World(
            Grid.plain(32, 26, water_y=18),
            [
                Slot(1, stock=BUDGET, age=3, cap=100),
                Slot(2, stock=BUDGET, age=3, cap=100, civ="cavalry"),
            ],
            rules=self.std,
            hz=1,
        )
        w_sea.spawn(1, "town_center", (6, 12))
        w_sea.spawn(1, "workshop", (12.5, 12.5))
        w_sea.spawn(1, "monastery", (16.5, 12.5))
        w_sea.resource("food", (6.5, 19.5), 1000, medium="water")

        acts_sea1 = next_actions(w_sea.observe(1), self.std, book, "balanced")
        self.assertIn("dock", acts_sea1)
        self.assertNotIn("naval_drill", acts_sea1)

        # Step 2: dock is a foundation -> waits for dock to finish!
        dock_f = w_sea.spawn(1, "dock", (12.5, 19.5), foundation=True)
        acts_sea2 = next_actions(w_sea.observe(1), self.std, book, "balanced")
        self.assertNotIn("dock", acts_sea2)
        self.assertNotIn("naval_drill", acts_sea2)

        # Step 3: dock finishes -> emits naval_drill!
        w_sea.kill(w_sea.units[dock_f], 0)
        w_sea.spawn(1, "dock", (12.5, 19.5))
        acts_sea3 = next_actions(w_sea.observe(1), self.std, book, "balanced")
        self.assertIn("naval_drill", acts_sea3)

        # Seat 2 (cavalry civ, naval_drill disabled): never emits naval_drill even with finished dock.
        w_sea.spawn(2, "town_center", (24, 12))
        w_sea.spawn(2, "dock", (24.5, 19.5))
        acts_cav_sea = next_actions(w_sea.observe(2), self.std, book, "balanced")
        self.assertNotIn("naval_drill", acts_cav_sea)

    def test_no_houses_free_housing_never_emits_house_and_unreachable_cycle_terminates(self):
        raw = _standard_raw()
        raw["civilizations"]["nomad_like"] = {"free_housing": True, "disabled": ["house"]}
        # Add a cyclic requirement pair to verify cycle guard.
        raw["types"]["loop_a"] = {
            "hp": 500,
            "footprint": 2,
            "age": 1,
            "cost": [0, 50, 0, 0],
            "seconds": 10,
            "requires": ["loop_b"],
        }
        raw["types"]["loop_b"] = {
            "hp": 500,
            "footprint": 2,
            "age": 1,
            "cost": [0, 50, 0, 0],
            "seconds": 10,
            "requires": ["loop_a"],
        }
        rules = Rules.from_dict(raw)

        w = World(
            Grid.plain(24, 20),
            [Slot(1, stock=BUDGET, age=1, cap=50, civ="nomad_like")],
            rules=rules,
            hz=1,
        )
        w.spawn(1, "town_center", (6, 6))
        _spawn_workers(w, 1, 6, start_x=3.5, y=12.5)
        prepared = prepare(rules, self.book, "nomad_like")
        acts = next_actions(w.observe(1), rules, prepared, "balanced")
        self.assertNotIn("house", acts)
        self.assertNotIn("town_center", acts)

        # Cycle returns None cleanly without recursing infinitely.
        self.assertIsNone(plan_target("loop_a", rules, max_age=1))
        self.assertNotIn("loop_a", reachable_items(rules, max_age=4))

        # Determinism check across repeated calls and validation errors.
        self.assertEqual(acts, next_actions(w.observe(1), rules, prepared, "balanced"))
        self.assertEqual(age_techs(rules, 1)[0].name, "feudal")
        with self.assertRaises(ValueError):
            next_actions(w.observe(1), rules, prepared, "nonexistent_plan")

        # Unreachable age transition does NOT reserve resources or return an impossible age tech.
        raw_blocked = _standard_raw()
        raw_blocked["civilizations"]["no_castle"] = {
            "disabled": ["stable", "range", "market"],
        }
        rules_blocked = Rules.from_dict(raw_blocked)
        wb = World(
            Grid.plain(32, 24),
            [Slot(1, stock=(200, 300, 100, 0), age=2, cap=100, civ="no_castle")],
            rules=rules_blocked,
            hz=1,
        )
        wb.spawn(1, "town_center", (6, 6))
        wb.spawn(1, "smith", (12.5, 6.5))
        wb.spawn(1, "barracks", (16.5, 6.5))
        wb.spawn(1, "mill", (11, 11))
        wb.spawn(1, "lumber_camp", (14, 11))
        wb.spawn(1, "mining_camp", (17, 11))
        for i in range(5):
            wb.spawn(1, "house", (4 + i * 3, 18))
        _spawn_workers(wb, 1, 21, start_x=3.5, y=14.5)
        self.assertIsNone(next_age_plan(wb.observe(1), rules_blocked, self.book))
        acts_blocked = next_actions(wb.observe(1), rules_blocked, self.book, "balanced")
        self.assertNotIn("castle_age", acts_blocked)
        # Because castle_age is unreachable, forging (150F) is NOT withheld!
        self.assertIn("forging", acts_blocked)

    def test_island_crossing_carrier_adaptation_and_non_extended_requires_any(self):
        # Island crossing with disabled transport disables crossing cleanly.
        raw = _standard_raw()
        raw["civilizations"]["no_ferry"] = {"disabled": ["transport"]}
        rules = Rules.from_dict(raw)
        island_book = deepcopy(self.book)
        island_book["crossing"] = {"enabled": True, "carrier": "transport", "party": 3, "min_age": 2}
        adapted = prepare(rules, island_book, "no_ferry")
        self.assertFalse(adapted["crossing"]["enabled"])

        # Synthetic non-extended rule (no civilizations/effects, only requires_any) with civ="".
        ref_raw = Rules.load().export()
        ref_raw["techs"]["imperial"]["requires"] = []
        ref_raw["techs"]["imperial"]["requires_any"] = ["workshop", "market", "smith"]
        ref_raw["techs"]["imperial"]["min_required"] = 2
        syn_rules = Rules.from_dict(ref_raw)
        self.assertFalse(syn_rules.extended)
        book_no_smith = deepcopy(self.book)
        book_no_smith["develop"][1] = ["mining_camp", "barracks", "smith"]
        book_no_smith["develop"][2] = ["workshop"]
        # smith is already built in Age 2, workshop in Age 3 -> 2 distinct already satisfied!
        adapted_ok = prepare(syn_rules, book_no_smith, "")
        self.assertEqual(adapted_ok["develop"][2], ["workshop"])
        # Now require 3 distinct -> must append "market"!
        ref_raw["techs"]["imperial"]["min_required"] = 3
        syn_rules3 = Rules.from_dict(ref_raw)
        adapted_3 = prepare(syn_rules3, book_no_smith, "")
        self.assertIn("market", adapted_3["develop"][2])

    def test_end_to_end_multi_civ_match_with_prepared_books_and_progression_governor(self):
        """Verify setup + Decisions integration advances ages across custom asymmetric civs."""
        raw = _standard_raw()
        raw["types"]["granary"] = {
            "hp": 700,
            "footprint": 3,
            "accepts": ["food"],
            "housing": 5,
            "shield": 5,
            "age": 1,
            "cost": [0, 110, 0, 0],
            "seconds": 30,
        }
        raw["types"]["farm"]["requires"] = []
        raw["types"]["farm"]["requires_any"] = ["mill", "granary"]
        raw["techs"]["feudal"]["requires_any"] = [
            "mill",
            "granary",
            "lumber_camp",
            "mining_camp",
            "barracks",
            "dock",
        ]
        raw["civilizations"]["granary_nomad"] = {
            "free_housing": True,
            "disabled": ["house", "mill", "scout", "stable"],
        }
        rules = Rules.from_dict(raw)

        class ProgressionGovernor(Governor):
            """Minimal example showing how Governor uses next_actions() without changing settlement.py."""

            def __call__(self, view):
                suggestions = next_actions(
                    view,
                    self.rules,
                    self.book,
                    self.name,
                    naval=bool(self.shore),
                )
                assert isinstance(suggestions, tuple)
                assert all(s not in view.disabled for s in suggestions)
                return super().__call__(view)

        cfg = Match(
            teams=(1, 2),
            strategies=("boom", "balanced"),
            civs=("granary_nomad", "cavalry"),
            limit_s=1200,
            hz=2,
            interval=3,
        )
        grid = Grid.plain(68, 68)
        slots = [
            Slot(1, 1, stock=(600, 600, 300, 150), cap=60, facing=1, age=1, civ=cfg.civs[0]),
            Slot(2, 2, stock=(600, 600, 300, 150), cap=60, facing=-1, age=1, civ=cfg.civs[1]),
        ]
        w = World(grid, slots, seed=11, rules=rules, hz=cfg.hz, limit_s=cfg.limit_s, victory="conquest")
        homes = {1: (16, 34), 2: (52, 34)}
        bots = {}
        raw_book = openings()
        for slot, plan_name in zip(slots, cfg.strategies):
            seat_book = prepare(rules, raw_book, slot.civ)
            _validate(seat_book, rules, [plan_name])
            x, y = homes[slot.id]
            orient = slot.facing
            w.spawn(slot.id, seat_book["base"], (x, y))
            for name, dx, dy in seat_book["start"]:
                w.spawn(slot.id, name, (x + orient * dx, y + dy))
            for row in seat_book["sites"]:
                kind, dx, dy, amount, *media = row
                if media and media[0] == "water":
                    continue
                w.resource(kind, (x + orient * dx, y + dy), amount)
            rivals = [pos for i, pos in homes.items() if i != slot.id]
            bots[slot.id] = ProgressionGovernor(
                grid.rows, rules, seat_book, plan_name, homes[slot.id], rivals, slot.cap, orient
            )

        report = run(w, bots, interval=cfg.interval)
        audit(w)
        # Both civs (including granary_nomad on boom!) advance to Castle Age without stalling!
        self.assertGreaterEqual(w.players[1].age, 3)
        self.assertGreaterEqual(w.players[2].age, 3)
        self.assertGreater(w.constructed[1, "granary"], 0)
        self.assertEqual(w.constructed[1, "house"], 0)
        self.assertEqual(w.constructed[1, "mill"], 0)
        self.assertEqual(w.constructed[1, "stable"], 0)
        self.assertEqual(report["players"]["1"]["civ"], "granary_nomad")
        self.assertEqual(report["players"]["2"]["civ"], "cavalry")

    def test_decisions_consumer_executes_next_actions_for_buildings_and_techs(self):
        """Show Decisions consuming next_actions to build missing prereqs and queue techs."""
        from sim.settlement import Decisions

        class GuidedDecisions(Decisions):
            def __init__(self, gov, view):
                super().__init__(gov, view)
                self.suggestions = next_actions(
                    view, gov.rules, self.book, gov.name, naval=bool(gov.shore)
                )

            def produce(self):
                # Queue suggested research actions before generic upgrades.
                for name in self.suggestions:
                    if name in self.techs:
                        self.queue(name)
                super().produce()

        class GuidedGovernor(Governor):
            def __call__(self, view):
                return GuidedDecisions(self, view).orders()

        book = deepcopy(self.book)
        book["plans"]["balanced"]["fleet"][2] = ["war_galley"]
        grid = Grid.plain(32, 26, water_y=18)
        w = World(grid, [Slot(1, stock=BUDGET, age=3, cap=60)], rules=self.std, hz=1, limit_s=200)
        w.spawn(1, "town_center", (6, 12))
        w.spawn(1, "workshop", (12.5, 12.5))
        w.spawn(1, "monastery", (16.5, 12.5))
        w.spawn(1, "dock", (12.5, 19.5))
        w.resource("food", (6.5, 19.5), 1000, medium="water")
        _spawn_workers(w, 1, 6, start_x=3.5, y=8.5)

        gov = GuidedGovernor(grid.rows, self.std, book, "balanced", (6, 12), [(26, 12)], 60, 1)
        # Step 1: GuidedDecisions queues naval_drill via next_actions even though it's not in book["upgrades"].
        orders = gov(w.observe(1))
        self.assertTrue(any(o.verb == "research" and o.item == "naval_drill" for o in orders))
        receipts = w.issue({1: orders})
        self.assertTrue(all(reason == "" for _, _, reason in receipts))
        w.advance(until=60)
        self.assertIn("naval_drill", w.players[1].techs)
        audit(w)


if __name__ == "__main__":
    unittest.main()
