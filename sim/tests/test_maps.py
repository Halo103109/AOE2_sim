"""Public contract tests. Real recording and AI checks live in test_maps_local.py."""
from __future__ import annotations

from copy import deepcopy
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from sim import converted
from sim.maps import fog
from sim.maps.binary import _local_only, dimensions, read_binary
from sim.maps.library import Library, filename, preview, scan
from sim.maps.metrics import _difference, _slot_delta, compare_recordings, measure
from sim.maps.projection import Issues, _diplomacy, terrain_symbol
from sim.maps.rms import generate
from sim.maps.rms_parser import Reader
from sim.maps.setup import create, lobby, policies, resource_tag, settings
from sim.studio.scenes import build
from sim.tests import studio_standin


ROOT = Path(__file__).resolve().parents[2] / "examples" / "maps"
SAMPLE = (ROOT / "groves.rms").read_bytes()
DEPENDENCY = {"grove.inc": (ROOT / "grove.inc").read_bytes()}


def parse(data, deps=None, seed=1):
    issues = Issues()
    result = Reader("test.rms", data, deps or {}, seed, 2, 120, issues).parse()
    return result, issues.output()


class ReaderTest(unittest.TestCase):
    def test_home_receipt_omits_inactive_wood_and_separates_whales(self):
        from tools.check_aoe_maps import amounts, differences
        old = dict(id=1054, ref=140, pos=[5.5, 4.5], owner=0, classId=10, resource=1, amount=100,
                   status=7, hp=0, group=0, garrison=-1)
        live = dict(old, id=1250, ref=141, status=2, hp=20, group=1)
        whale = dict(old, id=2625, ref=142, resource=3, amount=0, classId=30, status=2)
        unknown = dict(whale, ref=143, resource=0, amount=1000)
        raw = dict(source=dict(format="aoe2record"), width=12, height=12, tiles=[[1, 0]]*144,
                   objects=[old, live, whale, unknown])
        self.assertEqual(amounts(raw), dict(measuredOnly=dict(wood=100), objectsWithoutQuantity={},
                                            excludedInactiveTrees={1054: 1}, offshoreGold=dict(
                                                whales=2, unknown=1, knownGold=0, includedInSupply=False)))
        scene = dict(raw, source=dict(format="aoe2scenario"), objects=[
            {k: v for k, v in o.items() if k not in ("amount", "resource", "status")} for o in raw["objects"]])
        self.assertEqual(amounts(scene)["objectsWithoutQuantity"], {1054: 1, 1250: 1})
        self.assertEqual(amounts(scene)["offshoreGold"]["knownGold"], None)
        for a, b in ((raw, scene), (scene, raw)):
            diff = differences(a, b)
            self.assertEqual(diff["sharedExactPlacements"], 4)
            self.assertEqual(diff["editorQuantityCheck"]["compared"], 1)

    def test_explicit_custom_type(self):
        program, rows = parse(b"<PLAYER_SETUP> ai_info_map_type CUSTOM_MAP 0 0 0 "
                              b"<LAND_GENERATION> create_player_lands { base_size 6 }")
        self.assertEqual(program.map_id, 59)
        self.assertFalse(rows)

    def test_definitions_includes_and_nested_selection(self):
        program, issues = parse(b"""
          /* hidden #include "missing" */ #include "shared/size.inc"
          <LAND_GENERATION>
          if NEVER #include "../absent"
          elseif ENABLED
              start_random
                percent_chance 0 create_land { number_of_tiles 19 }
                percent_chance 100 create_player_lands { base_size N land_percent rnd(20, 20) }
              end_random
          else create_land { base_size 7 } endif
        """, {"shared/size.inc": b'#include "names.inc" #define ENABLED',
              "shared/names.inc": b"#const N 6"})
        self.assertEqual(len(program.dependencies), 2)
        self.assertEqual(len(program.blocks), 1)
        self.assertEqual(program.blocks[0].attributes, dict(base_size=6, land_percent=20))
        self.assertEqual(program.branches[0]["chance"], 100)
        self.assertFalse(any(i["level"] == "block" for i in issues))

    def test_nested_unquoted_drs_paths_are_single_logical_names(self):
        main = (b"#include_drs includes/scaling.inc/*edge*/\n"
                b"<LAND_GENERATION> create_player_lands { base_size WIDTH }")
        _, bad = parse(main)
        self.assertEqual([i["message"] for i in bad if i["code"] == "missing_include"],
                         ["未提供依赖 includes/scaling.inc"])
        self.assertFalse(any(i["code"] == "unsupported" for i in bad))
        files = {"includes/scaling.inc": b"#include mix/Values.inc// not an instruction\n",
                 "Includes/mix/values.inc": b"/*comment*/#const WIDTH 6"}
        program, rows = parse(main, files)
        self.assertFalse(rows)
        self.assertEqual(set(program.dependencies), {"includes/scaling.inc", "includes/mix/values.inc"})
        self.assertEqual(program.blocks[0].attributes["base_size"], 6)
        for name in ("../unsafe.inc", "folder/../wrong.inc", "/absolute.inc", "C:/unrelated.inc"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                parse(("#include "+name).encode("ascii"))

    def test_random_arms_and_untaken_tail(self):
        script = (b"<LAND_GENERATION> start_random percent_chance 40 create_land { base_size 4 } "
                  b"percent_chance 30 create_land { base_size 5 } end_random create_player_lands {}")
        self.assertEqual({tuple(x.attributes.get("base_size") for x in parse(script, seed=i)[0].blocks)
                          for i in range(32)}, {(4, None), (5, None), (None,)})
        _, issues = parse(b"start_random percent_chance 80 #define X percent_chance 30 #define Y end_random")
        self.assertTrue(any(i["code"] == "rms_percent_chance" for i in issues))

    def test_missing_dependency_and_input_never_becomes_code(self):
        program, rows = parse(b"#include_drs random_map.def 54000\n<PLAYER_SETUP>\nrun_xs 4\nrun_xs 5")
        self.assertFalse(program.dependencies)
        self.assertEqual(next(i["count"] for i in rows if i["code"] == "unsupported"), 2)
        self.assertIn("54000", rows[0]["message"])
        self.assertIn("L1", rows[0]["examples"][0])
        with patch("builtins.eval", side_effect=AssertionError("must never evaluate text")):
            program, rows = parse(b"#const N (1 + 2) <OBJECTS_GENERATION> create_object N {}")
            self.assertFalse(rows)
            self.assertEqual(program.blocks[0].number, 3)
            for value in ("(a.__class__ + 1)", "(1 + value())", "(__import__ + 3)", "(22 ** 3)"):
                with self.subTest(value=value):
                    _, rows = parse(f"#const BAD {value} <OBJECTS_GENERATION> create_object BAD {{}}".encode())
                    self.assertIn("rms_value", {r["code"] for r in rows})

    def test_arithmetic_binds_across_files_before_rounding(self):
        # Equal precedence. A #const is defined even when its value is zero.
        program, rows = parse(b"""
          #const COUNT 0
          #include tune.inc
          <LAND_GENERATION>
          if COUNT
            create_player_lands { base_size (COUNT + 2 * 3) land_position X (30.25 - 4) }
          endif
          #const COUNT 9
          create_land { base_size COUNT number_of_tiles (SCALE * 21) }
        """, {"tune.inc": b"#const SCALE (1 / 3) #const X (SCALE * 7 + 2)"})
        self.assertFalse(rows)
        self.assertEqual(program.expressions, 5)
        self.assertEqual([b.attributes for b in program.blocks],
                         [dict(base_size=6, land_position=(4, 26)), dict(base_size=9, number_of_tiles=7)])

    def test_integer_remainders_and_skipped_expressions(self):
        program, rows = parse(b"""
          if ABSENT #const UNKNOWN (THING / 0) endif
          #const CHANCE (25 * 4)
          <LAND_GENERATION> start_random percent_chance CHANCE
          create_land { base_size (-8.7 % -3.1 + 4) land_position (12.1 % .9) (4 % 0) }
          end_random
        """)
        self.assertFalse([r for r in rows if r["level"] == "block"])
        self.assertEqual(program.expressions, 4)
        self.assertEqual(program.blocks[0].attributes, dict(base_size=2, land_position=(12, 4)))

    def test_bad_arithmetic_reports_origin_and_blocks(self):
        for value in ("(2 +)", "(1 / 0)", "(1 + 2 * 2147483647 / 2)", "1e300", "INF", "NaN",
                      "(3 + MISSING)", "(3+4)", "(X & 1)", "((1 + 5) / 3)"):
            with self.subTest(value=value):
                _, rows = parse(b'#include params.inc\n<LAND_GENERATION> create_land { base_size N }',
                                {"params.inc": ("\n#const N "+value).encode()})
                item = next(v for v in rows if v["level"] == "block")
                self.assertEqual((item["code"], item["examples"][0]), ("rms_value", "params.inc · L2"))
        _, rows = parse(b"<LAND_GENERATION> create_land { base_size NO_FORWARD } #const NO_FORWARD 1")
        self.assertEqual(rows[0]["code"], "rms_value")
        _, rows = parse(b"#const V (9 / 2) <LAND_GENERATION> create_land { base_size V }")
        self.assertEqual(rows[0]["code"], "rms_rounding")
        _, rows = parse(b"if (1 + 2) endif <LAND_GENERATION> create_player_lands {}")
        self.assertEqual(rows[0]["code"], "rms_condition")

    def test_no_filesystem_includes_or_recursion(self):
        for name in ('../outside', 'C:\\local', '/absolute', 'nested/../../escape', '\\\\server\\share'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                parse(('#include "' + name + '"').encode())
        with self.assertRaisesRegex(ValueError, "循环"):
            parse(b"#include x.inc", {"x.inc": b"#include test.rms"})
        with self.assertRaises(ValueError):
            parse(b"if UNKNOWN end_random")
        with self.assertRaises(ValueError):
            parse(b"/* unterminated")
        with self.assertRaises(ValueError):
            parse(b"#include foo", {"foo": b"\x00"})
        with self.assertRaises(ValueError):
            parse(b"#include foo", {"foo": b"", "Foo": b""})
        with self.assertRaisesRegex(ValueError, "依赖展开"):
            parse(b"#include foo\n"*512, {"foo": b"/* No tokens */"})
        with patch("sim.maps.rms_parser.MAX_BYTES", 180):
            with self.assertRaisesRegex(ValueError, "依赖展开"):
                parse(b"#include f\n"*9, {"f": b" "*80})

    def test_formats_and_scan(self):
        for event in ("subprocess.Popen", "socket.connect", "os.system"):
            with self.assertRaises(PermissionError):
                _local_only(event, ())
        for name in ("../foo.rms", "C:\\temp\\foo.rms", "file.xs", "file.aoe2scenario.zip", "x.rms:alt"):
            with self.assertRaises(ValueError):
                filename(name)
        with self.assertRaises(ValueError):
            dimensions(501, 501)
        with self.assertRaises(ValueError):
            read_binary(b"", ".aoe2scenario")
        with TemporaryDirectory() as d:
            for name in ("test.RMS", "a.aoe2scenario", "b.aoe2record", "c.xs", "ignored.exe"):
                Path(d, name).touch()
            self.assertEqual(len(list(scan(d))), 3)

    def test_team_codes_and_terrain(self):
        raw = dict(source={"format": "aoe2record"}, players=[
            dict(id=1, team=2, diplomacy=[0, 1, 4, 2, 4]),
            dict(id=2, team=3, diplomacy=[0, 4, 1, 4, 2]),
            dict(id=3, team=2, diplomacy=[0, 2, 4, 1, 4]),
            dict(id=4, team=3, diplomacy=[0, 4, 2, 4, 1])])
        issues = Issues()
        self.assertEqual(_diplomacy(raw, issues), {1: 1, 2: 2, 3: 1, 4: 2})
        self.assertFalse(issues.output())
        raw["players"][0]["diplomacy"][3] = 4
        _diplomacy(raw, issues)
        self.assertIn("asymmetric_teams", {i["code"] for i in issues.output()})
        self.assertEqual([terrain_symbol(i) for i in (0, 1, 4, 47, 65000)], [".", "~", "=", "#", None])
        for tier, name in enumerate(("low", "low", "medium", "high")):
            self.assertEqual(resource_tag({"source": {"startingResources": tier}}), name+"-resources-start")


class OpeningTest(unittest.TestCase):
    """Public stand-in, for invariants only. No claims about the private profile."""

    def setUp(self):
        d = TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.enterContext(studio_standin.pinned())
        self.profile = studio_standin.profiles()["match"]
        self.library = Library(self.profile, d.name)
        self.opts = self.profile.options
        self.catalog = SimpleNamespace(objects={109: self.opts["base"], 83: self.opts["worker"],
                                               448: "scout"}, rules=self.profile.rules, civilizations={})
        self.enterContext(patch.object(converted, "script_catalog", return_value=(self.catalog, ())))

    def opening(self, seed=1):
        return generate("groves.rms", SAMPLE, self.profile, dependencies=DEPENDENCY, seed=seed, size=80)

    def test_dense_forest_only_has_room_on_small_two_seat_maps(self):
        from sim.maps.projection import assemble, capacity_error
        source = dict(format="aoe2scenario", version="1.59")
        cfg = self.opening()["scenario"]
        def issues_for(rows=128, cols=128, seats=2, **overrides):
            size = 10240 - len(cfg["units"])
            nodes = [dict(source="forest", blocks=True)]*size
            slots = list(cfg["slots"])
            if seats == 3:
                slots.append(dict(slots[0], id=3))
            doc = assemble(self.profile, {**source, **overrides},
                           dict(cfg, nodes=nodes, map=dict(rows=["."*cols]*rows), slots=slots), Issues())
            self.assertFalse(doc["trainingEligible"])
            return {x["code"] for x in doc["issues"]}
        self.assertIsNone(capacity_error(10240, 9984, small_forest=True))
        self.assertTrue(capacity_error(10241, 10241, small_forest=True))
        self.assertTrue(capacity_error(10240, 9983, small_forest=True))
        self.assertTrue(capacity_error(8193, 8193))
        self.assertEqual(issues_for(), {"large_forest"})
        terrain = dict(format="rms", version="sim.rms.subset.v5", terrainTrees=10000)
        self.assertEqual(issues_for(**terrain), {"large_forest"})
        for overrides in (dict(terrainTrees=200), dict(terrainTrees=17000), dict(rows=127),
                          dict(seats=3), dict(cols=129), dict(version="sim.rms.subset.v4")):
            self.assertIn("budget", issues_for(**{**terrain, **overrides}), overrides)
        for setting in (dict(rows=129), dict(cols=129), dict(seats=3),
                        dict(format="aoe2record"), dict(format="rms"), dict(version="1.58")):
            self.assertIn("budget", issues_for(**setting), setting)

    def test_preview_only_runs_cannot_bypass_the_map_gate_via_direct_create(self):
        doc = self.opening()
        doc["issues"].append(dict(level="block", code="rms_wall_line"))
        for reverse in (False, True):
            with self.assertRaisesRegex(ValueError, "只能预览"):
                create(doc, self.profile, seed=771, duration=60, reverse=reverse)
        self.assertTrue(measure(doc, profile=self.profile)["blocked"])

    def test_opening_forest_index_is_transient_and_order_preserving(self):
        from contextlib import nullcontext
        from sim.passage import Passage
        doc = self.opening()
        original = deepcopy(doc)
        self.assertGreaterEqual(len(doc["scenario"]["nodes"]), 256)
        indexed = create(doc, self.profile, seed=17, duration=120)
        with patch.object(Passage, "opening_nodes", lambda _p, world: nullcontext(world.resource)):
            one = create(doc, self.profile, seed=17, duration=120)
        self.assertEqual(doc, original)
        self.assertEqual(one.checksum(), indexed.checksum())
        self.assertEqual(one.passage.trees, indexed.passage.trees)
        self.assertEqual(one.passage.static, indexed.passage.static)
        self.assertIsInstance(indexed.grid.forest, frozenset)
        self.assertEqual(one.grid.revision, indexed.grid.revision)
        self.assertEqual(one.grid.forest, indexed.grid.forest)
        self.assertEqual([one.observe(k) for k in one.players],
                         [indexed.observe(k) for k in indexed.players])
        self.assertFalse(hasattr(indexed.passage, "_opening_cells"))

    def test_opening_index_keeps_collision_checks_even_after_an_error(self):
        w = create(self.opening(), self.profile, seed=1, duration=120)
        original = w.grid.forest
        mobile = next(u.pos for u in w.units.values() if u.kind == self.opts["worker"])
        occupied = {(int(x), int(y)) for x, y in
                    [n.pos for n in w.nodes.values()]+[u.pos for u in w.units.values()]}
        points = [(x+.5, y+.5) for y in range(w.grid.height) for x in range(w.grid.width)
                  if (x, y) not in occupied and w.grid.buildable(x, y, "land")]
        tree, site = points[:2]
        with self.assertRaises(ValueError):
            with w.passage.opening_nodes(w) as place:
                with self.assertRaises(ValueError):
                    place(kind="wood", pos=mobile, amount=8, blocks=True)
                place(kind="gold", pos=site, amount=4)
                with self.assertRaises(ValueError):
                    place(kind="wood", pos=site, amount=8, blocks=True)
                uid = place(kind="wood", pos=tree, amount=9, blocks=True)
                place(kind="wood", pos=tree, amount=9, blocks=True)
        self.assertIsInstance(w.grid.forest, frozenset)
        self.assertFalse(hasattr(w.passage, "_opening_cells"))
        self.assertEqual(w.grid.forest, original.union([tuple(map(int, tree))]))
        self.assertEqual(w.passage.remaining[uid], tuple(map(int, tree)))
        with self.assertRaises(ValueError):
            w.resource("wood", site, 4, blocks=True)
        w.nodes[uid].amount = 0
        w.passage.harvested(w)
        self.assertEqual(w.grid.forest, original)
        self.assertIn(uid, w.passage.trees)
        self.assertNotIn(uid, w.passage.remaining)
        w.resource("wood", tree, 1, blocks=True)

    def test_fixed_and_mirror_no_top_up(self):
        original = self.opening()
        self.assertFalse([i for i in original["issues"] if i["level"] == "block"])
        self.assertEqual(self.opening(), original)
        self.assertNotEqual(self.opening(2)["scenario"]["map"], original["scenario"]["map"])
        self.assertFalse(original["trainingEligible"])
        self.assertEqual(len(original["scenario"]["units"]), 10)
        self.assertEqual(len(original["markers"]["relics"]), 5)
        world = create(original, self.profile, seed=1, duration=120)
        mirror = create(original, self.profile, seed=1, duration=120, reverse=True)
        self.assertEqual(len(world.units), 10)
        self.assertEqual(len(world.nodes), len(original["scenario"]["nodes"]))
        self.assertGreater(len(world.grid.forest), 0)
        self.assertEqual(world.grid.forest, {(79-x, y) for x, y in mirror.grid.forest})
        self.assertEqual(world.grid.heights, tuple(r[::-1] for r in mirror.grid.heights))
        doc = deepcopy(original)
        for unit in doc["scenario"]["units"]:
            if unit["kind"] == self.opts["base"]:
                unit["pos"][0] = 0
                break
        with self.assertRaises(ValueError):
            create(doc, self.profile, seed=1, duration=120)
        check = measure(doc, profile=self.profile)
        self.assertTrue(check["blocked"])
        self.assertEqual(check["issues"][-1]["code"], "opening")
        self.assertNotIn("paths", check)

    def test_editor_report_distinguishes_declared_seed_and_estimated_quantities(self):
        from sim.maps.metrics import compare_scenarios

        ref = self.opening(7)
        ref["source"] = dict(format="aoe2scenario", version="1.59", build=None, sha256="a"*64)
        with patch("sim.maps.binary.read_binary", return_value={}) as reader, \
                patch("sim.maps.projection.project", return_value=ref):
            result = compare_scenarios(self.profile, "groves.rms", SAMPLE, DEPENDENCY,
                                       [("given", b"one", 7), ("other", b"two", -12)])
        self.assertFalse(result["trainingEligible"] or result["calibrated"] or result["failedInputs"])
        self.assertEqual([c.args[1] for c in reader.call_args_list], [".aoe2scenario"]*2)
        same, other = result["runs"]
        self.assertEqual([same["declaredSeed"], other["declaredSeed"]], [7, -12])
        self.assertEqual(same["settings"]["size"], 80)
        self.assertEqual(same["settings"]["players"], 2)
        for row in (same, other):
            self.assertEqual(row["seedSource"], "declared")
            self.assertEqual(row["referenceAmounts"], "not_observed")
            self.assertTrue(row["repeatIdentical"])
            self.assertFalse(row["reference"]["blocked"])
            self.assertNotIn("seed", row["reference"]["source"])
            diff = row["generated"]["comparison"]
            self.assertEqual(diff["landAtReferenceStarts"],
                             dict(measured=False, reason="other_terrain_passes"))
            self.assertFalse(diff["comparableSeedAndSize"])
            self.assertIsNone(diff["referenceSeed"])
            self.assertIsNone(diff["resourcesWithAmounts"])
            self.assertEqual(row["deSeedParity"], "not_verified")
        self.assertEqual(same["generated"]["comparison"]["terrainCountMismatch"], 0)
        self.assertEqual(same["generated"]["comparison"]["terrainIdChanged"], 0)
        self.assertEqual(same["delta"]["geometry"]["forestTiles"], 0)
        counts = same["generated"]["comparison"]["projectedCounts"]
        self.assertEqual(sum(row["reference"] for row in counts["terrain"].values()), 6400)
        self.assertEqual(sum(row["reference"] for row in counts["units"].values()), 10)
        self.assertEqual(counts["relics"]["relic"]["generated"], 5)
        self.assertTrue(all(row["delta"] == 0 for group in counts.values() for row in group.values()))
        self.assertEqual(same["generated"]["comparison"]["startShiftBySeat"], {"1": 0, "2": 0})
        self.assertTrue(max(other["generated"]["comparison"]["startShiftBySeat"].values()) > 0)
        self.assertNotEqual(same["generated"]["id"], other["generated"]["id"])
        self.assertNotIn("seed", ref["source"])

    def test_editor_measurements_distinguish_projection_from_observation(self):
        from sim.maps.metrics import _diff

        doc = self.opening(7)
        ref = deepcopy(doc)
        ref["source"] = dict(format="aoe2scenario", version="1.59", sha256="c"*64)
        diff = measure(doc, ref, profile=self.profile)["comparison"]
        self.assertIsNone(diff["resourcesWithAmounts"])
        self.assertEqual(diff["projectedResourcesWithAmounts"], dict(extra=0, missing=0))
        self.assertEqual(diff["forestChanged"], 0)
        trees = [n for n in ref["scenario"]["nodes"] if n["blocks"]]
        self.assertGreater(len(trees), 1)
        trees[0]["amount"] += 17
        diff = _diff(doc, ref)
        self.assertIsNone(diff["resourcesWithAmounts"])
        self.assertEqual(diff["projectedResourcesWithAmounts"], dict(extra=1, missing=1))
        self.assertEqual(diff["resources"], dict(extra=0, missing=0))
        # Keep the number of trees, change the two physical cells.
        occupied = {tuple(n["pos"]) for n in trees}
        pos = next((x+.5, 1.5) for x in range(80) if (x+.5, 1.5) not in occupied)
        trees[0]["pos"] = pos
        self.assertEqual(_diff(doc, ref)["forestChanged"], 2)
        ref["scenario"]["map"]["rows"] = ref["scenario"]["map"]["rows"][:-1]
        self.assertIsNone(_diff(doc, ref)["forestChanged"])

    def test_editor_comparison_rejects_ambiguous_settings_and_preserves_later_inputs(self):
        from sim.maps.metrics import compare_scenarios

        bad = self.opening()
        bad["issues"].append(dict(code="asymmetric_teams", level="block", message="invalid"))
        good = self.opening()
        for doc in (bad, good):
            doc["source"] = {"format": "aoe2scenario", "version": "1.59", "build": None}
        scenes = [(str(i), b"x", i) for i in (None, True, 2**31, -(2**31)-1, 1, 2, 3)]
        with patch("sim.maps.binary.read_binary", side_effect=[ValueError("corrupt"), {}, {}]), \
                patch("sim.maps.projection.project", side_effect=[bad, good]):
            rows = compare_scenarios(self.profile, "groves.rms", SAMPLE, DEPENDENCY, scenes)
        self.assertEqual(rows["failedInputs"], 6)
        self.assertIn("corrupt", rows["runs"][4]["error"])
        self.assertIn("外交", rows["runs"][5]["error"])
        self.assertTrue(rows["runs"][-1]["repeatIdentical"])
        for row in rows["runs"][:6]:
            self.assertIsNone(row["generated"])
            self.assertIsNone(row["repeatIdentical"])

    def test_compare_editor_cli_validates_format_and_batch_limit(self):
        from sim.maps.__main__ import dispatch, parser

        parser0 = parser()
        with patch("sim.maps.__main__.converted.load", return_value=self.profile), \
                patch("sim.maps.binary.read_binary") as binary:
            for answers in (["--scene", "5", "wrong.aoe2record"], ["--scene", "0", "s.aoe2scenario"]*33):
                with self.assertRaisesRegex(ValueError, "32"):
                    dispatch(parser0.parse_args(["compare-editor", str(ROOT / "groves.rms"), *answers]))
            items = dispatch(parser0.parse_args(["compare-editor", str(ROOT / "groves.rms"),
                                                  "--scene", "auto", "folder/hidden.aoe2scenario",
                                                  "--scene", "-7", "folder/missing.aoe2scenario"]))
        self.assertEqual(items["failedInputs"], 2)
        self.assertNotIn("folder", json.dumps(items))
        self.assertEqual(items["runs"][1]["declaredSeed"], -7)
        binary.assert_not_called()

    def test_html_keeps_json_contract_and_labels_untrusted_content_as_text(self):
        from base64 import b64decode
        from sim.maps.__main__ import dispatch, parser
        from sim.maps.visual import PAYLOAD

        folder = self.library.root.parent
        record = folder / "ref.aoe2record"
        record.write_bytes(b"source")
        viewer = folder / "private.html"
        ref = generate("groves.rms", SAMPLE, self.profile, dependencies=DEPENDENCY,
                       seed=7, size=80, team_positions=False)
        ref["source"] = dict(format="aoe2record", seed=7, headerOnly=True, version="test", sha256="f"*64)
        ref["terrainIds"][0][0] = 65535
        ref["scenario"]["map"]["heights"][0][0] = 255
        markup = "</script><script>window.__untrusted=true</script>"
        ref["issues"].append(dict(level="block", code="untrusted", message=markup, examples=[], count=1))
        args = ["--builtin-only", "compare", str(ROOT / "groves.rms"), str(record),
                "--dependency", "grove.inc="+str(ROOT / "grove.inc")]
        with patch("sim.maps.__main__.converted.load", return_value=self.profile), \
                patch("sim.maps.binary.read_binary", return_value={"recordingLobby": {"teamPositions": False}}) as reader, \
                patch("sim.maps.projection.project", return_value=ref):
            original = dispatch(parser().parse_args(args))
            result = dispatch(parser().parse_args(args+["--html", str(viewer)]))
        self.assertEqual(reader.call_count, 2)
        self.assertEqual(result, original)
        self.assertFalse(self.library.root.exists())
        text = viewer.read_text(encoding="utf8")
        self.assertNotIn(PAYLOAD, text)
        self.assertNotIn(markup, text)
        self.assertNotIn(str(folder), text)
        self.assertIn("default-src 'none'", text)
        data = text.split('id="source" type="application/json">', 1)[1].split("</script>", 1)[0]
        header, ((meta, actual, generated),) = json.loads(data)
        self.assertFalse(header["trainingEligible"] or header["calibrated"])
        self.assertEqual(header["deSeedParity"], "not_verified")
        self.assertEqual(meta["settings"]["seed"], 7)
        self.assertIs(meta["settings"]["team_positions"], False)
        self.assertEqual(meta["recordingLobby"], result["runs"][0]["recordingLobby"])
        self.assertEqual(meta["recordingLobby"]["positionSource"], "recording")
        self.assertEqual(meta["diff"]["forestChanged"], 0)
        self.assertIn('id="evidence"', text)
        self.assertIn('id="setupDetails"', text)
        self.assertEqual(generated["source"]["objectPlacement"],
                         original["runs"][0]["generated"]["source"]["objectPlacement"])
        self.assertEqual(actual["issues"][-1]["message"], markup)
        self.assertTrue(actual["blocked"])
        self.assertEqual(b64decode(actual["map"]["terrain"])[:2], b"\xff\xff")
        self.assertEqual(b64decode(actual["map"]["height"])[0], 255)
        self.assertEqual(generated["id"], original["runs"][0]["generated"]["id"])
        self.assertNotIn("scenario", generated)
        self.assertNotIn("map", original["runs"][0]["generated"])

    def test_html_distinguishes_invalid_input_and_unavailable_layout(self):
        from sim.maps.metrics import compare_scenarios
        from sim.maps.visual import ComparisonPage

        target = self.library.root.parent / "result.html"
        report = ComparisonPage(target)
        ref = self.opening()
        ref["source"] = dict(format="aoe2scenario", version="1.59")
        with patch("sim.maps.binary.read_binary", return_value={}), \
                patch("sim.maps.projection.project", return_value=ref):
            result = compare_scenarios(self.profile, "missing.rms", SAMPLE, {},
                                       [("bad", b"x", None), ("scene", b"y", 1)], capture=report.capture)
        report.write(result)
        data = target.read_text(encoding="utf8").split('id="source" type="application/json">')[1]
        _, (bad, no_map) = json.loads(data.split("</script>")[0])
        self.assertIn("error", bad[0])
        self.assertEqual(bad[1:], [None, None])
        self.assertIn("map", no_map[1])
        self.assertNotIn("map", no_map[2])
        self.assertIsNone(no_map[0]["repeatIdentical"])
        self.assertTrue(no_map[2]["blocked"])
        self.assertIsNone(no_map[0]["diff"])

    def test_comparison_page_never_overwrites_or_writes_past_limit(self):
        from sim.maps.visual import ComparisonPage

        directory = self.library.root.parent
        with self.assertRaisesRegex(ValueError, "html"):
            ComparisonPage(directory / "input.rms")
        target = directory / "other.html"
        report = ComparisonPage(target)
        result = dict(script="test", runs=[])
        target.write_bytes(b"other")
        with self.assertRaisesRegex(ValueError, "已存在"):
            ComparisonPage(target)
        with self.assertRaises(FileExistsError):
            report.write(result)
        self.assertEqual(target.read_bytes(), b"other")
        other = directory / "large.html"
        with patch("sim.maps.visual.MAX_PAGE", 16), self.assertRaisesRegex(ValueError, "64 MiB"):
            ComparisonPage(other).write(result)
        self.assertFalse(other.exists())

    def test_only_active_players_contribute_outgoing_editor_relations(self):
        from sim.maps.metrics import _editor_alliances
        players = [dict(id=2, diplomacy=[3, 3, 0, 0]), dict(id=4, diplomacy=[3, 3, 3, 3])]
        self.assertEqual(_editor_alliances(players),
                         dict(activeSeats=[2, 4], oneWayAllies=[[2, 4]], alliesOutsideActive=[[2, 3]]))
        players[0]["diplomacy"][2] = 3
        players[1]["diplomacy"][1] = 0
        self.assertIsNone(_editor_alliances(players))

    def test_per_record_flags_only_select_the_matching_lobby_setting(self):
        ref = self.opening(7)
        ref["source"] = dict(format="aoe2record", seed=7, version="test", sha256="f"*64)
        cases = [("a", b"1"), ("b", b"2"), ("c", b"3"), ("d", b"4")]
        flags = [dict(teamPositions=False, teamTogether=True, lockTeams=True),
                 dict(teamPositions=True, teamTogether=False, lockTeams=False),
                 dict(teamTogether=True, lockTeams=True), dict(teamPositions=1)]

        def compare(**kw):
            with patch("sim.maps.binary.read_binary", side_effect=[dict(recordingLobby=v) for v in flags]), \
                    patch("sim.maps.projection.project", return_value=ref):
                return compare_recordings(self.profile, "groves.rms", SAMPLE, DEPENDENCY, cases, **kw)

        results = compare()
        self.assertEqual(results["failedInputs"], 2)
        rows = results["runs"]
        self.assertEqual([r["settings"]["team_positions"] for r in rows], [False, True, None, None])
        self.assertEqual([r["recordingLobby"]["positionSource"] for r in rows],
                         ["recording", "recording", "missing", "missing"])
        self.assertEqual([r["generated"]["source"]["teamPositions"] for r in rows[:2]], [False, True])
        self.assertGreater(rows[0]["generated"]["comparison"]["forestChanged"], 0)
        self.assertEqual(rows[1]["generated"]["comparison"]["forestChanged"], 0)
        for r in rows[2:]:
            self.assertIsNone(r["generated"])
            self.assertIsNone(r["repeatIdentical"])
            self.assertIn("--team-positions", r["error"])
        for fixed in (True, False):
            other = compare(team_positions=fixed)
            self.assertEqual(other["failedInputs"], 0)
            for ref_row, row, original in zip(rows, other["runs"], flags):
                self.assertEqual(row["reference"], ref_row["reference"])
                self.assertIs(row["settings"]["team_positions"], fixed)
                self.assertIs(row["generated"]["source"]["teamPositions"], fixed)
                self.assertEqual(row["recordingLobby"]["positionSource"], "override")
                self.assertEqual(row["deSeedParity"], "not_verified")
                differs = (fixed != original["teamPositions"] if type(original.get("teamPositions")) is bool
                           else None)
                self.assertIs(row["recordingLobby"]["overrideDiffers"], differs)
        with self.assertRaises(ValueError):
            compare(team_positions=1)

    def test_position_flags_are_distinct_for_recordings_and_editor_exports(self):
        from contextlib import redirect_stderr
        from io import StringIO
        from sim.maps.__main__ import parser
        arg = ["compare", "a.rms", "b.aoe2record"]
        command = parser()
        for option, expected in (([], None), (["--team-positions"], True), (["--no-team-positions"], False)):
            self.assertIs(command.parse_args(arg + option).team_positions, expected)
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            command.parse_args(arg + ["--team-positions", "--no-team-positions"])
        editor = ["compare-editor", "a.rms", "--scene", "9", "a.aoe2scenario"]
        self.assertIs(command.parse_args(editor).no_team_positions, False)
        self.assertIs(command.parse_args(editor + ["--no-team-positions"]).no_team_positions, True)

    def test_broken_reference_does_not_skip_next(self):
        def load(item):
            if not item:
                raise FileNotFoundError("missing")
            return item

        ref = self.opening()
        ref["source"]["format"] = "aoe2record"
        with patch("sim.maps.binary.read_binary",
                   side_effect=[ValueError("truncated"), {"recordingLobby": {"teamPositions": True}}]), \
                patch("sim.maps.projection.project", return_value=ref):
            result = compare_recordings(self.profile, "groves.rms", SAMPLE, DEPENDENCY,
                                        [("gone", None), ("broken", b"x"), ("ok", b"ok")], read=load)
        self.assertEqual(result["failedInputs"], 2)
        self.assertFalse(result["calibrated"])
        first, second, third = result["runs"]
        self.assertIn("missing", first["error"])
        self.assertIn("truncated", second["error"])
        for row in (first, second):
            for name in ("reference", "generated", "repeatIdentical", "delta"):
                self.assertIsNone(row[name])
        self.assertTrue(third["repeatIdentical"])
        self.assertEqual(third["deSeedParity"], "not_verified")
        self.assertFalse(third["reference"]["blocked"])

    def test_fixed_controllers_only_see_public_grid(self):
        doc = self.opening()
        cfg = lobby(doc, "a"*64, acknowledge=True)
        for seat in cfg["seats"]:
            seat.update(strategy=self.opts["default"])
        w = create(doc, self.profile, seed=2, duration=120)
        bots, public, _ = policies(doc, w, settings(doc, cfg["seats"], 120), self.profile, False)
        grid = bots[1].grid
        self.assertIs(grid, public[1].grid)
        self.assertNotEqual(grid.heights, w.grid.heights)
        self.assertIn("0", "".join(grid.explored))
        self.assertIn("1", "".join(grid.explored))
        seen = w._visibility()
        for y in range(grid.height):
            for x in range(grid.width):
                visible = seen(1, (x+.5, y+.5))
                self.assertEqual(grid.explored[y][x], "1" if visible else "0")
                self.assertEqual(grid.rows[y][x], w.grid.rows[y][x] if visible else ".")
                self.assertEqual(grid.heights[y][x], w.grid.heights[y][x] if visible else 0)
        self.assertEqual(public[1].starts[2], (40, 40))
        self.assertNotEqual(tuple(doc["starts"]["2"]), public[1].starts[2])
        self.assertEqual(grid.forest, w.routes[1].forest)
        self.assertLess(len(grid.forest), len(w.grid.forest))
        self.assertFalse(w.observe(1).visible)
        self.assertLess(len(w.players[1].resources), len(w.nodes))
        metrics = measure(doc, doc, profile=self.profile)
        self.assertTrue(metrics["paths"][0]["reachable"])
        self.assertEqual(metrics["comparison"]["heightChanged"], 0)
        self.assertEqual(metrics["deSeedParity"], "not_verified")
        self.assertGreater(metrics["geometry"]["woodlineEdges"], 0)
        self.assertGreaterEqual(metrics["geometry"]["stands"], 1)
        self.assertEqual(_difference(metrics, metrics)["geometry"]["slopeFraction"], 0)
        self.assertIsNone(_difference(dict(metrics, blocked=True), metrics))

    def test_static_access_uses_work_radius_fords_and_real_obstacles(self):
        from sim.map import Grid
        from sim.maps.access import opening_access

        def actor(i, point, carrier=0):
            return SimpleNamespace(owner=i, kind="worker", pos=point, inside=carrier, builders_needed=0)
        grid = Grid(["...~...", "...~...", "...~...", "...~...", "...~..."])
        grid.set_forest({(1, 1)})
        w = SimpleNamespace(grid=grid, units={1: actor(1, (1.5, 2.5)), 2: actor(2, (5.5, 2.5)),
                                               3: actor(1, (5.5, 2.5), carrier=4)})
        homes = {"1": (1, 2), "2": (5, 2)}
        sites = [dict(source="forest", medium="land", pos=(1.5, 1.5), amount=101),
                 dict(source="gold_vein", medium="land", pos=(4.5, 2.5), amount=800),
                 dict(source="hunt", medium="land", pos=(1.5, 1.5), amount=200),
                 dict(source="fish", medium="water", pos=(3.5, 2.5), amount=100)]
        def read():
            return opening_access(w, homes, sites, "worker")
        data = read()
        a, b = data["seats"].values()
        self.assertEqual(a["workers"], 1)
        self.assertEqual(a["supplyWithin15"]["forest"], 101)
        self.assertEqual(a["blockedWithin15"]["gold_vein"], 800)
        self.assertIsNone(a["nearest"]["gold_vein"])
        self.assertNotIn("hunt", a["nearest"])
        self.assertNotIn("fish", a["nearest"])
        self.assertEqual(b["blockedWithin15"]["forest"], 101)
        self.assertEqual(data["supplySpreadWithin15"]["gold_vein"], 800)
        # A ford changes access without moving the gold or changing its amount.
        w.grid = Grid(["...~...", "...~...", "...=...", "...~...", "...~..."])
        w.grid.set_forest({(1, 1)})
        self.assertEqual(read()["supplySpreadWithin15"]["gold_vein"], 0)
        w.grid.solid[(3, 2)] = 42
        self.assertEqual(read(), data)
        w.units[3].inside = 0
        self.assertEqual(read()["seats"]["1"]["supplyWithin15"]["gold_vein"], 800)
        w.units[2].inside = 5
        self.assertIsNone(read()["seats"]["2"]["blockedWithin15"])
        self.assertIsNone(read()["supplySpreadWithin15"])

    def test_static_access_agrees_with_grid_route_at_corners(self):
        from sim.map import Grid
        from sim.maps.access import _regions, _targets

        grid = Grid(["..#...", ".#....", "#..~..", "..~...", ".#~.#."])
        grid.set_forest({(1, 0), (2, 1), (2, 2), (3, 3)})
        sources = [(0, 0), (0, 3), (3, 1)]
        labels = _regions(grid, sources)
        for a, b in sources:
            start = a+.5, b+.5
            region = labels[b*grid.width+a]
            self.assertTrue(region)
            for i in range(grid.width):
                for j in range(grid.height):
                    for u, v in ((.5, .5), (0, 0), (0, .99999), (.999999, .5)):
                        end = (i+u, j+v)
                        direct = bool(grid.route(start, end, "land", 1))
                        self.assertEqual(direct, region in _targets(grid, labels, end), (start, end))

    def test_hidden_height_and_shore_reveal_only_after_scouting(self):
        from sim.map import Grid
        actual = Grid(["....", "..~.", "#==."], heights=[[0]*4, [3]*4, [2]*4])
        blank = fog.empty(SimpleNamespace(grid=actual))
        self.assertTrue(fog._observe(blank, actual, [(0.5, 0.5, .6)]))
        self.assertEqual(blank.rows, ("....",)*3)
        self.assertEqual(blank.elevation((2.5, 1.5)), 0)
        self.assertTrue(fog._observe(blank, actual, [(2.5, 1.5, .75)]))
        self.assertFalse(fog._observe(blank, actual, [(0.5, 0.5, .6)]))
        self.assertEqual(blank.rows, ("....", "..~.", "...."))
        self.assertEqual(blank.elevation((2.5, 1.5)), 3)
        self.assertEqual(blank.explored, ("1000", "0010", "0000"))

    def test_slot_differences_preserve_independent_players_and_alliances(self):
        seats = [dict(id=i, team=team, stock=[100, 120, 50, 0], civ=3, age=1, cap=200)
                 for i, team in enumerate((2, 2, None, None), start=1)]
        renamed = [dict(s, team=t) for s, t in zip(seats, (1, 1, 2, 3))]
        delta = _slot_delta(seats, list(reversed(renamed)))
        self.assertTrue(delta["teamRelationsEqual"])
        self.assertEqual([d["seat"] for d in delta["slotDifferences"]], [1, 2, 3, 4])
        renamed[-1].update(team=2, age=2)
        delta = _slot_delta(seats, renamed)
        self.assertFalse(delta["teamRelationsEqual"])
        self.assertIn(dict(seat=4, field="age", value=1, reference=2), delta["slotDifferences"])
        partial = _slot_delta(seats[1:], renamed[:-1])
        self.assertIsNone(partial["teamRelationsEqual"])
        self.assertEqual((partial["extraSeats"], partial["missingSeats"]), ([4], [1]))
        self.assertIsNone(_slot_delta([], [])["teamRelationsEqual"])

    def test_team_lands_and_grouped_connections(self):
        data = SAMPLE.replace(b"land_percent 24", b"land_percent 24 set_zone_by_team")
        data = data.replace(b"create_connect_all_players_land", b"create_connect_teams_lands")
        args = dict(players=4, size=120, seed=771, dependencies=DEPENDENCY)
        doc = generate("groves.rms", data, self.profile, teams="2,2,4,4", **args)
        self.assertFalse([i for i in doc["issues"] if i["level"] == "block"])
        self.assertEqual(doc["source"]["teams"], [2, 2, 4, 4])
        w = create(doc, self.profile, seed=3, duration=60)
        self.assertEqual([p.slot.team for p in w.players.values()], [2, 2, 4, 4])
        self.assertTrue(w.allied(1, 2))
        self.assertFalse(w.allied(2, 3))
        self.assertTrue(w.allied(3, 4))
        for invalid in ("1,1,1,1", "1,2", "-1,2,3,4", "x,2,0,0"):
            with self.subTest(teams=invalid), self.assertRaises(ValueError):
                generate("groves.rms", data, self.profile, teams=invalid, **args)

    def test_unavailable_never_runs(self):
        result = self.library.add("bad.rms", SAMPLE)
        self.assertTrue(result["blocked"])
        self.assertFalse(result["source"]["generated"])
        self.assertIsNone(preview(self.library.get(result["id"])))
        cfg = lobby(self.library.get(result["id"]), result["id"], acknowledge=True)
        cfg["seats"] = [{}, {}]
        with self.assertRaises(ValueError):
            build(cfg, self.profile, maps=self.library)
        for script in (b"<OBJECTS_GENERATION> create_object 62000 { }", b"<PLAYER_SETUP> run_xs danger"):
            self.assertTrue(self.library.add("unsupported.rms", script)["blocked"])

    def test_storage_and_integrity(self):
        doc = self.opening()
        card = self.library.store("sample.rms", doc)
        self.assertEqual(self.library.store("copy.rms", deepcopy(doc))["id"], card["id"])
        self.assertEqual(len(self.library.listing()["maps"]), 1)
        self.assertFalse(self.library.describe(card["id"], detail=True)["trainingEligible"])
        with self.assertRaises(ValueError):
            self.library.get("../external")
        path = self.library.root / (card["id"]+".json")
        body = json.loads(path.read_bytes())
        body["document"]["scenario"]["nodes"][0]["amount"] += 1
        path.write_text(json.dumps(body), encoding="utf8")
        with self.assertRaisesRegex(ValueError, "指纹"):
            self.library.get(card["id"])
        self.assertEqual(len(self.library.listing()["errors"]), 1)

    def test_listing_reuses_validated_summaries_only(self):
        db = self.library
        uid = db.store("sample.rms", self.opening())["id"]
        expected = db.describe(uid)
        with patch.object(db, "_decode", wraps=db._decode) as decode:
            for _ in range(3):
                listed, = db.listing()["maps"]
                self.assertEqual(listed, expected)
                listed["slots"].clear()
                listed["source"]["format"] = "poison"
                listed["trainingEligible"] = True
            self.assertEqual(decode.call_count, 1)
            self.assertIn("scenario", db.get(uid))
            self.assertIn("preview", db.describe(uid, detail=True))
            self.assertEqual(decode.call_count, 3)
        with patch.object(db, "profile", SimpleNamespace(rules=SimpleNamespace(fingerprint="other"))):
            result = db.listing()
            self.assertEqual(result["maps"], [])
            self.assertIn("另一转换档", result["errors"][0]["message"])
        path = db.root / (uid + ".json")
        original = path.read_bytes()
        info = path.stat()
        for source, changed in [(b"sample.rms", b"second.rms"), (b'"trainingEligible":false', b'"trainingEligible":true ')]:
            with self.subTest(changed=changed):
                self.assertIn(source, original)
                path.write_bytes(original.replace(source, changed))
                os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
                self.assertEqual(path.stat().st_size, info.st_size)
                self.assertEqual(path.stat().st_mtime_ns, info.st_mtime_ns)
                result = db.listing()
                if changed.endswith(b".rms"):
                    self.assertEqual(result["maps"], [dict(expected, name="second.rms")])
                else:
                    self.assertEqual(result["maps"], [])
                    self.assertIn("指纹", result["errors"][0]["message"])
        path.write_bytes(original)
        self.assertEqual(db.listing()["maps"], [expected])
        path.rename(db.root / ("0"*64 + ".json"))
        self.assertEqual(db.listing()["maps"], [])
        self.assertIn("指纹", db.listing()["errors"][0]["message"])

    def test_large_or_evicted_cards_are_read_again(self):
        db = self.library
        for seed in (1, 2):
            db.store("sample.rms", self.opening(seed))
        with patch("sim.maps.library.MAX_CARDS", 1), patch.object(db, "_decode", wraps=db._decode) as decode:
            first = db.listing()
            self.assertEqual(len(first["maps"]), 2)
            self.assertEqual(db.listing(), first)
            self.assertEqual(decode.call_count, 3)
        db = Library(self.profile, db.root.parent)
        with patch("sim.maps.library.MAX_CARD", 1), patch.object(db, "_decode", wraps=db._decode) as decode:
            self.assertEqual(db.listing(), first)
            self.assertEqual(db.listing(), first)
            self.assertEqual(decode.call_count, 4)

    def test_listing_checks_size_limit_before_using_a_cached_card(self):
        db = self.library
        uid = db.store("sample.rms", self.opening())["id"]
        self.assertEqual(db.listing()["maps"][0]["id"], uid)
        size = (db.root / (uid + ".json")).stat().st_size
        with patch("sim.maps.library.MAX_DOC", size-1):
            self.assertIn("超出限制", db.listing()["errors"][0]["message"])
            with self.assertRaisesRegex(ValueError, "超出限制"):
                db.get(uid)
        with patch("sim.maps.library.MAX_DOC", size):
            self.assertEqual(db.listing()["maps"][0]["id"], uid)
        with patch("sim.maps.library.os.fstat", return_value=SimpleNamespace(st_size=size-1)):
            self.assertIn("发生变化", db.listing()["errors"][0]["message"])

    def test_missing_start_never_synthesized(self):
        source = SAMPLE.replace(b"create_object TOWN_CENTER { set_place_for_every_player max_distance_to_players 0 }", b"")
        result = self.library.add("missing.rms", source, dependencies=DEPENDENCY, size=80)
        self.assertTrue(result["blocked"])
        self.assertIn("missing_start", {i["code"] for i in result["issues"]})

    def test_match_editor_amounts_without_reusing_instance_ids_or_mutating_data(self):
        from sim.maps.projection import project
        from sim.maps.quantities import project_with_amounts

        # Deliberately model an editor save that reordered and renumbered objects.
        seed = self.opening()["original"]
        actors = [o for o in seed["objects"] if o["id"] in (109, 83, 448)]
        tree = dict(owner=0, id=351, ref=91001, pos=[1.5, 2.5])
        berry = dict(owner=0, id=59, ref=91002, pos=[2.5, 2.5])
        scene = dict(source=dict(format="aoe2scenario", sha256="a"*64), width=80, height=80,
                     players=seed["players"], tiles=[[0, 0]]*6400, objects=[*actors, tree, berry])
        baseline = project(scene, self.profile)
        raw_objects = [dict(berry, ref=91012, amount=73, resource=0),
                       dict(tree, ref=91011, amount=81, resource=1), *actors]
        src = dict(format="aoe2record", headerOnly=True, sha256="a"*64, version="test", build=123)
        nodes = baseline["scenario"]["nodes"]
        ledger = [dict(nodes[1], label="o91012", amount=73), dict(nodes[0], label="o91011", amount=81)]
        donor = dict(baseline, source=src, issues=[], scenario=dict(baseline["scenario"], nodes=ledger),
                     original=dict(objects=raw_objects, players=seed["players"]))
        saved = deepcopy((scene, donor))
        doc = project_with_amounts(scene, self.profile, "e"*64, donor)
        self.assertEqual(doc["scenario"]["slots"], baseline["scenario"]["slots"])
        self.assertEqual(doc["scenario"]["units"], baseline["scenario"]["units"])
        self.assertEqual(doc["original"]["objects"], scene["objects"])
        self.assertEqual([(n["label"], n["amount"]) for n in doc["scenario"]["nodes"]],
                         [("o91001", 81), ("o91002", 73)])
        self.assertEqual(doc["source"]["resourceRecord"]["different"], 2)
        self.assertNotIn("resourceRecord", baseline["source"])
        self.assertEqual((scene, donor), saved)
        self.assertFalse(doc["trainingEligible"])
        self.assertFalse(any(i["code"].startswith("assume_") for i in doc["issues"]))
        for bad in (dict(source=dict(src, format="rms")), dict(issues=[dict(level="block")])):
            with self.assertRaisesRegex(ValueError, "可开局"):
                project_with_amounts(scene, self.profile, "e"*64, dict(donor, **bad))
        for bad in (dict(tiles=[[1, 0], *scene["tiles"][1:]]), dict(tiles=[[0, 1], *scene["tiles"][1:]]),
                    dict(width=81), dict(players=seed["players"][:1]), dict(source=dict(scene["source"], triggers=2)),
                    dict(objects=[tree, berry]), dict(objects=[*actors, tree]),
                    dict(objects=[*actors, tree, berry, dict(berry, ref=91003)]),
                    dict(objects=[*actors, tree, dict(berry, ref=91001)]),
                    dict(objects=[*actors, tree, dict(berry, owner=2)]),
                    dict(objects=[*actors, tree, dict(berry, pos=[2.50001, 2.5])]),
                    dict(objects=[*actors, tree, dict(berry, id=1059)])):
            with self.assertRaises(ValueError):
                project_with_amounts(dict(scene, **bad), self.profile, "e"*64, donor)
        for bad in (ledger[1:], ledger[:1]*2, [dict(ledger[0], pos=[4, 5]), ledger[1]],
                    [dict(ledger[0], amount=150), ledger[1]], [dict(ledger[0], source="forest"), ledger[1]]):
            other = dict(donor, scenario=dict(donor["scenario"], nodes=bad))
            with self.assertRaisesRegex(ValueError, "开局投影"):
                project_with_amounts(scene, self.profile, "e"*64, other)
        for change in (dict(amount=0), dict(amount=None), dict(amount=0.1), dict(amount=True), dict(status=7),
                       dict(garrison=1), dict(resource=2)):
            other = dict(donor, original=dict(donor["original"],
                         objects=[dict(raw_objects[0], **change), *raw_objects[1:]]))
            with self.assertRaises(ValueError):
                project_with_amounts(scene, self.profile, "e"*64, other)
        self.assertEqual((scene, donor), saved)

    def test_editor_layers_are_diagnostic_and_mirror_as_cells(self):
        from sim.maps.library import features
        from sim.maps.projection import project
        from tools.check_aoe_maps import describe, differences

        source = self.opening()["original"]
        raw = dict(source=dict(format="aoe2scenario"), width=80, height=80, **source,
                   tiles=[[0, 3]] * 6400, terrainLayers=[[0, 5, 32], [27, 13, 32]])
        doc = project(raw, self.profile)
        self.assertEqual(features(doc)["terrainLayers"], raw["terrainLayers"])
        self.assertEqual(features(doc, True)["terrainLayers"], [[79, 5, 32], [52, 13, 32]])
        self.assertEqual(describe(raw)["terrainLayerCounts"], {32: 2})
        empty = dict(raw, terrainLayers=[])
        self.assertEqual(doc["scenario"], project(empty, self.profile)["scenario"])
        sample = measure(doc, project(empty, self.profile), profile=self.profile)["comparison"]
        self.assertEqual(sample["terrainLayersChanged"], 2)
        self.assertEqual(sample["terrainIdChanged"], 0)
        shifted = dict(raw, terrainLayers=[[0, 5, 99], [27, 13, 32], [25, 0, 32]])
        self.assertEqual(differences(raw, shifted)["terrainLayersChanged"], 2)
        self.assertEqual(differences(raw, raw)["terrainLayersChanged"], 0)
        unknown = project(shifted, self.profile, base_terrain=True)
        self.assertTrue(any(i["level"] == "block" and i["code"] == "layer_99" for i in unknown["issues"]))
        legacy = dict(raw)
        del legacy["terrainLayers"]
        self.assertIsNone(differences(raw, legacy)["terrainLayersChanged"])
        self.assertIsNone(describe(legacy)["terrainLayerCounts"])
        self.assertIsNone(measure(doc, project(legacy, self.profile),
                                  profile=self.profile)["comparison"]["terrainLayersChanged"])

    def test_recorded_gate_parts_need_unique_compatible_owners_pose_and_state(self):
        from sim.maps.projection import project
        source = self.opening()["original"]
        raw = dict(source=dict(format="aoe2record", version="66.6"), width=80, height=80,
                   players=source["players"], tiles=[[0, 0]] * 6400)
        centre = dict(id=64, ref=60300, pos=[30, 20.5], owner=1, classId=80, status=2, hp=1650,
                      facet=7, resource=-1, amount=0, group=0, garrison=-1)
        a = dict(centre, id=81, ref=60301, pos=[28.5, 20.5])
        b = dict(centre, id=81, ref=60302, pos=[31.5, 20.5])
        self.catalog.objects[117] = "wall"

        def marks(items):
            doc = project(dict(raw, objects=source["objects"]+items), self.profile)
            self.assertTrue(any(i["level"] == "block" for i in doc["issues"]))
            return doc["markers"].get("gates", [])
        for seq in ([centre, a, b], [b, centre, a]):
            gate, = marks(seq)
            self.assertEqual([p["ref"] for p in gate["ends"]], [a["ref"], b["ref"]])
            self.assertIsNone(gate["size"])  # no flanking walls
        for diff in (dict(owner=2), dict(status=7), dict(garrison=34), dict(amount=3), dict(resource=1),
                     dict(id=95), dict(facet=3), dict(pos=[28.501, 20.5]), dict(group=1), dict(hp=100),
                     dict(classId=70), dict(ref=b["ref"])):
            self.assertEqual(marks([centre, dict(a, **diff), b]), [], diff)
        self.assertEqual(marks([centre, a, b, dict(b, ref=60303)]), [])
        # Centres in different positions must not share an end by iteration order.
        self.assertEqual(marks([centre, a, b, dict(centre, ref=60304, pos=[33, 20.5]),
                                dict(b, ref=60305, pos=[34.5, 20.5])]), [])

    def test_recorded_inactive_wood_never_supplies_an_extra_tree(self):
        from sim.maps.projection import project
        sample = self.opening()["original"]
        raw = dict(source=dict(format="aoe2record", version="66.6"), width=80, height=80,
                   players=sample["players"], tiles=[[0, 0]] * 6400)
        old = dict(id=1054, ref=60100, pos=[3.5, 3.5], owner=0, classId=10, status=7, hp=0,
                   resource=1, amount=100, group=0, garrison=-1)
        live = dict(old, id=1250, ref=60101, status=2, hp=20, group=1)
        for entries in ([old], [old, live], [live, old], [old, dict(live, id=1054)]):
            doc = project(dict(raw, objects=sample["objects"]+entries), self.profile)
            self.assertEqual(doc["original"]["objects"][-len(entries):], entries)
            self.assertIn("object_state", {i["code"] for i in doc["issues"] if i["level"] == "block"})
            amounts = {n["label"]: n["amount"] for n in doc["scenario"]["nodes"] if n["label"] in ("o60100", "o60101")}
            self.assertEqual(amounts, {} if len(entries) == 1 else {"o60101": 100})

    def test_editor_gate_labels_unconfirmed_centres_without_moving_them(self):
        from sim.maps.projection import project
        src = self.opening()["original"]
        gate = dict(owner=1, id=64, ref=60000, status=2, pos=[30, 20.5], captureFlag=0)
        walls = [dict(gate, id=117, ref=10000+i, pos=[x, 20.5]) for i, x in enumerate((27.5, 32.5))]
        self.catalog.objects[117] = "wall"
        self.assertIn("wall", self.profile.rules.types)
        raw = dict(source=dict(format="aoe2scenario", version="1.59"), width=80, height=80,
                   players=src["players"], tiles=[[0, 0]] * 6400, terrainLayers=[])

        def spans(objects, original=raw):
            doc = project(dict(original, objects=src["objects"] + objects), self.profile)
            self.assertTrue(any(i["level"] == "block" for i in doc["issues"]))
            return preview(doc).get("gates", [])

        self.assertEqual(spans([gate, *walls])[0]["size"], [4, 1])
        for entries in ([gate], [gate, walls[0], dict(walls[1], owner=2)],
                        [gate, *walls, dict(walls[1], ref=11, pos=[31.5, 20.5])],
                        [gate, *walls, dict(gate, ref=12)],
                        [dict(gate, pos=[29.5, 20.5]), *walls], [dict(gate, pos=[1, 20.5])]):
            marks = spans(entries)
            self.assertEqual(len(marks), sum(o['id'] == 64 for o in entries))
            for tag in marks:
                self.assertIsNone(tag["size"])
                self.assertEqual(tag["pos"], entries[0]["pos"])
        for obj in (dict(gate, owner=0), dict(gate, garrison=4), dict(gate, status=7), dict(gate, id=659)):
            self.assertFalse(spans([obj, *walls]))
        self.assertFalse(spans([gate, *walls], dict(raw, source=dict(format="aoe2scenario", version="1.58"))))

    def test_editor_layer_invalid_cells_and_object_annotations(self):
        from sim.maps.projection import project
        source = self.opening()["original"]
        source["objects"][0].update(initialFrame=3, hasCaption=True, captureFlag=0)
        raw = dict(source=dict(format="aoe2scenario"), width=80, height=80, **source,
                   tiles=[[0, 0]] * 6400, terrainLayers=[])
        doc = project(raw, self.profile)
        self.assertTrue({"editor_caption", "editor_frame"} <= {i["code"] for i in doc["issues"]})
        self.assertEqual(doc["original"]["objects"][0]["initialFrame"], 3)
        self.assertTrue(any(i["level"] == "block" and i["code"] == "capture_0" for i in doc["issues"]))
        for layers in ([[1, 7, 32], [1, 7, 32]], [[80, 0, 32]], [[0, 1.5, 32]], [[0, 0, -1]]):
            with self.subTest(layers=layers), self.assertRaisesRegex(ValueError, "附加地形"):
                project(dict(raw, terrainLayers=layers), self.profile)

    def test_preplaced_units_cannot_be_enabled_from_scenario_json(self):
        from sim.scenario import reset

        data = dict(self.opening()["scenario"], nodes=[])
        actor = data["units"][0]
        with self.assertRaisesRegex(ValueError, "unknown scenario options"):
            reset(dict(data, preplaced_mobiles={actor["label"]: [1, "scout"]}), rules=self.profile.rules)
        with self.assertRaisesRegex(ValueError, "missing preplaced"):
            reset(data, rules=self.profile.rules, preplaced_mobiles={"missing": (1, "scout")})
        with self.assertRaisesRegex(ValueError, "invalid preplaced"):
            reset(data, rules=self.profile.rules,
                  preplaced_mobiles={actor["label"]: (actor["owner"], actor["kind"])})

    def test_editor_159_capture_flags_need_a_specific_target_and_are_not_monk_immunity(self):
        from sim.maps.projection import project
        source = self.opening()["original"]
        tc = next(o for o in source["objects"] if o["id"] == 109)
        tc.update(status=2, captureFlag=0)
        raw = dict(source=dict(format="aoe2scenario", version="1.59"), width=80, height=80,
                   tiles=[[0, 0]] * 6400, terrainLayers=[], **source)

        def codes(expected):
            result = project(raw, self.profile)
            self.assertFalse(result["trainingEligible"])
            self.assertEqual(result["original"]["objects"], raw["objects"])
            self.assertIn(expected, {i["code"] for i in result["issues"]})
            return {i["code"] for i in result["issues"] if i["level"] == "block"}

        self.assertNotIn("capture_0", codes("capture_off"))
        for flag in (False, 0.0, 1, 2, 3, 9):
            tc["captureFlag"] = flag
            self.assertIn(f"capture_{flag}", codes(f"capture_{flag}"))
        tc["captureFlag"] = 0
        for fmt, v in (("aoe2scenario", "1.58"), ("aoe2scenario", "1.60"), ("aoe2record", "1.59")):
            raw["source"].update(format=fmt, version=v)
            self.assertIn("capture_0", codes("capture_0"))
        raw["source"].update(format="aoe2scenario", version="1.59")
        obj = dict(id=594, ref=99991, owner=1, pos=[1.5, 2.5], status=2, captureFlag=0)
        raw["objects"].append(obj)
        self.assertNotIn("capture_0", codes("capture_sheep_0"))
        obj["captureFlag"] = 2
        self.assertNotIn("capture_2", codes("capture_sheep_2"))
        obj.update(captureFlag=0, owner=0, id=833)
        self.assertIn("capture_0", codes("capture_0"))
        obj["id"] = 65
        self.assertNotIn("capture_0", codes("animal_food"))
        obj["id"] = 64000
        self.assertTrue({"capture_0", "object_64000"} <= codes("capture_0"))

    def test_editor_159_retired_tree_must_have_an_exact_live_counterpart(self):
        from sim.maps.projection import project
        source = self.opening()["original"]
        dead = dict(id=411, ref=99998, owner=0, pos=[3.5, 3.5], status=7)
        live = dict(dead, ref=99999, status=2)
        raw = dict(source=dict(format="aoe2scenario", version="1.59"), width=80, height=80,
                   tiles=[[0, 0]] * 6400, terrainLayers=[], **source)
        raw["objects"].extend([dead, live])
        for objects in ([dead, live], [live, dead]):
            raw["objects"][-2:] = objects
            doc = project(raw, self.profile)
            self.assertIn("retired_tree_411", {i["code"] for i in doc["issues"]})
            nodes = [n for n in doc["scenario"]["nodes"] if n["label"] in ("o99998", "o99999")]
            self.assertEqual([(n["label"], n["amount"], n["blocks"]) for n in nodes], [("o99999", 100, True)])
            self.assertEqual(doc["original"]["objects"][-2:], objects)
        for changes in (dict(pos=[3.6, 3.5]), dict(owner=1), dict(garrison=9), dict(resource=1),
                        dict(captureFlag=0), dict(amount=10), dict(status=5), dict(id=410)):
            raw["objects"][-1] = dict(dead, **changes)
            doc = project(raw, self.profile)
            self.assertIn("object_state", {i["code"] for i in doc["issues"] if i["level"] == "block"})
        raw["objects"][-2:] = [dead]
        doc = project(raw, self.profile)
        self.assertIn("object_state", {i["code"] for i in doc["issues"] if i["level"] == "block"})

    def test_editor_base_terrain_is_explicit_local_and_still_blocks_unknown_tiles(self):
        from sim.maps.projection import project
        doc = self.opening()
        ids = [84, 85, 86, 87, 93, 94, 97, 98, 99, 65000]
        raw = dict(source=dict(format="aoe2scenario"), width=80, height=80,
                   players=doc["original"]["players"], objects=doc["original"]["objects"],
                   tiles=[[k, z] for z, k in enumerate(ids)]+[[0, 0]]*(6400-len(ids)))
        strict = project(raw, self.profile)
        opted = project(raw, self.profile, base_terrain=True)
        self.assertNotIn("baseTerrain", raw["source"])
        self.assertNotIn("baseTerrain", strict["source"])
        self.assertTrue(opted["source"]["baseTerrain"])
        self.assertEqual(opted["terrainIds"], strict["terrainIds"])
        self.assertEqual(opted["scenario"]["map"]["heights"], strict["scenario"]["map"]["heights"])
        self.assertEqual(strict["scenario"]["map"]["rows"][0][:10], "#"*10)
        self.assertEqual(opted["scenario"]["map"]["rows"][0][:10], "....==~~~#")
        self.assertTrue(all(terrain_symbol(k) is None for k in ids))
        self.assertEqual({i["code"] for i in opted["issues"] if i["level"] == "block"}, {"terrain_65000"})
        self.assertEqual(sum(i["count"] for i in opted["issues"] if i["code"].startswith("base_terrain_")), 9)
        self.assertEqual(strict, project(raw, self.profile))
        for ext in ("rms", "aoe2record"):
            with self.assertRaisesRegex(ValueError, "仅适用于编辑器"):
                self.library.add("other."+ext, b"ignored", base_terrain=True)
        with self.assertRaisesRegex(ValueError, "仅适用于编辑器"):
            self.library.add("a.aoe2scenario", b"ignored", base_terrain=1)

    def test_extra_capacity_is_only_for_blocking_trees(self):
        from sim.maps.projection import assemble, capacity_error
        from sim.maps.rms import Builder
        self.assertIsNone(capacity_error(4096, 0))
        self.assertIsNone(capacity_error(8192, 4096))
        self.assertTrue(capacity_error(8193, 8193))
        self.assertTrue(capacity_error(8192, 4095))
        # Account for grouped placement before any per-object loops.
        b = Builder(SimpleNamespace(base=0), 80, 2, 1, self.profile, Issues(), [0, 0])
        b.check_capacity(349, 8192)
        with self.assertRaisesRegex(ValueError, "4096"):
            b.check_capacity(83, 4097)
        b.place(349, 0, (1.5, 1.5), [(1, 1)])
        b.check_capacity(83, 4096)
        with self.assertRaisesRegex(ValueError, "8192"):
            b.check_capacity(349, 8192)
        cfg = self.opening()["scenario"]
        nodes = [dict(source="forest", blocks=False)]*(4097-len(cfg["units"]))
        def inspect(tree):
            nodes[0] = dict(source="forest", blocks=tree)
            result = assemble(self.profile, {}, dict(cfg, nodes=nodes), Issues())
            return {(i["level"], i["code"]) for i in result["issues"]}
        self.assertIn(("block", "budget"), inspect(False))
        self.assertIn(("review", "large_forest"), inspect(True))

    def test_unknown_wood_and_external_scenario_script_block(self):
        from sim.maps.projection import project
        doc = self.opening()
        raw = dict(source=dict(format="aoe2scenario", externalXS=True), width=80, height=80,
                   players=doc["original"]["players"], tiles=[[0, 0]]*6400,
                   objects=[dict(id=60001, owner=0, resource=1, amount=300, ref=1, pos=[10, 10])])
        result = project(raw, self.profile)
        reasons = {i["code"] for i in result["issues"] if i["level"] == "block"}
        self.assertTrue({"external_xs", "object_60001"} <= reasons)
        self.assertEqual(result["scenario"]["nodes"], [])

    def test_prey_binding_uses_the_file_reference_not_the_position_or_stock(self):
        from sim.maps.projection import project
        doc = self.opening()
        # The forest is generated, not a permanently clear test grid. Put
        # all three animals on one free tile, including after mirroring.
        w = create(doc, self.profile, seed=2, duration=120)
        taken = {tuple(o["pos"]) for o in doc["original"]["objects"]}
        p = next([x+.5, y+.5] for y in range(4, 76) for x in range(3, 77)
                 if w.grid.buildable(x, y, "land") and (x+.5, y+.5) not in taken)
        game = dict(owner=0, pos=p, amount=67, status=2, resource=0, garrison=-1)
        raw = dict(source=dict(format="aoe2scenario", version="1.59"), width=80, height=80,
                   players=doc["original"]["players"], tiles=[[0, 0]]*6400,
                   objects=[*doc["original"]["objects"], dict(game, ref=90001, id=65),
                            dict(game, ref=90002, id=48), dict(game, ref=90003, id=2340)])
        result = project(raw, self.profile)
        result["scenario"]["nodes"].reverse()
        for reverse in (False, True):
            w = create(result, self.profile, seed=2, duration=120, reverse=reverse)
            sites = {n["label"]: u for n, u in zip(result["scenario"]["nodes"], w.nodes, strict=True)}
            self.assertEqual(w.fixed_prey[sites["o90001"]], "deer")
            self.assertEqual(w.fixed_prey[sites["o90002"]], "boar")
            self.assertNotIn(sites["o90003"], w.fixed_prey)
            for label in ("o90001", "o90002", "o90003"):
                node = w.nodes[sites[label]]
                self.assertEqual(node.pos, (raw["width"]-p[0] if reverse else p[0], p[1]))
                self.assertEqual(node.amount, 67)
        raw["objects"][-2]["amount"] = 88
        with self.assertRaisesRegex(ValueError, "猎物标签"):
            create(result, self.profile, seed=2, duration=120)

    def test_prey_memory_is_local_by_handle_and_search_sees_only_current_food(self):
        from sim.per.host_objects import Objects
        from sim.per.host_search import Search

        class PublicSearch(Objects, Search):
            def focus(self, f):
                return 0

        prey = {50: "boar", 90: "deer", 30: "deer"}
        grid = SimpleNamespace(observed_sites=0, observed_prey={})
        known = {60: None}
        fog._remember_prey(grid, known, prey)
        self.assertEqual(grid.observed_prey, {})
        known.update({90: None, 50: None})
        fog._remember_prey(grid, known, prey)
        self.assertEqual(grid.observed_prey, {-2: "deer", -3: "boar"})
        host = PublicSearch()
        host.grid, host.mem = grid, {}
        host.view = SimpleNamespace(
            owner=1, tick=12, own=(), visible=(),
            resources=tuple((i, "food", (3.5, 4.5), 67, "land", seen)
                            for i, seen in ((-1, 12), (-2, 12), (-3, 11))),
            harvest_sources=((-1, "hunt"), (-2, "hunt"), (-3, "hunt")))
        frame = SimpleNamespace(value=lambda _, x: x)
        host.prepare_objects(frame)
        host.prepare_search(frame)
        self.assertEqual(host.supply[-1].shape, (-1, -1))
        self.assertEqual(host.supply[-2].shape, (65, 909))
        self.assertEqual(host.supply[-3].shape, (48, 910))
        for code, present in ((909, True), (6, True), (910, False), (5, False), (7, False)):
            self.assertEqual(host.find(frame, "up-find-resource", (None, code, None, 20)), present)
        self.assertEqual([host.objects[h].id for h in host.entries[2]], [-2, -2])
        host.view.tick = 13
        host.view.resources = tuple((*row[:-1], 13 if row[0] == -3 else row[-1]) for row in host.view.resources)
        host.prepare_objects(frame)
        host.prepare_search(frame)
        for code, present in ((909, False), (6, False), (910, True), (5, True), (7, True)):
            self.assertEqual(host.find(frame, "up-find-resource", (None, code, None, 20)), present)
        self.assertEqual([host.objects[h].id for h in host.entries[2]], [-3]*3)

    def test_hunting_quantity_unknown_and_coastal_lots_are_reported_separately(self):
        from sim.maps.projection import project
        doc = self.opening()
        spec = self.profile.rules.types[self.opts["base"]]
        cells = [[0, 0]] * 6400
        from sim.map import Grid
        positions = [o["pos"] for o in doc["original"]["objects"] if o["id"] == 109]
        for pos in positions:
            x, y = Grid.footprint(pos, spec.dimensions)[0]
            cells[y*80+x] = [2, 0]
        prey = dict(id=2340, owner=0, ref=90001, pos=[3.5, 4.5])
        raw = dict(source=dict(format="aoe2scenario"), width=80, height=80,
                   players=doc["original"]["players"], tiles=cells,
                   objects=[*doc["original"]["objects"], prey])
        result = project(raw, self.profile)
        blocked = {i["code"] for i in result["issues"] if i["level"] == "block"}
        self.assertEqual(blocked, {"lot_terrain_1_2", "lot_terrain_2_2", "missing_amount_2340"})
        self.assertIn(["mouflon", [3.5, 4.5], 0, 2340, None], result["markers"]["animals"])
        self.assertFalse(any(x["label"] == "o90001" for x in result["scenario"]["nodes"]))
        prey["amount"] = 67  # An arbitrary measured remainder must override all defaults.
        measured = project(raw, self.profile)
        node = next(n for n in measured["scenario"]["nodes"] if n["label"] == "o90001")
        self.assertEqual((node["source"], node["amount"]), ("hunt", 67))

    def test_individual_footprint_diagnostics_keep_the_file_positions(self):
        from sim.maps.projection import project
        doc = self.opening()
        base = self.profile.rules.types[self.opts["base"]]
        dims = base.dimensions
        width, height = dims if isinstance(dims, tuple) else (dims, dims)
        objects = [dict(id=109, owner=i, ref=i, pos=[i*14+width/2+.5, i*17+height/2])
                   for i in (1, 2)]
        raw = dict(source=dict(format="aoe2scenario"), width=80, height=80,
                   players=doc["original"]["players"], tiles=[[0, 0]]*6400, objects=objects)
        result = project(raw, self.profile)
        issue = next(i for i in result["issues"] if i["code"] == "footprint_109")
        self.assertEqual(issue["count"], 2)
        self.assertEqual(issue["level"], "block")
        self.assertEqual(issue["examples"], [[o["ref"], *o["pos"]] for o in objects])
        self.assertEqual(list(result["starts"].values()), [o["pos"] for o in objects])
