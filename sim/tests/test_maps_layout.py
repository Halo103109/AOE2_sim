"""Layout research. Real editor exports are opt-in and stay outside the repo."""

from hashlib import sha256
from itertools import combinations
import os
from pathlib import Path
from types import SimpleNamespace
import random
import unittest
from unittest.mock import patch

from sim import converted
from sim.maps.binary import read_binary
from sim.maps.projection import Issues, key, project
from sim.maps.rms import _spacing_limit, generate
from sim.maps.rms_draws import MapRandom
from sim.maps.rms_parser import Reader
from sim.tests import studio_standin


class StreamTests(unittest.TestCase):
    def parse(self, seed, source):
        issues = Issues()
        result = Reader("layout.rms", source, {}, seed, 2, 120, issues).parse()
        self.assertFalse([i for i in issues.output() if i["level"] == "block"], issues.output())
        return result

    def test_seed_sign_stream_offset_and_isolation(self):
        initial = random.getstate()
        for seed, known in ((-1411066173, [10, 21, 16, 88, 72, 23]), (1000, [4, 23, 73, 66, 61, 76]),
                            (242424, [50, 31, 55, 68, 51, 64]), (123456789, [14, 36, 69, 50, 17, 53])):
            stream = MapRandom(seed)
            self.assertEqual([stream.bounded(100) for _ in known], known)
            another = MapRandom(seed & 0xFFFFFFFF, skip=4)
            self.assertEqual(another.bounded(0), 0)
            self.assertEqual(another.bounded(100), known[-1])
            self.assertEqual(stream.draws, another.draws)
            self.assertEqual(stream.raw(), another.raw())
            self.assertCountEqual(stream.shuffle_slots(), range(1, 9))
        with self.assertRaises(ValueError):
            MapRandom(1).bounded(-1)
        self.assertEqual(random.getstate(), initial)

    def test_cumulative_roll_and_untaken_random_operands(self):
        script = b"""<LAND_GENERATION> start_random
            percent_chance 0 base_terrain 4
            percent_chance 50 base_terrain 6
            percent_chance 50 base_terrain 10
            end_random
            create_player_lands { base_size 3 }"""
        for seed, roll, terrain in ((180, 0, 4), (242424, 50, 6), (1001, 75, 10)):
            parsed = self.parse(seed, script)
            self.assertEqual(parsed.base, terrain)
            self.assertEqual(parsed.parse_draws, 1)
            self.assertEqual(parsed.branches[0]["roll"], roll)
        parsed = self.parse(1000, b"""start_random
            percent_chance 50 #const count rnd(0,99)
            percent_chance 50 #const count rnd(0,99)
            end_random
            <LAND_GENERATION>
            create_player_lands { number_of_tiles count base_size count }
        """)
        self.assertEqual(parsed.parse_draws, 3)
        self.assertEqual(parsed.branches[0]["roll"], 73)
        self.assertEqual(parsed.blocks[0].attributes["number_of_tiles"], 23)
        self.assertEqual(parsed.blocks[0].attributes["base_size"], 23)

    def test_small_group_bounds_against_exhaustive_subsets(self):
        rng = random.Random(300)
        pool = [(x, y) for y in range(7) for x in range(7)]
        for size in range(1, 13):
            points = rng.sample(pool, size)
            for spacing in (1, 3, 5, 7):
                opt = max(length for length in range(1, size+1)
                          if any(all(max(abs(x-a), abs(y-b)) >= spacing
                                     for (x, y), (a, b) in combinations(group, 2))
                                 for group in combinations(points, length)))
                for need in range(2, 9):
                    self.assertEqual(_spacing_limit(points, spacing, need), opt if opt < need else None)
        self.assertIsNone(_spacing_limit([(i, 0) for i in range(513)], 600, 2))
        self.assertIsNone(_spacing_limit(pool, 1, 9))
        # Six available columns for seven groups, with many interchangeable
        # coordinates per column. A budget cutoff must not assert a proof.
        crowded = [(100*x, y) for x in range(6) for y in range(20)]
        self.assertIsNone(_spacing_limit(crowded, 100, 7))

    def test_layout_validation_and_explicit_approximations(self):
        with studio_standin.pinned():
            profile = studio_standin.profiles()["match"]
            cat = SimpleNamespace(objects={}, rules=profile.rules, civilizations={})
            with patch.object(converted, "script_catalog", return_value=(cat, ())):
                def run(player=b"", attrs=b"", **kwargs):
                    code = (b"<PLAYER_SETUP> " + player + b"\n<LAND_GENERATION> create_land { "
                            b"terrain_type 6 number_of_tiles 12 " + attrs + b" }")
                    return generate("shape.rms", code, profile, **kwargs)
                for player, attrs in ((b"circle_radius 0 2", b""), (b"circle_radius 5 -1", b""),
                                      (b"circle_radius 5 1 circle_radius 5 1", b""),
                                      (b"behavior_version 3", b""), (b"", b"generate_mode 2"),
                                      (b"", b"min_placement_distance -1"), (b"", b"assign_to_player 3"),
                                      (b"direct_placement", b"assign_to_player 3 land_id 6")):
                    doc = run(player, attrs)
                    self.assertFalse(doc["source"]["generated"], (player, attrs))
                    self.assertTrue(any(i["level"] == "block" for i in doc["issues"]))
                with self.assertRaises(ValueError):
                    run(team_positions=1)
                doc = run(b"behavior_version 2 circle_radius 36 3",
                          b"generate_mode 1 min_placement_distance 20")
                self.assertTrue(doc["source"]["generated"], doc["issues"])
                self.assertEqual(doc["source"]["behaviorVersion"], 2)
                self.assertEqual(doc["source"]["circleRadius"], [36, 3])
                self.assertIn("rms_ring", {i["code"] for i in doc["issues"]})
                self.assertFalse(doc["trainingEligible"])


# Public experiments at 4480c96fd1fde0df1087d26c8adee0ce80c2d419.
# These identities are test inputs only. The generator receives RMS bytes
# and the explicit lobby settings, never expected terrain or scenario bytes.
FILES = {
    "probes/a4-direct.rms":
        "a3197cc9afec890f0830a74fa6c5b1a19da4f43ff7147526c6fafac4ea96e1fc",
    "probes/b1-circular.rms":
        "3868f020d6853c13a67ce13c0f9f1dcd2338226798d24a4505bcd34c745172b5",
    "probes/d1-neutral.rms":
        "019b92daf8bad5435e00df8fa9302ea5da224918d668db1d55f79c94c1978d1c",
    "probes/gl2-avoid.rms":
        "3da1afae8847075478739e396b9b97c6f4251e6ffec378d44e4c758fb70726f3",
    "probes/gl3-default.rms":
        "10a2eb782bd145f2e5e9a899824538604e084019033331fcc56e5283755033ec",
    "probes/gl4-random.rms":
        "ec14f1249b45ddfade900ad98ca720687ac1edabb7b79d433a293fff668cb962",
    "probes/gl5-behavior2.rms":
        "95100ee883ba02951384a93d7877a5d7c7c108fd150b19898d356e3b81190c07",
    "probes/p1-multi.rms":
        "48e5a8e31c9d0155899cf59f3ee0222a93e58ff83bdb17c4a9731b5dac210e8b",
    "probes/p3a-clump.rms":
        "2cda8e4c2b6df9029530b9965f873b73bf4d21b0cb9531782e5d547a4eee3634",
    "probes/p3b-avoid.rms":
        "0f4785cffea2a58b2c05ff6b5d5cadd0e4e259bb0858583a0d519659fd4c0810",
    "probes/p5a-rnd.rms":
        "c2c351468a93b9a0c6e258c0c338e373ffbce265875481f610fb0bfaf2499580",
    "probes/p6-range-s1000.rms":
        "fea38c9854111125f083ec01c04a69ca222c1b420f876afb70c6c2184cc23d57",
    "probes/p6-range-s1001.rms":
        "d5f45e5d46ea44b6456d55ed2dd2941ce63fab26d3ad3972f5cbe29f5f583226",
    "probes/seed-probe.rms":
        "8f3c935a983d7d86565c9abdaa844f45562bce50679c1d7fd5f7e9cf380deba0",
    "scenarios/RMSTEST_a4-direct_1000_n2.aoe2scenario":
        "27c8a44fed8c21aa57f6d69de73e9236eb9b0610e624fa0c2bb1736bb30410ab",
    "scenarios/RMSTEST_a4-direct_1000_n3.aoe2scenario":
        "56b948c9adb41e19bec8c910d3ebf8add55b622fd01c1676ea45231146b15bf2",
    "scenarios/RMSTEST_a4-direct_1001_n3.aoe2scenario":
        "af26d17a7d84dc543f225567fa70e016733a9bcbf34c2b11188fb38c9c3c9199",
    "scenarios/RMSTEST_b1-circular_1000_n2.aoe2scenario":
        "88415099ebddd06841d78a88d3356bc9ef33a28e5bc7fe3d097b20ca3ceb7380",
    "scenarios/RMSTEST_b1-circular_1001_n2.aoe2scenario":
        "e58c5422affea745dfbd9f819c78bb9fedbbb4f70583aa9a882343d9c9415626",
    "scenarios/RMSTEST_d1-neutral_1000_n2.aoe2scenario":
        "69144e0156e43fe8cc0da4906fdfa3d52a840ff30f85b20ec74d2a87ab8645c4",
    "scenarios/RMSTEST_d1-neutral_1001_n2.aoe2scenario":
        "83c6eed4da62543e19550e1262d1f1ec90bd808e8061411b0453839a544bf53e",
    "scenarios/RMSTEST_gl2-avoid_1000_n2.aoe2scenario":
        "2c8c3345e3e1cf553fc35635e41e567df52fba354891f75c178e0fa5cb9bb9b8",
    "scenarios/RMSTEST_gl2-avoid_1001_n2.aoe2scenario":
        "9360a10cf735e3d6b704447aca7f5a994821b9ecfe9cd1f42e251963a615ad44",
    "scenarios/RMSTEST_gl3-default_1000_n2.aoe2scenario":
        "8471e72bee469a58cdb5336b16ad2e6f5f15d865694c7b2b4acc53405185ec3f",
    "scenarios/RMSTEST_gl3-default_1001_n2.aoe2scenario":
        "cea12a3678940defa18f097dc243adb7b0b07068a6f2149028fedaad0ef1cc20",
    "scenarios/RMSTEST_gl4-random_1000_n2.aoe2scenario":
        "53b962e988532c78831f54a39a917f00b992b2094060a12c512d65363782fdec",
    "scenarios/RMSTEST_gl4-random_1001_n2.aoe2scenario":
        "68365d99a9e5b0e02560ef4576401c957d22f6927fdc36994de422df6588a663",
    "scenarios/RMSTEST_gl5-behavior2_1000_n2.aoe2scenario":
        "c571cf4e554f4b51d8a79896ff4c3e557a61d380942b3a79683478ff4d28cccd",
    "scenarios/RMSTEST_gl5-behavior2_1001_n2.aoe2scenario":
        "33424a25589a001d15a9be42569d7aec11ee854d984dd1af4439c89239c0ba12",
    "scenarios/RMSTEST_p1-multi_1000.aoe2scenario":
        "36329bbf1bdf955c211c18d8682915fb577c28787bc85561cb42f89d60f6f0a2",
    "scenarios/RMSTEST_p1-multi_1001.aoe2scenario":
        "c82aa7dcc276adcebf4e281e152e4a93bd54ea7eb15aa89fa5057348840e1631",
    "scenarios/RMSTEST_p3a-clump_1000.aoe2scenario":
        "f8ee7b990b0ecee3157dfdaa2174198d8fa4baec0def5cb9b5701dda031847ef",
    "scenarios/RMSTEST_p3a-clump_1001.aoe2scenario":
        "d878a4c165f91d3edce98c354e06c8261a592520bc5f4957e56a9aac3f565d7c",
    "scenarios/RMSTEST_p3b-avoid_1000.aoe2scenario":
        "ccc47ea9e87b4e8c6c9e677e9615f7747d120788ae7ccafdecbfb092a27fd574",
    "scenarios/RMSTEST_p3b-avoid_1001.aoe2scenario":
        "038b54a4ffa628d12af7e7b577537a5ad9a3f0ef33a8426de6f35987c7763a9f",
    "scenarios/RMSTEST_p5a-rnd_1000.aoe2scenario":
        "20f9c57724bc5e4b3ee1aae52c3b0528a850a854b2930d1e357eba09f712920d",
    "scenarios/RMSTEST_p5a-rnd_1001.aoe2scenario":
        "feb3e48a0d1acd2737d9cf02432caf45e3e8048f4703bbc953d0738d2d567c8e",
    "scenarios/RMSTEST_p6-range-s1000_1000.aoe2scenario":
        "3b735ec4e226d229568dddfdd81038b39a6137a370e6c4c91df99422da688c40",
    "scenarios/RMSTEST_p6-range-s1000_1001.aoe2scenario":
        "0c8702454589a97e3b3fe323df9de53b4c80b5eebc29c6dd0b272806766c8174",
    "scenarios/RMSTEST_p6-range-s1001_1001.aoe2scenario":
        "f7fdcc371329fe6c5b1cf048909f7801196b9cf73fd78f71d8dcc125afab043f",
    "scenarios/RMSTEST_seed-probe_-1411066173.aoe2scenario":
        "b5639068a6dadc2a19f9b3d2a5e2b53d46ad97c382ce46385f07b14ff3e8ed90",
    "scenarios/RMSTEST_seed-probe_1000.aoe2scenario":
        "ee266dbb26f4b2624cdb7544a7c834a554fcf01cf0d330be3341f555ddfb001f",
    "scenarios/RMSTEST_seed-probe_123456789.aoe2scenario":
        "d4e02e59745d5afc710d83639fc8b943040647341ba6b9beaa8a8793405e39d4",
    "scenarios/RMSTEST_seed-probe_242424.aoe2scenario":
        "3450661e08ba43ca6fc6938bf8c79091428522ce99de62133723747ee8fcbd45",
}


@unittest.skipUnless(os.environ.get("AOE2_MAP_LAYOUT_CASES") and os.environ.get("AOE2_TEST_PROFILES"),
                     "needs local editor layout probes and a live-v1 conversion")
class LayoutExports(unittest.TestCase):
    def test_thirty_editor_exports(self):
        root = Path(os.environ["AOE2_MAP_LAYOUT_CASES"])
        profile = converted.load("match", Path(os.environ["AOE2_TEST_PROFILES"]))

        def checked(path):
            content = (root / path).read_bytes()
            self.assertEqual(sha256(content).hexdigest(), FILES[path], path)
            return content

        scenes = [k for k in FILES if k.startswith("scenarios/")]
        self.assertEqual(len(scenes), 30)
        for scene in scenes:
            with self.subTest(scene=scene):
                _, name, seed, *_ = Path(scene).stem.split("_")
                code = checked(f"probes/{name}.rms")
                raw = read_binary(checked(scene), ".aoe2scenario")
                self.assertEqual(raw["source"]["version"], "1.59")
                reference = project(raw, profile)
                teams = [s["team"] for s in reference["scenario"]["slots"]]
                self.assertEqual(len(teams), len(raw["players"]))

                def run():
                    return generate(name+".rms", code, profile, seed=int(seed), size=raw["width"],
                                    players=len(teams), teams=teams)

                sample = run()
                self.assertTrue(sample["source"]["generated"], sample["issues"])
                self.assertEqual(key(sample), key(run()))
                self.assertEqual(sample["terrainIds"], reference["terrainIds"])
                self.assertEqual(sample["scenario"]["map"]["heights"], reference["scenario"]["map"]["heights"])
                self.assertFalse(sample["trainingEligible"])
                self.assertEqual(sample["source"]["deSeedParity"], "not_verified")
                if name in ("seed-probe", "p6-range-s1000", "p6-range-s1001", "p5a-rnd", "gl4-random"):
                    draws = {"seed-probe": 25, "p5a-rnd": 10, "gl4-random": 3}.get(name, 40)
                    self.assertEqual(sample["source"]["parseDraws"], draws)
                    self.assertEqual(len(sample["source"]["branches"]), 1 if draws < 25 else draws)
                if name == "a4-direct":
                    skipped = [i for i in sample["issues"] if i["code"] == "rms_inactive_land"]
                    self.assertEqual(len(skipped), int(len(teams) == 2))
                if name == "gl5-behavior2":
                    self.assertEqual(sample["source"]["behaviorVersion"], 2)
