"""RMS placement contract plus an opt-in public community script."""
from __future__ import annotations

from collections import Counter
from hashlib import sha256
from itertools import combinations
from math import dist, floor
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from sim import converted
from sim.economy import audit
from sim.maps.library import Library
from sim.maps.projection import key
from sim.maps.rms import generate
from sim.maps.setup import create, tag_map
from sim.tests import studio_standin

LAND = b"""
<PLAYER_SETUP> ai_info_map_type ARABIA 0 0 0
<LAND_GENERATION> create_player_lands { base_size 6 }
"""
OBJECTS = b"""
<OBJECTS_GENERATION>
create_object TOWN_CENTER { set_place_for_every_player }
"""


class Scatter(unittest.TestCase):
    def setUp(self):
        self.enterContext(studio_standin.pinned())
        self.profile = studio_standin.profiles()["match"]
        self.worker = self.profile.options["worker"]
        cat = SimpleNamespace(objects={109: self.profile.options["base"], 83: self.worker},
                              rules=self.profile.rules, civilizations={})
        self.enterContext(patch.object(converted, "script_catalog", return_value=(cat, ())))

    def run_map(self, body, middle=b"", ok=True):
        doc = generate("groups.rms", LAND+middle+OBJECTS+body, self.profile, size=100)
        problems = [i for i in doc["issues"] if i["level"] == "block"]
        self.assertEqual(not problems, ok, problems)
        self.assertFalse(doc["trainingEligible"])
        self.assertEqual(doc["source"]["deSeedParity"], "not_verified")
        return doc

    def test_implicit_villagers_require_an_explicit_request(self):
        for request, count in ((None, 0), (b"", 3), (b"number_of_objects 1", 1)):
            body = b"" if request is None else (
                b"create_object VILLAGER { set_place_for_every_player find_closest "
                b"min_distance_to_players 4 max_distance_to_players 5 "+request+b" }")
            doc = self.run_map(body)
            self.assertEqual(tag_map(doc)[0], "arabia-map")
            for seat in ("1", "2"):
                positions = [u["pos"] for u in doc["scenario"]["units"]
                             if str(u["owner"]) == seat and u["kind"] == self.worker]
                self.assertEqual(len(positions), count)
                for x, y in positions:
                    self.assertEqual(dist((floor(x), floor(y)), doc["starts"][seat]), 4)
            self.assertEqual(any(i["code"] == "villager_default" for i in doc["issues"]), count == 3)

    def test_individuals_vs_groups_and_temporary_vs_persistent_distance(self):
        doc = self.run_map(b"""
          create_object RELIC { number_of_objects 5 temp_min_distance_group_placement 15 }
          create_object GOLD { number_of_objects 3 number_of_groups 2 set_tight_grouping
                               min_distance_group_placement 9 }
          create_object STONE { number_of_objects 7 }
        """)
        relics = doc["markers"]["relics"]
        self.assertEqual(len(relics), 5)
        self.assertTrue(all(dist(a, b) >= 15 for a, b in combinations(relics, 2)))
        gold = [n["pos"] for n in doc["scenario"]["nodes"] if n["kind"] == "gold"]
        stone = [n["pos"] for n in doc["scenario"]["nodes"] if n["kind"] == "stone"]
        self.assertEqual((len(gold), len(stone)), (6, 7))
        self.assertGreaterEqual(dist(gold[0], gold[3]), 9)
        for anchor in gold[::3]:
            self.assertTrue(all(dist(anchor, p) >= 9 for p in stone))
        tile = b" { set_place_for_every_player min_distance_to_players 5 max_distance_to_players 5 "
        self.run_map(b"create_object GOLD"+tile+b"temp_min_distance_group_placement 20 } "
                     b"create_object STONE"+tile+b"}")
        self.run_map(b"create_object GOLD"+tile+b"min_distance_group_placement 20 } "
                     b"create_object STONE"+tile+b"}", ok=False)

    def test_cliffs_hills_and_forests(self):
        middle = b"""
          <ELEVATION_GENERATION> enable_balanced_elevation
          create_elevation 2 { number_of_tiles 500 number_of_clumps 10 }
          <CLIFF_GENERATION> min_number_of_cliffs 3 max_number_of_cliffs 3
          min_length_of_cliff 4 max_length_of_cliff 4 min_distance_cliffs 1 cliff_curliness 35
          <TERRAIN_GENERATION>
          create_terrain FOREST { land_percent 4 number_of_clumps 7 set_avoid_player_start_areas }
        """
        objects = b"create_object GOLD { number_of_objects 15 avoid_forest_zone 3 }"
        doc = self.run_map(objects, middle)
        self.assertEqual(key(doc), key(self.run_map(objects, middle)))
        self.assertEqual(len(doc["cliffPaths"]), 3)
        world = create(doc, self.profile, seed=1, duration=90)
        for path in doc["cliffPaths"]:
            self.assertEqual(len(path), 15)
            self.assertTrue(all(dist(p, q) == 1 for p, q in zip(path, path[1:])))
            self.assertTrue(all(not world.grid.open(x, y, "land") for x, y in path))
        self.assertTrue(world.grid.forest)
        for n in doc["scenario"]["nodes"]:
            if n["kind"] == "gold":
                x, y = map(floor, n["pos"])
                self.assertTrue(all(max(abs(i-x), abs(j-y)) > 3 for i, j in world.grid.forest))

    def test_clump_scaling_does_not_scale_elevation_area(self):
        for op, expected in ((b"set_scale_by_groups", 400), (b"set_scale_by_size", 576)):
            script = LAND+b"""
            <ELEVATION_GENERATION> create_elevation 2 { number_of_clumps 4 number_of_tiles 400
            """+op+b" }"+OBJECTS
            doc = generate("hills.rms", script, self.profile, size=120)
            self.assertTrue(doc["source"]["generated"])
            heights = doc["scenario"]["map"]["heights"]
            self.assertEqual(sum(z > 0 for row in heights for z in row), expected)

    def test_no_partial_or_ambiguous_results(self):
        for op in (b"find_closest", b"set_scaling_to_map_size set_scaling_to_player_number",
                   b"avoid_forest_zone -1", b"min_distance_group_placement 5 number_of_objects 9999",
                   b"number_of_groups 1 number_of_objects 3 group_placement_radius 0"):
            doc = self.run_map(b"create_object GOLD { "+op+b" }", ok=False)
            self.assertFalse(doc["source"]["generated"])
        self.run_map(b"", b"<CLIFF_GENERATION> min_number_of_cliffs 10 max_number_of_cliffs 1", ok=False)
        self.run_map(b"", b"<PLAYER_SETUP> ai_info_map_type COASTAL 1 0 0", ok=False)


@unittest.skipUnless(os.getenv("AOE2_MAP_RMS_CASES") and os.getenv("AOE2_TEST_PROFILES"),
                     "needs a local public RMS sample and the live-v1 conversion")
class Community(unittest.TestCase):
    def test_visible_teammates_are_not_enemies(self):
        from sim.maps.__main__ import parser
        from sim.maps.diagnostics import run
        path = Path(os.environ["AOE2_MAP_RMS_CASES"]) / "arabia_extra_gold.rms"
        root = Path(self.enterContext(TemporaryDirectory()))
        profile = converted.load("match", Path(os.environ["AOE2_TEST_PROFILES"]))
        maps = Library(profile, root)
        card = maps.add(path.name, path.read_bytes(), seed=771, players=4, size=168, teams="1,1,2,2")
        self.assertFalse(card["blocked"], card["issues"])
        args = parser().parse_args(["--data-dir", str(root), "--builtin-only", "play", card["id"],
                                    "--civs", "britons,vikings,byzantines,celts", "--ticks", "1",
                                    "--ack-diagnostic"])
        result = run(maps, {}, args)
        self.assertEqual(len(result["players"]), 4)
        for row in result["players"].values():
            self.assertEqual(row["initialView"]["enemies"], 0)
            self.assertEqual(row["initialView"]["allied"], 5)

    def test_community_script_with_hills_cliffs_villagers(self):
        path = Path(os.environ["AOE2_MAP_RMS_CASES"]) / "arabia_extra_gold.rms"
        raw = path.read_bytes()
        self.assertEqual(sha256(raw).hexdigest(),
                         "5d95fae8f53ca8d0ccda5f1580f436b945581f98c96cb11a55b1acd718f100f9")
        profile = converted.load("match", Path(os.environ["AOE2_TEST_PROFILES"]))
        maps = Library(profile, self.enterContext(TemporaryDirectory()))
        card = maps.add(path.name, raw, seed=771, players=2, size=120)
        self.assertFalse(card["blocked"], card["issues"])
        self.assertTrue(card["source"]["generated"])
        self.assertTrue(card["source"]["parsed"])
        self.assertFalse(card["trainingEligible"])
        self.assertEqual(card["source"]["deSeedParity"], "not_verified")
        self.assertEqual(card["id"], maps.add(path.name, raw, seed=771, players=2, size=120)["id"])
        doc = maps.get(card["id"])
        self.assertEqual(tag_map(doc), ("arabia-map", "tiny-map"))
        self.assertGreaterEqual(len(doc["cliffPaths"]), 3)
        world = create(doc, profile, seed=771, duration=300, civs=("celts", "ethiopians"))
        audit(world)
        self.assertEqual(Counter(u.kind for u in world.units.values()), dict(town_center=2, villager=6, scout=2))
        self.assertGreater(len(world.grid.forest), 1000)
        self.assertEqual(len(doc["markers"]["relics"]), 5)
        self.assertEqual(len(world.nodes), card["counts"]["nodes"])
