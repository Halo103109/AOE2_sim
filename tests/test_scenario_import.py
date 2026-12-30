"""Offline tests with a redistributable binary generator and fixed independent expectations."""
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import zlib

import tools.scenario_ir as ir
from tools.scenario_import import ImportLimits, ReadGrant, ScenarioImportError, import_scenario
from tests.fixtures.scenario_import.de146 import encode, sample, sections


SOURCE = "5553d077023843bcf6b7d195d026f1047d1073f853bd0a7df49c0b3230696719"
SCENARIO = "af7b7c17c846eb57767cda5551e8b087a57603f7378348693adb9748d73058c2"
MANIFEST = "f602ddd71df890573401e85091a325026c9d5ff2a90d181e406fecc3ebcc2d28"
RIGHTS = ir.RightsClaim("project_original", "e.public", True, True, False)
ACCESS = ReadGrant(True, SOURCE, "e.public")
GRANT = ir.ImportAuthorization("e.public", SOURCE, SCENARIO, True, False, False)


def change(field, delta, fmt, value, **options):
    header, body, offsets = sections(**options)
    altered = bytearray(body)
    struct.pack_into("<" + fmt, altered, offsets[field] + delta, value)
    return encode(header, altered)


def deflate(body):
    return zlib.compress(body, level=9, wbits=-15)


class ImportTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "original.aoe2scenario"
        self.path.write_bytes(sample())

    def read(self, **kwargs):
        params = dict(access=ACCESS, rights=RIGHTS, authorization=GRANT,
                      source_kind="synthetic", context_id="fixture.de")
        return import_scenario(self.path, **(params | kwargs))

    def variant(self, data, **kwargs):
        # Separate test-only host. No production path authorizes a derivative automatically.
        self.path.write_bytes(data)
        access = replace(ACCESS, source_digest=sha256(data).hexdigest())

        def decide(m):
            self.assertEqual(m.source_digest, access.source_digest)
            return replace(GRANT, source_digest=access.source_digest, scenario_digest=m.scenario_digest)

        return self.read(access=access, authorization=decide, **kwargs)

    def refused(self, code, data, **kwargs):
        with self.assertRaises(ScenarioImportError) as cm:
            self.variant(data, **kwargs)
        self.assertEqual(cm.exception.code, code)

    def test_binary_sections_and_identity(self):
        raw = self.path.read_bytes()
        self.assertEqual((len(raw), raw[:4], sha256(raw).hexdigest()), (22077, b"1.46", SOURCE))
        body = zlib.decompress(raw[93:], -15)
        self.assertEqual(len(body), 21979)
        self.assertEqual(struct.unpack_from("<ii", body, 18662), (7, 4))
        self.assertEqual(struct.unpack_from("<dBi", body, 20042), (2.6, 0, 1))
        result = self.read()
        self.assertEqual(ir.scenario_digest(result.spec), SCENARIO)
        self.assertEqual(ir.manifest_digest(result.manifest), MANIFEST)
        self.assertEqual(ir.manifest_from_dict(ir.manifest_to_dict(result.manifest)), result.manifest)
        self.assertEqual(result.manifest.source_digest, SOURCE)
        self.assertEqual(result.manifest.coordinate_transform_id, "de146.west_xy_rad_to_deg.v1")
        self.assertEqual(result.header, ir.ArtifactHeader(
            ir.ARTIFACT_SCHEMA, "parser", SCENARIO, MANIFEST, "scenario_import.de146",
            "1.0", ir.SCHEMA, "fixture.de"))
        self.assertEqual(result.decision, ir.SourceDecision(True, False, False, ("CONFLICT_REDISTRIBUTION",)))
        self.assertFalse(result.decision.training_eligible)

    def test_read_once_unchanged_deterministic(self):
        before = self.path.stat()
        with patch("builtins.open", wraps=open) as opened:
            first = self.read()
        self.assertEqual(opened.call_count, 1)
        self.assertEqual(opened.call_args.args, (self.path, "rb"))
        self.assertEqual(first, self.read())
        self.assertEqual(ir.loads(ir.dumps(first.spec)), first.spec)
        self.assertEqual(self.path.read_bytes(), sample())
        self.assertEqual(self.path.stat().st_mtime_ns, before.st_mtime_ns)

    def test_compressed_stream_and_exact_boundaries(self):
        expected = ir.content_digest(self.read().spec)
        header, body, _ = sections()
        packed = header + deflate(body)
        self.assertLess(len(packed), len(body) // 4)
        result = self.variant(packed, limits=ImportLimits(
            max_bytes=len(packed), max_expanded=len(body), max_side=7, max_cells=28,
            max_objects=4, max_triggers=1, max_instructions=4, max_selections=1,
            max_disabled=2, max_files=1))
        self.assertEqual(ir.content_digest(result.spec), expected)
        self.assertNotEqual(result.manifest.source_digest, SOURCE)

    def test_grid_axis_and_tile_anchors(self):
        result = self.read()
        grid = result.spec.map
        self.assertEqual((grid.width, grid.height, grid.coordinate_system, grid.terrain_namespace),
                         (7, 4, "xy_top_left_v1", "aoe2de.terrain"))
        self.assertEqual(grid.terrain, ((0, 1, 2, 3, 4, 5, 0), (1, 2, 3, 4, 5, 0, 1),
                                        (2, 3, 4, 5, 0, 1, 2), (3, 4, 5, 0, 1, 2, 3)))
        self.assertEqual(grid.heights, ((1, 4, 0, 3, 6, 2, 5), (2, 5, 1, 4, 0, 3, 6),
                                        (3, 6, 2, 5, 1, 4, 0), (4, 0, 3, 6, 2, 5, 1)))
        self.assertEqual(result.spec.areas, (ir.AreaSpec("trigger.0.condition.1", "rect", (1, 0, 4, 2)),))
        self.assertEqual(result.details.task_tiles, ((0, 0, 5, 2),))
        self.assertEqual(result.details.selected_object_ids, ((0, 0, (91,)),))
        self.assertEqual(result.spec.initial_orders, ())

    def test_unknown_types_garrison_zero_rotation_and_centers(self):
        spec = self.read().spec
        lookup = ir.build_index(spec).by_source_object_id
        self.assertEqual([e.source_object_id for e in spec.entities], [8, 91, 0, 92])
        self.assertTrue(all(e.category == "unclassified" for e in spec.entities))
        self.assertEqual(spec.resources, ())
        self.assertIsNone(lookup(8).owner)
        self.assertEqual(lookup(8).type, ir.TypeRef("aoe2de.unit", 0))
        self.assertEqual(lookup(91).type.value, 64000)
        self.assertEqual(lookup(91).garrisoned_in, lookup(0).ref)
        self.assertEqual((lookup(91).source_state, lookup(91).source_z), (3, 1.5))
        for sid, pos, facing in [(8, (6.5, .5), 0), (91, (1.25, 2.75), 90),
                                 (0, (4., 2.), 315), (92, (5.5, 1.5), 180)]:
            self.assertEqual(lookup(sid).pos, pos)
            self.assertAlmostEqual(lookup(sid).facing, facing, delta=.00001)

    def test_player_mapping(self):
        result = self.read()
        a, b = result.spec.players
        self.assertEqual((a.id, a.control, a.civ, a.pop_cap, a.age, a.team),
                         (1, "human", ir.TypeRef("aoe2de.civ", 2), 75, 1, None))
        self.assertEqual((b.id, b.control, b.civ.value, b.pop_cap, b.age), (2, "ai", 7, 110, 3))
        self.assertEqual(a.stock, ir.ResourceStock(360, 24, 17, 58))
        self.assertEqual(b.stock, ir.ResourceStock(60, 45, 123, 77))
        self.assertEqual(a.disabled_techs, (ir.TypeRef("aoe2de.tech", 41), ir.TypeRef("aoe2de.tech", 0)))
        self.assertEqual(b.disabled_units, (ir.TypeRef("aoe2de.unit", 8), ir.TypeRef("aoe2de.unit", 109)))
        self.assertEqual(result.details.players[1].disabled_buildings, (109,))
        self.assertEqual(result.spec.relations, (ir.RelationSpec(1, 2, "neutral", False),
                                                 ir.RelationSpec(2, 1, "enemy", False)))

    def test_metadata_only_and_no_text_disclosure(self):
        result = self.read()
        self.assertEqual(result.spec.identity.initial_state, "authored_initial")
        self.assertEqual(result.spec.settings, ir.ScenarioSettings("source_other", None))
        self.assertEqual(result.details.victory.tenths_of_year, 125)
        self.assertEqual(result.details.timers_s, ((0, 0, 43),))
        self.assertEqual(result.spec.story, ir.StoryDescriptor(
            "aoe2de.triggers", "2.6", 1, 2, 2, True, "unknown", "metadata_only",
            "b1e88dd77ef4ce9039c3f8801cf943a29c941d1c59cd7a18af2ab60bb40805b9",
            "23c2b3445a90c14d92dba13fef39df94c67933a31d0790e3f375ffc5d6baddc1"))
        self.assertIn(("ai.player.2.content", sha256(b"ai-body-marker").hexdigest()),
                      result.details.dependencies)
        for marker in ("marker", "private-dialogue", "blue-test", "fiction-only", "delta.aoe2scenario"):
            self.assertNotIn(marker, repr(result))
        original = result.spec.story
        altered = self.variant(sample().replace(b"inert-xs-body-marker", b"other-xs-body-marker"))
        self.assertNotEqual(altered.spec.story.dependency_digest, original.dependency_digest)
        self.assertEqual(altered.spec.story.program_digest, original.program_digest)

    def test_no_story_and_script_only(self):
        clean = self.variant(sample(story=False, xs=False, ai=False))
        self.assertIsNone(clean.spec.story)
        self.assertEqual(clean.details.dependencies, ())
        self.assertEqual(clean.spec.identity.initial_state, "authored_initial")
        self.assertTrue(clean.report.blocked_for("playable_initial"))
        xs = self.variant(sample(story=False, ai=False))
        self.assertTrue(xs.spec.story.has_xs)
        self.assertEqual(xs.spec.story.trigger_count, 0)
        self.assertEqual(xs.report.status_for("playable_initial"), "BLOCKED")
        call = self.variant(change("area", 0, "i", 25, xs=False, ai=False))
        self.assertTrue(call.spec.story.has_xs)

    def test_research_effect_is_not_an_initial_technology(self):
        header, body, offsets = sections(xs=False, ai=False)
        changed = bytearray(body)
        struct.pack_into("<i", changed, offsets["task"], 2)
        struct.pack_into("<i", changed, offsets["task"] + 44, 129)
        result = self.variant(encode(header, changed))
        self.assertEqual(result.details.research_effects, ((0, 0, 1, 129),))
        self.assertEqual(result.spec.players[0].techs, ())
        self.assertFalse(result.spec.story.has_xs)
        self.assertIsNone(result.spec.story.dependency_digest)
        self.assertTrue(result.report.blocked_for("playable_initial"))

    def test_conquest_and_invalid_story_anchors(self):
        result = self.variant(change("victory", 32, "I", 1))
        self.assertEqual(result.spec.settings, ir.ScenarioSettings("conquest", None))
        self.assertNotIn("TIME_UNIT", {i.code for i in result.report.issues})
        invalid = self.variant(change("area", 52, "i", 7))
        self.assertEqual(invalid.spec.areas, ())
        self.assertIn("TRIGGER_AREA", {i.code for i in invalid.report.issues})
        self.assertEqual(invalid.report.status_for("playable_initial"), "BLOCKED")

    def test_inactive_owner_and_noncontiguous_slots(self):
        header, body, offsets = sections()
        changed = bytearray(body)
        struct.pack_into("<I", changed, offsets["player1"], 0)
        struct.pack_into("<I", changed, offsets["player2"], 1)
        result = self.variant(encode(header, changed))
        self.assertEqual([(p.id, p.lifecycle) for p in result.spec.players],
                         [(1, "active"), (2, "dormant"), (3, "active")])
        self.assertIn("INACTIVE_OWNER", {i.code for i in result.report.issues})
        self.assertEqual(result.report.status_for("static_import"), "BLOCKED")

    def test_report_scope_and_binding(self):
        result = self.read()
        report = result.report
        self.assertEqual(report.checks, (ir.CompatibilityCheck("parser", "static_import", "SUPPORTED"),))
        self.assertTrue(all(i.component == "parser" for i in report.issues))
        self.assertTrue({"OBJECT_MAPPING", "TIME_UNIT", "OPENING_UNKNOWN", "XS_DEPENDENCY",
                         "STORY_METADATA", "AI_DEPENDENCY"} <= {i.code for i in report.issues})
        self.assertEqual([report.status_for(s) for s in ir.SCOPES], ["NOT_CHECKED", "BLOCKED", "BLOCKED"])
        self.assertFalse(report.training_eligible)
        merged = ir.merge_reports(report, ir.assess_ir(result.spec, manifest_digest=MANIFEST,
                                                       context_id="fixture.de"))
        self.assertEqual(merged.missing_checks("static_import"), ("terrain", "entities", "runtime"))
        for key, val in [("context_id", "other"), ("scenario_digest", SOURCE),
                         ("manifest_digest", None), ("contract_version", "other")]:
            with self.assertRaises(ir.ScenarioCompatibilityError):
                ir.require_same_input(result.header, replace(result.header, **{key: val}))
        with self.assertRaises(ir.ScenarioCompatibilityError):
            ir.merge_reports(report, replace(report, context_id="other"))

    def test_block_ambiguous_static_semantics(self):
        for data, code in [(change("options", 8, "I", 1), "TECH_SET"),
                           (change("copy0", 0, "f", 42), "PLAYER_COPIES"),
                           (change("tile6", 5, "h", 1), "TERRAIN_LAYER"),
                           (change("diplomacy0", 4, "I", 77), "DIPLOMACY")]:
            with self.subTest(code=code):
                result = self.variant(data)
                self.assertIn(code, {i.code for i in result.report.issues})
                self.assertEqual(result.report.status_for("static_import"), "BLOCKED")
                self.assertEqual(result.report.checks[0].status, "BLOCKED")
        self.assertEqual(len(result.spec.relations), 1)

    def assert_copy_blocked(self, data, *codes):
        result = self.variant(data)
        report = result.report
        self.assertEqual(report.checks, (ir.CompatibilityCheck("parser", "static_import", "BLOCKED"),))
        self.assertEqual([report.status_for(s) for s in ir.SCOPES], ["BLOCKED"] * 3)
        self.assertEqual({i.code for i in report.issues if i.status == "BLOCKED"
                          and i.scopes == ir.SCOPES and i.component == "parser"}, set(codes))
        return result

    def test_diplomacy_copies_independent_conflicts(self):
        original = self.read()
        header, body, offsets = sections()
        # Fixed offsets in the original expanded fixture, independent of reader layout.
        for offset, fmt, old, new, code in [
                (19140, "I", 3, 4, "DIPLOMACY_AI_COPIES"),
                (19120, "B", 0, 1, "ALLIED_VICTORY_COPIES"),
                (19125, "B", 1, 3, "DIPLOMACY_COPIES")]:
            with self.subTest(offset=offset):
                self.assertEqual(struct.unpack_from("<" + fmt, body, offset), (old,))
                changed = bytearray(body)
                struct.pack_into("<" + fmt, changed, offset, new)
                result = self.assert_copy_blocked(encode(header, changed), code)
                self.assertEqual(result.spec.relations, original.spec.relations)
                self.assertEqual(result.details.players, original.details.players)
        changed = bytearray(body)
        changed[offsets["interaction0"] + 2] = 3
        struct.pack_into("<I", changed, offsets["system0"] + 8, 4)
        self.assert_copy_blocked(encode(header, changed), "DIPLOMACY_COPIES", "DIPLOMACY_AI_COPIES")

    def test_diplomacy_invalid_values_and_reserved_positions(self):
        for field, delta, fmt, value, code in [
                ("system0", 0, "I", 4, "DIPLOMACY_AI_INVALID"),  # Gaia
                ("system1", 8, "I", 2, "DIPLOMACY_AI_INVALID"),  # self
                ("system0", 8, "I", 1, "DIPLOMACY_AI_INVALID"),  # not self
                ("system1", 4, "I", 0x104, "DIPLOMACY_AI_INVALID"),
                ("interaction0", 0, "B", 0, "DIPLOMACY_INTERACTION_INVALID"),
                ("interaction1", 2, "B", 3, "DIPLOMACY_INTERACTION_INVALID"),
                ("interaction0", 2, "B", 2, "DIPLOMACY_INTERACTION_INVALID"),
                ("allied", 4, "I", 256, "ALLIED_VICTORY_INVALID"),
                ("allied_copy1", 0, "B", 2, "ALLIED_VICTORY_INVALID")]:
            with self.subTest(field=field, delta=delta):
                self.assert_copy_blocked(change(field, delta, fmt, value), code)
        result = self.assert_copy_blocked(change("diplomacy0", 4, "I", 2), "DIPLOMACY")
        self.assertEqual(result.spec.relations, (ir.RelationSpec(2, 1, "enemy", False),))

    def test_allied_victory_main_and_copy(self):
        header, body, offsets = sections()
        changed = bytearray(body)
        changed[offsets["teams"] + 1] = 0  # remove unrelated GAME_OPTIONS trigger
        baseline = self.variant(encode(header, changed))
        self.assertNotIn("GAME_OPTIONS", {i.code for i in baseline.report.issues})
        struct.pack_into("<I", changed, offsets["allied"] + 4, 1)
        result = self.assert_copy_blocked(encode(header, changed), "ALLIED_VICTORY_COPIES")
        self.assertEqual(result.details.players[1].allied_victory, 1)
        changed[offsets["allied_copy1"]] = 1
        result = self.variant(encode(header, changed))
        self.assertEqual(result.report.checks[0].status, "SUPPORTED")
        self.assertTrue(any(i.code == "GAME_OPTIONS" and i.scopes == ir.SCOPES[1:]
                            for i in result.report.issues))
        struct.pack_into("<I", changed, offsets["allied"] + 4, 2)
        changed[offsets["allied_copy1"]] = 2
        self.assert_copy_blocked(encode(header, changed), "ALLIED_VICTORY_INVALID")

    def test_sparse_diplomacy_copies_use_source_slots(self):
        header, body, offsets = sections()
        changed = bytearray(body)
        # Move player 2's object to slot 8, leaving only 1 and 8 in the IR.
        struct.pack_into("<I", changed, offsets["player1"], 0)
        struct.pack_into("<I", changed, offsets["player7"], 1)
        p2, empty, end = offsets["p2"], offsets["empty_slots"], offsets["triggers"]
        changed[p2:end] = body[empty:end] + body[p2:empty]
        struct.pack_into("<I", changed, offsets["diplomacy7"], 0)
        changed[offsets["interaction7"] + 1] = 0
        struct.pack_into("<I", changed, offsets["system7"] + 4, 2)
        result = self.variant(encode(header, changed))
        self.assertEqual(result.report.checks[0].status, "SUPPORTED")
        self.assertEqual(result.spec.relations, (ir.RelationSpec(1, 8, "enemy", False),
                                                 ir.RelationSpec(8, 1, "ally", False)))
        changed[offsets["allied_copy7"]] = 1
        self.assert_copy_blocked(encode(header, changed), "ALLIED_VICTORY_COPIES")
        struct.pack_into("<I", changed, offsets["allied"] + 7 * 4, 1)
        self.assertEqual(self.variant(encode(header, changed)).report.checks[0].status, "SUPPORTED")
        struct.pack_into("<I", changed, offsets["system0"] + 32, 2)
        self.assert_copy_blocked(encode(header, changed), "DIPLOMACY_AI_COPIES")

    def test_short_interaction_row_keeps_ai_aligned(self):
        header, body, offsets = sections()
        changed = bytearray(body)
        start = offsets["interaction0"]
        struct.pack_into("<H", changed, start - 2, 2)
        del changed[start + 2:start + 9]
        self.assert_copy_blocked(encode(header, changed), "DIPLOMACY_COPIES")
        self.refused("COUNT_LIMIT", change("interaction0", -2, "H", 10))

    def test_before_any_file_access(self):
        # Neither the file name nor its content can supply authorization.
        class Forbidden:
            def __fspath__(self):
                raise AssertionError("looked at the path")

        self.path = Forbidden()
        for params in [dict(access=None), dict(access=replace(ACCESS, allow_read=1)),
                       dict(access=replace(ACCESS, allow_read=False)), dict(authorization=None),
                       dict(authorization=replace(GRANT, evidence_id="other")),
                       dict(authorization=replace(GRANT, local_simulation=1)),
                       dict(source_kind="unknown"), dict(rights=replace(RIGHTS, basis="unknown")),
                       dict(rights=replace(RIGHTS, evidence_id="other")), dict(context_id="")]:
            with self.subTest(params=params), self.assertRaises(ScenarioImportError):
                self.read(**params)

    def test_source_digest_before_parsing(self):
        self.path.write_bytes(b"not even a header")
        decide = Mock()
        with self.assertRaisesRegex(ScenarioImportError, "SOURCE_MISMATCH"):
            self.read(authorization=decide)
        decide.assert_not_called()

    def test_reject_container_extension_before_open(self):
        self.path = self.path.with_suffix(".aoe2campaign")
        with patch("builtins.open", side_effect=AssertionError), self.assertRaisesRegex(
                ScenarioImportError, "FILE_TYPE"):
            self.read()

    def test_host_decision_after_conversion(self):
        decide = Mock(return_value=GRANT)
        result = self.read(authorization=decide)
        decide.assert_called_once_with(result.manifest)
        with self.assertRaisesRegex(ScenarioImportError, "IDENTITY_MISMATCH"):
            self.read(authorization=replace(GRANT, scenario_digest="0" * 64))
        for bad in [None, replace(GRANT, source_digest="1" * 64), replace(GRANT, evidence_id="bad")]:
            with self.assertRaisesRegex(ScenarioImportError, "AUTHORIZATION"):
                self.read(authorization=Mock(return_value=bad))

    def test_reject_versions_and_lengths(self):
        raw = sample()
        for data, code in [
                (b"1.55" + raw[4:], "VERSION"), (change("data", 4, "f", 1.45), "DATA_VERSION"),
                (change("triggers", 0, "d", 3), "TRIGGER_VERSION"),
                (raw[:4] + b"\xff" * 4 + raw[8:], "HEADER_LENGTH"),
                (raw[:16] + b"\xff" * 4 + raw[20:], "STRING_LENGTH"),
                (change("name", 0, "h", -1), "STRING_LENGTH"),
                (change("ai_files", 4, "i", 2**30), "STRING_LENGTH"),
                (change("task", 4, "i", 51), "EFFECT_LAYOUT"),
                (change("area", 4, "i", 23), "CONDITION_LAYOUT"),
                (change("image", 4, "I", 1), "BITMAP_UNSUPPORTED"),
                (change("trigger_count", 0, "I", 0), "LAYOUT")]:
            with self.subTest(code=code):
                self.refused(code, data)

    def test_truncated_or_trailing(self):
        header, body, offsets = sections()
        for n in (0, 3, 6, 23, len(header), len(sample()) - 1):
            self.refused("TRUNCATED", sample()[:n])
        for key in ("name", "dimensions", "fort", "task", "area", "ai_files"):
            self.refused("TRUNCATED", encode(header, body[:offsets[key] + 1]))
        self.refused("TRAILING_BYTES", sample() + deflate(b"second stream"))
        self.refused("TRAILING_BYTES", encode(header, body + b"unused"))
        self.refused("DEFLATE", header + b"\x07")

    def test_limits_before_expansion_allocation_and_iteration(self):
        header, body, _ = sections()
        self.refused("EXPANSION_LIMIT", header + deflate(bytes(1 << 20)),
                     limits=ImportLimits(max_expanded=len(body)))
        for key, value, code in [("max_bytes", 1024, "SOURCE_LIMIT"), ("max_cells", 27, "MAP_LIMIT"),
                                 ("max_side", 6, "MAP_LIMIT"), ("max_disabled", 1, "COUNT_LIMIT"),
                                 ("max_objects", 3, "COUNT_LIMIT"), ("max_instructions", 3, "COUNT_LIMIT"),
                                 ("max_string", 8, "STRING_LENGTH")]:
            with self.subTest(limit=key):
                self.refused(code, sample(), limits=ImportLimits(**{key: value}))
        for value in (-1, True, 2**35):
            with self.assertRaises(ValueError):
                ImportLimits(max_bytes=value)

    def test_malicious_counts(self):
        for field, offset in [("p1", 0), ("effects", 0), ("task", 24), ("conditions", 0),
                              ("tech", 0), ("ai_files", 0)]:
            self.refused("COUNT_LIMIT", change(field, offset, "i", 2**31 - 1))
        self.refused("COUNT_LIMIT", change("conditions", 0, "i", -1))
        self.refused("COUNT_LIMIT", change("task", 24, "i", -2))
        self.refused("MAP_LIMIT", change("dimensions", 4, "i", -1))
        self.refused("MAP_LIMIT", change("dimensions", 0, "i", 2**31 - 1))

    def test_invalid_objects_rechecked_in_ir(self):
        self.refused("NONFINITE", change("fort", 19, "f", float("nan")))
        self.refused("IR_POSITION_BOUNDS", change("rider", 0, "f", 7))
        self.refused("IR_REF_NOT_FOUND", change("rider", 25, "i", 7))
        self.refused("IR_GARRISON_CYCLE", change("fort", 25, "i", 91))
        with self.assertRaises(ScenarioImportError) as cm:
            self.variant(change("gaia", 16, "i", 0))
        self.assertEqual({i.code for i in cm.exception.report.issues},
                         {"IR_ID_DUPLICATE", "IR_SOURCE_ID_DUPLICATE"})

    def test_ir_independent_without_importer_or_third_party(self):
        code = """
import sys
sys.modules['AoE2ScenarioParser'] = None
sys.modules['tools.scenario_import'] = None
import tools.scenario_ir as ir
from pathlib import Path
spec = ir.loads(Path('tests/fixtures/scenario_ir/valid/13_source_id_zero.json').read_bytes())
assert ir.build_index(spec).by_source_object_id(0).source_object_id == 0
assert ir.loads(ir.dumps(spec)) == spec
"""
        subprocess.run([sys.executable, "-B", "-E", "-S", "-X", "utf8", "-c", code],
                       cwd=Path(__file__).resolve().parents[1], check=True)
