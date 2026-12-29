"""V0-01 Rev.2. N numbers refer to acceptance cases."""
import unittest

import tools.scenario_ir as ir

if __package__:
    from .test_scenario_ir_contract import ROOT, data, scene
else:
    from test_scenario_ir_contract import ROOT, data, scene

from dataclasses import replace
from itertools import permutations


class Reports(unittest.TestCase):
    def setUp(self):
        self.empty = ir.CompatibilityReport(ir.REPORT_SCHEMA, ir.scenario_digest(scene()), None,
                                            "fixture.ctx", (), ())

    def test_n58_n61_fail_closed(self):
        for scope, components in ir.REQUIRED.items():
            self.assertEqual(self.empty.status_for(scope), "NOT_CHECKED")
            self.assertTrue(self.empty.blocked_for(scope))
            rows = tuple(ir.CompatibilityCheck(k, scope, "SUPPORTED") for k in components)
            for n in range(2**len(rows)):
                r = replace(self.empty, checks=tuple(c for i,c in enumerate(rows) if n & (1<<i)))
                self.assertEqual(r.is_fully_supported(scope), n == 2**len(rows)-1)
                self.assertFalse(r.training_eligible)
        for change in (dict(context_id="other"), dict(scenario_digest="0"*64),
                       dict(manifest_digest="1"*64)):
            with self.assertRaises(ir.ScenarioCompatibilityError):
                ir.merge_reports(self.empty, replace(self.empty, **change))
        with self.assertRaises(TypeError):
            ir.merge_reports()

    def test_conservative_merge(self):
        scope = "static_import"
        ready = replace(self.empty, checks=tuple(ir.CompatibilityCheck(c, scope, "SUPPORTED")
                                                  for c in ir.REQUIRED[scope]))
        def problem(status):
            return replace(self.empty, issues=(ir.CompatibilityIssue(
                "entities", "X", "/entities/0", status, (scope,), "test"),))
        a, u, b = (problem(k) for k in ("APPROXIMATED", "UNSUPPORTED", "BLOCKED"))
        self.assertEqual(ir.merge_reports(ready,a).status_for(scope), "APPROXIMATED")
        self.assertFalse(ir.merge_reports(ready,a).blocked_for(scope))
        self.assertEqual(ir.merge_reports(a,u).status_for(scope), "UNSUPPORTED")
        self.assertEqual(ir.merge_reports(a,ready,problem("NOT_CHECKED")).status_for(scope), "NOT_CHECKED")
        expected = ir.merge_reports(ready,a,u,b)
        for combo in permutations((ready,a,u,b)):
            self.assertEqual(ir.merge_reports(*combo), expected)
        self.assertEqual(ir.merge_reports(expected, expected), expected)
        self.assertEqual(expected.status_for(scope), "BLOCKED")
        self.assertTrue(ready.is_fully_supported(scope))

    def test_n62_n63_no_self_certification(self):
        for n in (7, 8, 9, 14):
            r = ir.assess_ir(scene(n), context_id="test")
            self.assertFalse(r.is_fully_supported("dynamic_story"))
            self.assertTrue(r.issues)
        self.assertEqual(ir.assess_ir(scene(14), context_id="test").status_for("dynamic_story"),
                         "UNSUPPORTED")
        d = data(8)
        d["identity"]["initial_state"] = "playable_initial"
        r = ir.assess_ir(ir.from_dict(d), context_id="test")
        self.assertIn("opening", r.missing_checks("playable_initial"))
        d["story"]["program_state"] = "available"
        self.assertFalse(ir.validate(d).ok)
        d["story"]["program_digest"] = "3"*64
        self.assertTrue(ir.validate(d).ok)
        self.assertTrue(ir.assess_ir(ir.from_dict(d), context_id="test").blocked_for("dynamic_story"))
