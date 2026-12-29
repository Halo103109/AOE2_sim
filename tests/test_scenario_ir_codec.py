"""V0-01 Rev.2. N numbers refer to acceptance cases."""
import unittest

import tools.scenario_ir as ir

if __package__:
    from .test_scenario_ir_contract import ROOT, data, scene
else:
    from test_scenario_ir_contract import ROOT, data, scene

import os
import subprocess
import sys


class Codec(unittest.TestCase):
    def test_n04_n09_json(self):
        for raw, code in (
                ((ROOT / "invalid/duplicate_field.json").read_bytes(), "IR_JSON_DUPLICATE_KEY"),
                (b"\xff", "IR_ENCODING_INVALID"), ('"\\ud800"', "IR_ENCODING_INVALID"),
                ('{"\\ud800": 0}', "IR_ENCODING_INVALID"),
                ("NaN", "IR_NUMBER_NONFINITE"), ("Infinity", "IR_NUMBER_NONFINITE"),
                ("-Infinity", "IR_NUMBER_NONFINITE"), ("1e1000", "IR_NUMBER_NONFINITE"),
                ("file.json", "IR_JSON_INVALID")):
            with self.assertRaises(ir.ScenarioValidationError) as error:
                ir.loads(raw)
            self.assertEqual(error.exception.report.issues[0].code, code)
        for number in (float("nan"), float("inf"), -float("inf"), 10**400):
            d = data()
            d["entities"][0]["hp"] = number
            self.assertFalse(ir.validate(d).ok)

    def test_f01_and_field_order(self):
        self.assertEqual(len(ir.dumps(scene())), 1540)
        self.assertEqual(ir.scenario_digest(scene()),
                         "8426ab5bbd962a5d8fe257cc41765fe1409eb1b9014f910e5355c2a0def06f68")
        self.assertEqual(ir.content_digest(scene()),
                         "268ca293ee34c063a2df42ec6ea8da3468316afa6c241083780a7bca55682bae")
        self.assertEqual(ir.from_dict(dict(reversed(tuple(data().items())))), scene())
        d = data()
        d["entities"][0]["pos"] = [1, -0.0]
        self.assertEqual(ir.to_dict(ir.from_dict(d))["entities"][0]["pos"], [1.0, 0.0])
        self.assertNotIn(b"-0.0", ir.dumps(ir.from_dict(d)))

    def test_cross_process(self):
        code = """
from pathlib import Path
import tools.scenario_ir as ir
s=ir.loads(next(Path('tests/fixtures/scenario_ir/valid').glob('01_*')).read_bytes())
print(ir.dumps(s), ir.scenario_digest(s), ir.content_digest(s))
print(ir.build_index(s).entity('unit.blue'))
print(ir.validate({k:0 for k in {'a','c','b'}}))
r=ir.assess_ir(s,context_id='ctx')
t=ir.CompatibilityReport(r.schema, r.scenario_digest, None, 'ctx',
    tuple(ir.CompatibilityCheck(k,'static_import','SUPPORTED') for k in {'entities','terrain'}), ())
print(ir.merge_reports(r,t))
"""
        out = [subprocess.check_output([sys.executable, "-B", "-c", code],
                                       env=dict(os.environ, PYTHONHASHSEED=seed))
               for seed in ("1", "17", "999")]
        self.assertEqual(len(set(out)), 1)
