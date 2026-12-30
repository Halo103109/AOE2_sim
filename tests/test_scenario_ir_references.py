"""V0-01 Rev.2. N numbers refer to acceptance cases."""
import unittest

import tools.scenario_ir as ir

if __package__:
    from .test_scenario_ir_contract import ROOT, data, scene
else:
    from test_scenario_ir_contract import ROOT, data, scene

class References(unittest.TestCase):
    def error(self, d, expected):
        self.assertIn(expected, {i.code for i in ir.validate(d).issues})

    def test_n21_n24_duplicates(self):
        for group in ("players", "entities", "areas"):
            d = data()
            d[group].append(d[group][0])
            self.error(d, "IR_ID_DUPLICATE")
        d = data(4)
        d["resources"][0]["ref"] = "unit.blue"
        self.error(d, "IR_ID_DUPLICATE")
        d = data(4)
        d["resources"][0]["source_object_id"] = 101
        self.error(d, "IR_SOURCE_ID_DUPLICATE")

    def test_n25_n26_indices(self):
        ix = ir.build_index(scene(4))
        self.assertEqual(ix.player(1).id, 1)
        self.assertEqual(ix.object("tree"), ix.resource("tree"))
        self.assertEqual(ix.by_source_object_id(101).ref, "unit.blue")
        self.assertEqual(ix.area("area.center").bounds, (2, 1, 4, 3))
        for method, key, code in ((ix.entity, "absent", "IR_REF_NOT_FOUND"),
                                  (ix.entity, "tree", "IR_REF_KIND_MISMATCH"),
                                  (ix.entity, "area.center", "IR_REF_KIND_MISMATCH"),
                                  (ix.player, True, "IR_REF_KIND_MISMATCH")):
            with self.assertRaises(ir.ScenarioReferenceError) as err:
                method(key)
            self.assertEqual(err.exception.code, code)
        for ref, code in (("unknown", "IR_REF_NOT_FOUND"), ("area.center", "IR_REF_KIND_MISMATCH")):
            d = data()
            d["initial_orders"][0]["actor"] = ref
            self.error(d, code)
        d = data()
        d["areas"][0]["ref"] = "unit.blue"
        dual = ir.build_index(ir.from_dict(d))
        self.assertEqual(dual.area("unit.blue").ref, dual.entity("unit.blue").ref)
        self.assertEqual(ir.build_index(scene(13)).by_source_object_id(0).ref, "unit.blue")
        with self.assertRaises(TypeError):
            ix._entities["new"] = None

    def test_n27_n28_cycles(self):
        for n in (1, 2):
            d = data()
            for i in range(n):
                d["entities"][i]["garrisoned_in"] = d["entities"][(i+1) % n]["ref"]
            self.error(d, "IR_GARRISON_CYCLE")
        d = data(6)
        d["entities"].reverse()
        self.assertTrue(ir.validate(d).ok)
        d = data()
        d["entities"] += [dict(d["entities"][0], ref=f"future{i}", source_object_id=None,
                               garrisoned_in=f"future{i+1}" if i < 1100 else None)
                          for i in range(1101)]
        self.assertTrue(ir.validate(d).ok)
