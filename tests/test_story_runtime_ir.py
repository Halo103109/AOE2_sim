"""Test-only scenario adapter. No IR import is needed by sim.story."""
from dataclasses import dataclass, replace
import json
from pathlib import Path
import unittest

from sim.story import (PROGRAM_SCHEMA, Binding, ConditionSpec, EffectSpec, StoryRuntime,
                       StorySpec, Target, TriggerSpec, load_program)
import tools.scenario_ir as ir

ROOT = Path(__file__).parent / "fixtures"
DYNAMIC = ("dynamic_story",)


@dataclass(frozen=True)
class StoryArtifact:
    header: ir.ArtifactHeader
    report: ir.CompatibilityReport
    story_program: StorySpec | None
    binding: Binding | None


def adapt(scene, program=None, *, manifest=None, context_id="fixture.context.v1", headers=()):
    """Bind original fixtures only. A usable program still needs facts and world verification."""
    scene = ir.require_valid(scene)
    digest = ir.scenario_digest(scene)
    source = ir.manifest_digest(manifest) if manifest is not None else None
    if manifest is not None and manifest.scenario_digest != digest:
        raise ir.ScenarioCompatibilityError("different manifest scenario_digest")
    header = ir.ArtifactHeader(ir.ARTIFACT_SCHEMA, "story", digest, source, "fixture.story", "1",
                               ir.SCHEMA, context_id)
    ir.require_same_input(header, *headers)
    issues = []

    def note(code, path, message, status="NOT_CHECKED", scopes=DYNAMIC):
        issues.append(ir.CompatibilityIssue("story", code, path, status, scopes, message))

    descriptor = scene.story
    if descriptor is None:
        note("NO_DESCRIPTOR", "/story", "No story binding supplied")
    else:
        if descriptor.program_state != "available":
            status = "NOT_CHECKED" if descriptor.program_state == "metadata_only" else "UNSUPPORTED"
            note("PROGRAM_INCOMPLETE", "/story/program_state", "No complete program", status)
        elif descriptor.format != PROGRAM_SCHEMA or descriptor.format_version != "1":
            note("UNKNOWN_FORMAT", "/story/format", "Only sim.story.v1 version 1", "UNSUPPORTED")
        if descriptor.has_xs:
            note("XS_UNSUPPORTED", "/story/has_xs", "XS is outside this interpreter", "UNSUPPORTED")
        if descriptor.dependency_digest is not None:
            note("DEPENDENCY_UNCHECKED", "/story/dependency_digest", "External dependency")
        if program is None:
            note("PROGRAM_MISSING", "/story", "No program supplied")
        elif descriptor.program_digest is not None and descriptor.program_digest != program.program_digest:
            note("DIGEST_MISMATCH", "/story/program_digest", "Different program", "BLOCKED")

    world = False
    if program is not None:
        index = ir.build_index(scene)
        conditions = effects = 0
        for path, instruction in program.instructions():
            if isinstance(instruction, ConditionSpec):
                conditions += 1
            else:
                effects += 1
            if instruction.op not in ("signal", "in_area"):
                continue
            world = True
            target, = instruction.args
            for field, lookup in (("ref", index.entity), ("area", index.area), ("seat", index.player)):
                location = path + "/args/0/" + field
                try:
                    obj = lookup(getattr(target, field))
                except ir.ScenarioReferenceError as exc:
                    note(exc.code, location, "Invalid static reference", "BLOCKED")
                else:
                    if field == "ref" and obj.category == "unclassified":
                        note("MAPPING_REQUIRED", location, "Unclassified entity")
        if descriptor and descriptor.format == PROGRAM_SCHEMA:
            if (len(program.triggers), conditions, effects) != (
                    descriptor.trigger_count, descriptor.condition_count, descriptor.effect_count):
                note("COUNT_MISMATCH", "/story", "Inconsistent program counts", "BLOCKED")

    binding = None
    if not issues:
        binding = Binding(digest, program.program_digest, source, ir.SCHEMA, context_id)
    if world:
        note("WORLD_UNVERIFIED", "/story", "Real facts and effects have not been checked")
    if descriptor and descriptor.affects_initial_state != "no":
        note("OPENING_UNVERIFIED", "/story/affects_initial_state", "Opening not checked",
             scopes=("playable_initial", "dynamic_story"))
    # This adapter checks static references and identity. It never certifies a playthrough.
    checks = (ir.CompatibilityCheck("story", "dynamic_story", "NOT_CHECKED"),)
    report = ir.CompatibilityReport(ir.REPORT_SCHEMA, digest, source, context_id, checks, tuple(issues))
    return StoryArtifact(header, report, program if binding else None, binding)


def scene(number):
    path, = (ROOT / "scenario_ir/valid").glob(f"{number:02}_*.json")
    return ir.loads(path.read_bytes())


def with_program(base, program, counts=(1, 1, 1)):
    """New synthetic scenario identity with an authored descriptor, never the original script."""
    desc = ir.StoryDescriptor(PROGRAM_SCHEMA, "1", *counts, False, "no", "available",
                              program.program_digest, None)
    return ir.require_valid(replace(base, story=desc))


ENTRY = Target("unit.blue", "area.reinforcement_entry", 3)


def signal_program(target=ENTRY):
    return StorySpec((), (TriggerSpec("probe", 0, 0, ConditionSpec("in_area", (target,)),
                                      (EffectSpec("signal", (target,)),)),))


class StoryIR(unittest.TestCase):
    def test_unmodified_f07_f08_f09_preserve_gaps(self):
        for number, expected in ((7, {"PROGRAM_INCOMPLETE"}), (8, {"PROGRAM_INCOMPLETE",
                                  "XS_UNSUPPORTED", "OPENING_NOT_VERIFIED", "XS_DEPENDENCY_UNKNOWN"}),
                                 (9, {"NO_DESCRIPTOR", "ENTITY_MAPPING_REQUIRED"})):
            original = scene(number)
            result = adapt(original)
            self.assertEqual(result.header.component, "story")
            self.assertEqual(result.header.scenario_digest, ir.scenario_digest(original))
            self.assertIsNone(result.binding)
            self.assertIsNone(result.story_program)
            self.assertEqual({c.component for c in result.report.checks}, {"story"})
            combined = ir.merge_reports(ir.assess_ir(original, context_id=result.header.context_id),
                                        result.report)
            self.assertTrue(expected <= {i.code for i in combined.issues})
            self.assertFalse(combined.training_eligible)
            for scope in ir.SCOPES:
                self.assertTrue(combined.blocked_for(scope))
            if number == 8:
                self.assertEqual(combined.status_for("dynamic_story"), "UNSUPPORTED")
                self.assertEqual(combined.status_for("playable_initial"), "NOT_CHECKED")
        self.assertIsNone(adapt(scene(7), signal_program()).binding)

    def test_native_f07_variant_binds_both_digests_without_world_claims(self):
        original = scene(7)
        index = ir.build_index(original)
        self.assertEqual(index.entity(ENTRY.ref).owner, 1)
        self.assertEqual(index.player(ENTRY.seat).lifecycle, "dormant")
        self.assertEqual(index.area(ENTRY.area).bounds, (0, 0, 1, 4))
        program = signal_program()
        variant = with_program(original, program)
        result = adapt(variant, program)
        self.assertEqual(result.binding.program_digest, variant.story.program_digest)
        self.assertEqual(result.binding.scenario_digest, ir.scenario_digest(variant))
        self.assertNotEqual(result.binding.scenario_digest, ir.scenario_digest(original))
        self.assertEqual({i.code for i in result.report.issues}, {"WORLD_UNVERIFIED"})
        self.assertEqual(result.report.status_for("dynamic_story"), "NOT_CHECKED")

        class Fake:
            def in_area(self, tick, target):
                return tick == 1 and target == ENTRY

        engine = StoryRuntime(result.story_program, result.binding)
        first = engine.step(engine.initial(), 0, Fake())
        self.assertEqual(first.intents, ())
        signal, = engine.step(first.state, 1, Fake()).intents
        self.assertEqual((signal.target, signal.binding), (ENTRY, result.binding))
        self.assertEqual(original, scene(7))

    def test_missing_and_wrong_kind_targets_in_conditions_and_effects(self):
        for key, value, code in (("ref", "absent", "IR_REF_NOT_FOUND"),
                                 ("ref", "area.center", "IR_REF_KIND_MISMATCH"),
                                 ("area", "missing", "IR_REF_NOT_FOUND"),
                                 ("area", "unit.blue", "IR_REF_KIND_MISMATCH"),
                                 ("seat", 4, "IR_REF_NOT_FOUND")):
            with self.subTest(key=key, value=value):
                program = signal_program(replace(ENTRY, **{key: value}))
                result = adapt(with_program(scene(7), program), program)
                self.assertIsNone(result.binding)
                self.assertEqual(result.report.status_for("dynamic_story"), "BLOCKED")
                self.assertEqual({i.path for i in result.report.issues if i.code == code},
                                 {f"/triggers/0/{p}/args/0/{key}" for p in ("condition", "effects/0")})

    def test_f09_unclassified_ref_never_becomes_verified(self):
        original = scene(9)
        external = ir.build_index(original).by_source_object_id(901)
        self.assertEqual((external.ref, external.category), ("object.external.1", "unclassified"))
        program = signal_program(Target(external.ref, "area.center", 1))
        result = adapt(with_program(original, program), program)
        self.assertIsNone(result.binding)
        self.assertIn("MAPPING_REQUIRED", {i.code for i in result.report.issues})
        self.assertTrue(result.report.blocked_for("dynamic_story"))

    def test_invalid_descriptor_and_supplied_program(self):
        program = signal_program()
        base = with_program(scene(7), program)
        for changes, code in (({"program_digest": "a"*64}, "DIGEST_MISMATCH"),
                              ({"effect_count": 2}, "COUNT_MISMATCH"),
                              ({"format_version": "future"}, "UNKNOWN_FORMAT"),
                              ({"format": "aoe2de.triggers"}, "UNKNOWN_FORMAT"),
                              ({"program_state": "partial"}, "PROGRAM_INCOMPLETE"),
                              ({"dependency_digest": "b"*64}, "DEPENDENCY_UNCHECKED"),
                              ({"has_xs": True}, "XS_UNSUPPORTED")):
            variant = replace(base, story=replace(base.story, **changes))
            result = adapt(variant, program)
            self.assertIsNone(result.binding)
            self.assertIn(code, {i.code for i in result.report.issues})
        self.assertIsNone(adapt(base).binding)
        opening = replace(base, story=replace(base.story, affects_initial_state="yes"))
        self.assertIn("OPENING_UNVERIFIED", {i.code for i in adapt(opening, program).report.issues})

    def test_manifest_contract_and_context_must_match(self):
        program = load_program((ROOT / "story_runtime/counter.json").read_bytes())
        variant = with_program(scene(7), program, counts=(3, 3, 5))
        digest = ir.scenario_digest(variant)
        template = ROOT / "scenario_ir/provenance/manifest.json"
        manifest = ir.manifest_from_dict(json.loads(template.read_bytes()))
        with self.assertRaisesRegex(ir.ScenarioCompatibilityError, "scenario_digest"):
            adapt(variant, program, manifest=manifest)
        manifest = replace(manifest, source_digest=digest, scenario_digest=digest)
        source = ir.manifest_digest(manifest)
        expected = ir.ArtifactHeader(ir.ARTIFACT_SCHEMA, "parser", digest, source,
                                     "fixture", "1", ir.SCHEMA, "test.v1")
        result = adapt(variant, program, manifest=manifest, context_id="test.v1", headers=(expected,))
        self.assertEqual(result.binding, Binding(digest, program.program_digest, source,
                                                 ir.SCHEMA, "test.v1"))
        self.assertEqual(result.report.manifest_digest, source)
        self.assertEqual(result.report.context_id, "test.v1")
        self.assertTrue(result.report.blocked_for("playable_initial"))
        for key, value in (("scenario_digest", "a"*64), ("manifest_digest", None),
                           ("contract_version", "other"), ("context_id", "other")):
            with self.subTest(key=key), self.assertRaisesRegex(ir.ScenarioCompatibilityError, key):
                adapt(variant, program, manifest=manifest, context_id="test.v1",
                      headers=(replace(expected, **{key: value}),))

    def test_other_components_evidence_cannot_hide_prior_issues(self):
        variant = with_program(scene(7), signal_program())
        result = adapt(variant, signal_program())
        prior = ir.CompatibilityReport(
            ir.REPORT_SCHEMA, result.header.scenario_digest, None, result.header.context_id, (),
            (ir.CompatibilityIssue("story", "PRIOR_APPROX", "/story", "APPROXIMATED",
                                   DYNAMIC, "Earlier approximation"),))
        combined = ir.merge_reports(prior, result.report)
        self.assertEqual({i.status for i in combined.issues}, {"NOT_CHECKED", "APPROXIMATED"})
        self.assertEqual(combined.status_for("dynamic_story"), "NOT_CHECKED")
