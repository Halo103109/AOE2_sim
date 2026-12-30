"""V0-01 Rev.2. N numbers refer to acceptance cases."""
import unittest

import tools.scenario_ir as ir

if __package__:
    from .test_scenario_ir_contract import ROOT, data, scene
else:
    from test_scenario_ir_contract import ROOT, data, scene

from dataclasses import replace
from itertools import product
import json


class Provenance(unittest.TestCase):
    def setUp(self):
        self.spec = scene()
        d = json.loads((ROOT / "provenance/manifest.json").read_text(encoding="utf8"))
        self.m = ir.manifest_from_dict(d)
        self.assertEqual(ir.manifest_to_dict(self.m), d)
        self.a = ir.ImportAuthorization(self.m.rights.evidence_id, self.m.source_digest,
                                        self.m.scenario_digest, True, True, False)

    def assess(self, **kwargs):
        args = dict(spec=self.spec, manifest=self.m, observed_source_digest=self.m.source_digest,
                    authorization=self.a)
        args.update(kwargs)
        return ir.assess_source(**args)

    def test_n46_n51_identity(self):
        with self.assertRaises(ir.ScenarioValidationError):
            ir.manifest_from_dict(dict(ir.manifest_to_dict(self.m), source_digest="F"*64))
        for args in [dict(authorization=None), dict(authorization=self.m.rights),
                     dict(manifest=replace(self.m, source_kind="unknown")),
                     dict(observed_source_digest="a"*64),
                     dict(authorization=replace(self.a, evidence_id="wrong")),
                     dict(authorization=replace(self.a, source_digest="a"*64)),
                     dict(authorization=replace(self.a, scenario_digest="a"*64)),
                     dict(spec=scene(2))]:
            decision = self.assess(**args)
            self.assertTrue(decision.reasons)
            self.assertFalse(decision.local_simulation or decision.redistribution
                             or decision.content_training_permission)
        self.assertTrue(self.assess().local_simulation)
        self.assertNotEqual(ir.manifest_digest(self.m), ir.manifest_digest(replace(self.m, parser_version="2")))

    def test_n64_intersection_never_grants_training_admission(self):
        keys = ("local_simulation", "redistribution", "training")
        for bits in product((True, False), repeat=6):
            claim, host = bits[:3], bits[3:]
            rights = replace(self.m.rights, **dict(zip(keys, claim)))
            d = self.assess(manifest=replace(self.m, rights=rights),
                            authorization=replace(self.a, **dict(zip(keys, host))))
            self.assertEqual((d.local_simulation, d.redistribution, d.content_training_permission),
                             tuple(c and h for c, h in zip(claim, host)))
            self.assertEqual(bool(d.reasons), claim != host)
            self.assertFalse(d.training_eligible)
