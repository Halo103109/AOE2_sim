"""V0-01 Rev.2. N numbers refer to acceptance cases."""
import unittest

import tools.scenario_ir as ir

if __package__:
    from .test_scenario_ir_contract import ROOT, data, scene
else:
    from test_scenario_ir_contract import ROOT, data, scene

from dataclasses import replace
import json


def header(part, spec, manifest_digest=None):
    return ir.ArtifactHeader(ir.ARTIFACT_SCHEMA, part, ir.scenario_digest(spec), manifest_digest,
                             "demo." + part, "1", ir.SCHEMA, "fixture.context.v1")


class Consumers(unittest.TestCase):
    def test_a_source_parser(self):
        s = ir.from_dict(data(9))
        obj = ir.build_index(s).by_source_object_id(901)
        self.assertEqual((obj.category, obj.type.value, obj.pos), ("unclassified", 900001, (2.5, 2.5)))
        m = ir.manifest_from_dict(json.loads((ROOT / "provenance/manifest.json").read_text()))
        m = replace(m, source_digest=ir.scenario_digest(s), scenario_digest=ir.scenario_digest(s))
        self.assertEqual(header("parser", s, ir.manifest_digest(m)).manifest_digest, ir.manifest_digest(m))
        self.assertEqual(scene(8).story.program_state, "metadata_only")

    def test_b_geometry(self):
        s = scene(2)
        t, h = s.map.terrain, s.map.heights
        self.assertEqual((len(t), len(t[0])), (5, 7))
        self.assertEqual((t[0][1], t[2][3], t[4][0], t[4][6]), ("#", "=", "~", "."))
        self.assertEqual((h[0][6], h[4][0]), (6, 4))
        self.assertEqual(s.initial_orders[0].point, (3.25, 2.75))
        self.assertEqual(scene(11).resources[0].pos, (2.5, 0.5))
        self.assertEqual([x.pos for x in scene(12).entities],
                         [(1.25, 2.75), (2.5, 2.5), (5., 3.), (8.5, 4.5)])
        self.assertEqual(header("terrain", s).component, "terrain")

    def test_c_entity_plan(self):
        s = scene(4)
        self.assertEqual(ir.build_index(s).resource(s.initial_orders[0].target.ref).amount, 90)
        ix = ir.build_index(scene(6))
        self.assertEqual(ix.entity(ix.entity("unit.red").garrisoned_in).category, "building")
        self.assertIsNone(ix.entity("neutral").owner)
        s = scene(11)
        self.assertEqual([r.creation for r in s.resources], ["standalone", "generated_by_entity"])
        self.assertEqual(ir.build_index(s).entity(s.resources[1].generated_by).category, "building")
        s = scene(9)
        obj = ir.build_index(s).by_source_object_id(901)
        plan = ir.ResourceSpec(obj.ref, obj.source_object_id, "wood", obj.pos, 100,
                               "land", True, obj.type, "standalone", None)
        self.assertEqual((plan.ref, plan.source_object_id), ("object.external.1", 901))
        self.assertEqual(ir.build_index(s).entity(plan.ref).category, "unclassified")
        self.assertEqual(s, scene(9))

    def test_d_story_references(self):
        s = scene(7)
        ix = ir.build_index(s)
        self.assertEqual(ix.entity("unit.blue").owner, 1)
        self.assertEqual(ix.player(3).lifecycle, "dormant")
        self.assertEqual(ix.area("area.reinforcement_entry").bounds, (0, 0, 1, 4))
        self.assertEqual(ir.build_index(scene(9)).by_source_object_id(901).ref, "object.external.1")
        s = scene(8)
        self.assertIsNone(s.story.program_digest)
        s = replace(s, story=replace(s.story, program_state="available", program_digest="a"*64))
        binding = (header("story", s).scenario_digest, s.story.program_digest)
        self.assertEqual(binding, (ir.scenario_digest(s), "a"*64))

    def test_four_headers(self):
        heads = tuple(header(k, scene()) for k in ("parser", "terrain", "entities", "story"))
        ir.require_same_input(*heads)
        for index in range(4):
            for k, value in (("scenario_digest", "a"*64), ("manifest_digest", "b"*64),
                             ("contract_version", "future"), ("context_id", "other")):
                changed = list(heads)
                changed[index] = replace(heads[index], **{k:value})
                with self.assertRaisesRegex(ir.ScenarioCompatibilityError, k):
                    ir.require_same_input(*changed)
