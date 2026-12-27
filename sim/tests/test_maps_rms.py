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
from sim.maps.projection import Issues, key
from sim.maps.rms import Builder, generate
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

    def test_unresolved_object_does_not_become_a_numeric_id(self):
        for header, obj in [(b"", b"UNKNOWN"), (b"#const BAD (1 / 0)", b"BAD"), (b"", b"(3 / 0)")]:
            with self.subTest(obj=obj):
                row = self.run_map(b"create_object "+obj+b" { }", middle=header+b"\n", ok=False)
                errors = {v["code"] for v in row["issues"] if v["level"] == "block"}
                self.assertIn("rms_value", errors)
                self.assertNotIn("object_0", errors)
        literal = self.run_map(b"create_object 0 {}", ok=False)
        self.assertIn("object_0", {i["code"] for i in literal["issues"]})

    def test_expression_map_matches_integer_layout_and_fails_closed(self):
        start = b"create_object VILLAGER { set_place_for_every_player number_of_objects "
        plain = self.run_map(start + b"3 }")
        calc = self.run_map(start + b"(1 + 2) }")
        self.assertEqual(calc["source"]["expressions"], 1)
        self.assertIn("rms_math", {i["code"] for i in calc["issues"] if i["level"] == "review"})
        self.assertNotIn("expressions", plain["source"])
        decimal = self.run_map(start + b"2.8 }")
        self.assertEqual(decimal["scenario"], plain["scenario"])
        self.assertIn("rms_math", {i["code"] for i in decimal["issues"]})
        self.assertEqual(plain["scenario"], calc["scenario"])
        self.assertNotEqual(key(plain), key(calc))
        self.assertEqual(key(calc), key(self.run_map(start + b"(1 + 2) }")))
        blocked = self.run_map(start + b"(1 / 0) }", ok=False)
        self.assertFalse(blocked["source"]["generated"])
        self.assertFalse(blocked["scenario"]["units"])
        self.assertFalse(blocked["source"]["parsed"])

    def grouped_builder(self, cells, home=(4, 4), trees=()):
        # Force a small set of possible member positions without choosing a random seed
        # that happens to put the first object next to a particular obstacle.
        builder = Builder(SimpleNamespace(base=0), 9, 2, 771, self.profile, Issues(), None)
        builder.homes = {1: home}
        builder.occupied = {(x, y) for y in range(9) for x in range(9)} - set(cells)
        builder.forest = set(trees)
        return builder

    @staticmethod
    def stone_group(**options):
        attrs = dict(set_place_for_every_player=True, number_of_objects=2,
                     group_placement_radius=2, find_closest=True)
        return SimpleNamespace(number=102, attributes={**attrs, **options})

    def test_failed_placement_distinguishes_geometry_from_greedy_failure(self):
        builder = self.grouped_builder([(1, 1), (1, 2), (2, 1), (2, 2)])
        with self.assertRaisesRegex(ValueError, "达不到组距"):
            builder.actors(self.stone_group(number_of_groups=2, temp_min_distance_group_placement=3))
        info = builder.failure
        self.assertEqual((info["scope"], info["seat"]), ("player", 1))
        self.assertEqual((info["initialCenters"], info["centerSpan"], info["minimumSpacing"]), (4, 1, 3))
        self.assertEqual(info["limit"], "spacing")
        # A group that cannot grow from any of its legal anchors does not
        # prove that its minimum separation is impossible.
        builder = self.grouped_builder([(2, 2), (7, 7)])
        with self.assertRaisesRegex(ValueError, "未证明无解"):
            builder.actors(self.stone_group(set_tight_grouping=True))
        self.assertEqual(builder.failure["limit"], "search")
        self.assertEqual(builder.failure["mostPlaced"], 1)
        self.assertFalse(builder.objects)
        script = b"create_object STONE { number_of_objects 1 min_distance_to_players 101 }"
        doc = self.run_map(script, ok=False)
        failed = doc["source"]["placementFailure"]
        self.assertEqual((failed["limit"], failed["scope"]), ("distance", "nearest"))
        self.assertLess(failed["mapDistanceUpper"], 101)
        self.assertEqual(doc["source"]["generated"], False)
        self.assertFalse(doc["scenario"]["nodes"])
        self.assertNotIn("placementFailure", self.run_map(b"create_object GOLD {}")["source"])

    def test_tight_group_forest_clearance_is_checked_at_the_anchor(self):
        cells = [(4, 4), (5, 4)]
        b = self.grouped_builder(cells, trees=[(6, 4)])
        b.actors(self.stone_group(set_tight_grouping=True, avoid_forest_zone=1))
        self.assertEqual([o["pos"] for o in b.objects], [[4.5, 4.5], [5.5, 4.5]])
        for flags in ({}, dict(set_loose_grouping=True)):
            other = self.grouped_builder(cells, trees=[(6, 4)])
            with self.assertRaisesRegex(ValueError, "102"):
                other.actors(self.stone_group(**flags, avoid_forest_zone=1))
            self.assertFalse(other.objects)

    def test_tight_edge_rule_does_not_waive_bounds_or_terrain(self):
        cells = [(1, 4), (0, 4)]
        group = self.stone_group(set_tight_grouping=True, min_distance_to_map_edge=1)
        b = self.grouped_builder(cells, home=(0, 4))
        b.actors(group)
        self.assertEqual([o["pos"] for o in b.objects], [[1.5, 4.5], [.5, 4.5]])
        for blocked in ("water", "occupied"):
            b = self.grouped_builder(cells, home=(0, 4))
            if blocked == "water":
                b.tiles[4][0] = 1
            else:
                b.occupied.add((0, 4))
            with self.assertRaisesRegex(ValueError, "102"):
                b.actors(group)
            self.assertFalse(b.objects)

    def test_tight_groups_cannot_jump_a_hole_and_loose_groups_can(self):
        cells = [(4, 4), (6, 4)]
        b = self.grouped_builder(cells)
        with self.assertRaisesRegex(ValueError, "102"):
            b.actors(self.stone_group(set_tight_grouping=True))
        self.assertFalse(b.objects)
        for flags in ({}, dict(set_loose_grouping=True)):
            other = self.grouped_builder(cells)
            other.actors(self.stone_group(**flags))
            self.assertEqual(len(other.objects), 2)

    def test_explicit_radius_supports_a_square_and_keeps_groups_atomic(self):
        for flags in ({}, dict(set_loose_grouping=True), dict(set_tight_grouping=True)):
            b = self.grouped_builder([(4, 4), (5, 5)])
            b.actors(self.stone_group(**flags, group_placement_radius=1))
            self.assertEqual(len(b.objects), 2)
            small = self.grouped_builder([(4, 4), (5, 5)])
            with self.assertRaisesRegex(ValueError, "102"):
                small.actors(self.stone_group(**flags, group_placement_radius=0))
            self.assertFalse(small.objects)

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

    def test_known_visual_directives_are_metadata_not_mods(self):
        for code in (b"CC_WINTER", b"CC_DESERT", b"CC_JUNGLE", b"CC_AUTUMN"):
            middle = b"enable_waves 0\n<TERRAIN_GENERATION> color_correction "+code
            doc = self.run_map(b"", middle)
            self.assertEqual(doc["source"]["colorCorrection"], code.decode())
            self.assertIs(doc["source"]["waves"], False)
            self.assertEqual(doc["scenario"], self.run_map(b"")["scenario"])
            self.assertTrue({"rms_color", "rms_waves"} <= {i["code"] for i in doc["issues"]})
        for code in (b"enable_waves 2", b"enable_waves 1 enable_waves 0", b"color_correction CC_DESERT",
                     b"<TERRAIN_GENERATION> color_correction UNKNOWN",
                     b"<TERRAIN_GENERATION> color_correction CC_AUTUMN color_correction CC_WINTER",
                     b"<TERRAIN_GENERATION> enable_waves 0"):
            self.assertFalse(self.run_map(b"", code, ok=False)["source"]["parsed"])
        for symbol, number in [(b"DIRT_SNOW", b"33"), (b"GRASS_SNOW", b"34")]:
            self.assertEqual(self.run_map(b"", b"base_terrain "+symbol)["scenario"],
                             self.run_map(b"", b"base_terrain "+number)["scenario"])
            self.assertIn(int(number), self.run_map(b"", b"base_terrain "+symbol)["terrainIds"][0])

    def test_de_terrain_clearance_consumes_one_optional_number(self):
        from sim.maps.rms_parser import Reader

        def terrain(suffix):
            data = (b"#const GAP 7\n<TERRAIN_GENERATION>\n"
                    b"create_terrain DIRT { number_of_tiles 4096 number_of_clumps 4096 "
                    b"set_avoid_player_start_areas "+suffix+b" clumping_factor 20 }")
            issues = Issues()
            program = Reader("clear.rms", data, {}, 771, 2, 64, issues).parse()
            self.assertFalse([i for i in issues.output() if i["level"] == "block"])
            builder = Builder(program, 64, 2, 771, self.profile, issues, [None, None])
            builder.homes = {1: (16, 16), 2: (47, 47)}
            block, = program.blocks
            self.assertEqual(block.attributes["clumping_factor"], 20)
            builder.patches(block)
            return {(x, y) for y, row in enumerate(builder.tiles) for x, t in enumerate(row) if t == 6}

        homes = [(16, 16), (47, 47)]
        for suffix, radius in [(b"", 12), (b"12", 12), (b"0", 0), (b"1", 1), (b"GAP", 7),
                               (b"(GAP + 2)", 9), (b"rnd(3,3)", 3)]:
            with self.subTest(distance=suffix):
                expected = {(x, y) for x in range(64) for y in range(64)
                            if min(dist((x, y), h) for h in homes) >= radius}
                self.assertEqual(terrain(suffix), expected)

    def test_terrain_clearance_rejects_bad_inputs_without_skipping_new_commands(self):
        for bad in (b"-1", b"481", b"1.5", b"new_opcode", b"1 2", b"3 set_avoid_player_start_areas"):
            with self.subTest(bad=bad):
                middle = b"<TERRAIN_GENERATION> create_terrain DIRT { set_avoid_player_start_areas "+bad+b" }"
                doc = self.run_map(b"", middle, ok=False)
                self.assertFalse(doc["source"]["parsed"] or doc["source"]["generated"])
                blocks = [i for i in doc["issues"] if i["level"] == "block"]
                self.assertTrue(blocks)
                if bad == b"new_opcode":
                    self.assertTrue(any("new_opcode" in row["message"] for row in blocks))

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


@unittest.skipUnless(os.getenv("AOE2_MAP_SAMPLES") and os.getenv("AOE2_TEST_PROFILES"),
                     "requires a public script and converted profile")
class ExplicitTerrainDistance(unittest.TestCase):
    def test_distance_in_real_block_and_unsupported_features_remain_separate(self):
        path = Path(os.environ["AOE2_MAP_SAMPLES"]) / "Charybdis.rms"
        if not path.is_file():
            self.skipTest("community distance sample not selected")
        raw = path.read_bytes()
        self.assertEqual(sha256(raw).hexdigest(),
                         "83b9fca8f309515cbaee64ec839509da5f8af36ac5addaaea4cca9efb1733870")
        profile = converted.load("match", Path(os.environ["AOE2_TEST_PROFILES"]))
        doc = generate(path.name, raw, profile, players=2, seed=771, size=120)
        self.assertFalse(doc["source"]["parsed"] or doc["source"]["generated"] or doc["trainingEligible"])
        self.assertFalse(doc["scenario"]["nodes"])
        radius = [r for r in doc["issues"] if r["code"] == "rms_terrain_avoidance"]
        self.assertEqual(len(radius), 1)
        self.assertEqual(radius[0]["count"], 2)
        self.assertEqual([s.split(" · ")[-1] for s in radius[0]["examples"]], ["L5297", "L5332"])
        problems = [i for i in doc["issues"] if i["level"] == "block"]
        self.assertFalse(any(i["message"].endswith(" 12") for i in problems))
        self.assertTrue(any("force_placement" in i["message"] for i in problems))
        self.assertIn("object_304", {i["code"] for i in problems})


@unittest.skipUnless(os.getenv("AOE2_MAP_TRIG") and os.getenv("AOE2_TEST_PROFILES"),
                     "needs the public T-West July 2026 sample and live-v1")
class CommunityMath(unittest.TestCase):
    def test_script_math_is_reproducible_but_missing_effects_still_block(self):
        from math import cos, radians, sin
        from sim.maps.rms_parser import Reader

        path = Path(os.environ["AOE2_MAP_TRIG"])
        data = path.read_bytes()
        self.assertEqual(sha256(data).hexdigest(),
                         "5fa0e7a9e0e8e1d5c63afbd71c56af7037ff94d6718bf1c6b17b8bf68bdce747")
        profile = converted.load("match", Path(os.environ["AOE2_TEST_PROFILES"]))
        for seed in (0, 1, 15, 771):
            with self.subTest(seed=seed):
                def read():
                    obj = Reader(path.name, data, {}, seed, 2, 120, Issues())
                    return obj.parse(), obj.constants

                program, numbers = read()
                self.assertEqual(read(), (program, numbers))
                self.assertEqual(program.expressions, 14)
                angle = radians(numbers["degrees"])
                for label, function in (("cos", cos), ("sin", sin)):
                    self.assertAlmostEqual(numbers[label], function(angle), delta=.0017)
                self.assertAlmostEqual(numbers["x"], 59 + 20*numbers["cos"])
                self.assertAlmostEqual(numbers["y"], 59 + 20*numbers["sin"])
        doc = generate(path.name, data, profile, seed=771, players=2, size=120)
        self.assertEqual(doc["source"]["expressions"], 14)
        self.assertFalse(doc["source"]["generated"])
        self.assertFalse(doc["trainingEligible"])
        self.assertEqual(doc["source"]["deSeedParity"], "not_verified")
        errors = [v for v in doc["issues"] if v["level"] == "block"]
        self.assertNotIn("object_0", {v["code"] for v in errors})
        for name in ("effect_amount", "create_actor_area", "actor_area_to_place_in", "flag_a"):
            self.assertTrue(any(name in v["message"] and v["examples"] for v in errors), name)


@unittest.skipUnless(os.getenv("AOE2_MAP_RMS_CASES") and os.getenv("AOE2_TEST_PROFILES"),
                     "needs a local public RMS sample and the live-v1 conversion")
class Community(unittest.TestCase):
    def test_community_stone_groups_on_crowded_maps(self):
        # These are complete externally authored input files, never embedded in tests.
        path = Path(os.environ["AOE2_MAP_RMS_CASES"]) / "arabia_extra_gold.rms"
        raw = path.read_bytes()
        self.assertEqual(sha256(raw).hexdigest(),
                         "5d95fae8f53ca8d0ccda5f1580f436b945581f98c96cb11a55b1acd718f100f9")
        profile = converted.load("match", Path(os.environ["AOE2_TEST_PROFILES"]))
        for players, size, total, extra in ((6, 120, 62, 8), (8, 144, 88, 16)):
            with self.subTest(players=players, size=size):
                doc = generate(path.name, raw, profile, players=players, size=size, seed=1)
                self.assertTrue(doc["source"]["generated"], doc["issues"][-1:])
                self.assertFalse(doc["trainingEligible"])
                self.assertEqual(doc["source"]["deSeedParity"], "not_verified")
                world = create(doc, profile, seed=771, duration=300,
                               civs=("celts", "ethiopians") * (players//2))
                audit(world)
                stone = [tuple(map(floor, n.pos)) for n in world.nodes.values() if n.kind == "stone"]
                self.assertEqual(len(stone), total)
                self.assertEqual(len(set(stone)), total)
                self.assertTrue(world.grid.forest.isdisjoint(stone))
                for start in range(total-extra, total, 4):
                    group = stone[start:start+4]
                    x, y = group[0]
                    self.assertTrue(all(max(abs(i-x), abs(j-y)) > 3 for i, j in world.grid.forest))
                    for idx, (x, y) in enumerate(group[1:], 1):
                        self.assertTrue(any(max(abs(x-i), abs(y-j)) == 1 for i, j in group[:idx]))
        for seed, players, number in ((1, 4, 126), (1, 8, 126), (771, 6, 102)):
            with self.subTest(seed=seed, players=players):
                doc = generate(path.name, raw, profile, players=players, size=120, seed=seed)
                self.assertTrue(doc["source"]["parsed"])
                self.assertFalse(doc["source"]["generated"])
                self.assertFalse(doc["scenario"]["nodes"])
                problem = next(i for i in doc["issues"] if i["code"] == "rms_generation")
                self.assertIn(str(number), problem["message"])
                self.assertIn("可试中心 0 个", problem["message"])
                self.assertTrue(problem["examples"])
                data = doc["source"]["placementFailure"]
                self.assertEqual(data["line"], problem["examples"][0])
                self.assertEqual(data["objectId"], number)
                self.assertEqual(data["minimumDistance"], 40)
                if number == 126:
                    self.assertEqual(data["limit"], "distance")
                    self.assertEqual((data["mapDistanceUpper"], data["initialCenters"]), (38, 0))
                else:
                    self.assertEqual(data["limit"], "spacing")
                    self.assertEqual(data["initialCenters"], 98)
                    self.assertEqual((data["centerSpan"], data["minimumSpacing"]), (13, 24))
                self.assertFalse(doc["trainingEligible"])

    def test_community_winter_aliases_do_not_change_object_ids(self):
        path = Path(os.environ["AOE2_MAP_RMS_CASES"]) / "wheel_of_fortune.rms"
        if not path.exists():
            self.skipTest("winter script not selected")
        raw = path.read_bytes()
        self.assertEqual(sha256(raw).hexdigest(),
                         "3d4674e5dd3a1c4d9c37aca717663b9e9d209284a9bb110973c5ab260342bec4")
        profile = converted.load("match", Path(os.environ["AOE2_TEST_PROFILES"]))
        doc = generate(path.name, raw, profile, players=2, size=120, seed=771)
        source = doc["source"]
        self.assertTrue(source["parsed"])
        self.assertEqual(source["colorCorrection"], "CC_WINTER")
        self.assertEqual(source["blocks"], 302)
        self.assertFalse(source["generated"] or doc["trainingEligible"] or doc["scenario"]["nodes"])
        errors = {r["code"]: r for r in doc["issues"] if r["level"] == "block"}
        self.assertEqual(set(errors), {"object_639", "object_1970", "object_1966", "object_1968"})
        for number, alias, name in ((1966, "ARCTIC_HARE", "刘备"), (1968, "ARCTIC_FOX", "火焰弓箭手"),
                                    (1970, "POLAR_BEAR", "精锐火焰弓箭手")):
            line = errors[f"object_{number}"]
            self.assertIn(alias, line["message"])
            self.assertIn(name, line["message"])
            self.assertTrue(line["examples"])
        self.assertIn("DLC_PENGUIN", errors["object_639"]["message"])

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
