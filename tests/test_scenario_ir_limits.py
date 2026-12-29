"""V0-01 Rev.2. N numbers refer to acceptance cases."""
import unittest

import tools.scenario_ir as ir

if __package__:
    from .test_scenario_ir_contract import ROOT, data, scene
else:
    from test_scenario_ir_contract import ROOT, data, scene

class LimitTests(unittest.TestCase):
    def test_n52_n55_budget_boundaries(self):
        for n, key, exact in [(1, "max_bytes", 1540), (1, "max_cells", 24),
                              (1, "max_entities", 2), (1, "max_players", 2),
                              (11, "max_resources", 2), (3, "max_relations", 5),
                              (7, "max_areas", 2), (11, "max_total_objects", 5)]:
            limits = ir.IRLimits(**{key: exact})
            raw = ir.dumps(scene(n))
            self.assertEqual(ir.loads(raw, limits=limits), scene(n))
            lower = ir.IRLimits(**{key: exact-1})
            for func, val in [(ir.loads, raw), (ir.from_dict, data(n))]:
                with self.assertRaises(ir.ScenarioValidationError) as e:
                    func(val, limits=lower)
                self.assertEqual(e.exception.report.issues[0].code, "IR_LIMIT_EXCEEDED")
                self.assertTrue(e.exception.report.truncated)
        d = data()
        d["initial_orders"] *= 2
        self.assertFalse(ir.validate(d, limits=ir.IRLimits(max_orders=1)).ok)

    def test_n56_n57_nesting(self):
        with self.assertRaises(ir.ScenarioValidationError) as err:
            ir.loads("["*5000 + "]"*5000)
        self.assertTrue(err.exception.report.truncated)
        d = data()
        d["players"].append(d)
        self.assertFalse(ir.validate(d).ok)
        a = []
        a.append(a)
        self.assertFalse(ir.validate(dict(data(), areas=a)).ok)
        self.assertFalse(ir.validate(data(), limits=ir.IRLimits(max_depth=3)).ok)
        r = ir.validate({}, limits=ir.IRLimits(max_issues=2))
        self.assertEqual(len(r.issues), 2)
        self.assertTrue(r.truncated)
        self.assertFalse(r.ok)
        with self.assertRaises(ValueError):
            ir.IRLimits(max_bytes=True)
