"""V0-01 Rev.2. N numbers refer to acceptance cases."""
import unittest

import tools.scenario_ir as ir

if __package__:
    from .test_scenario_ir_contract import ROOT, data, scene
else:
    from test_scenario_ir_contract import ROOT, data, scene

class SchemaTests(unittest.TestCase):
    def bad(self, d, code="IR_VALUE_INVALID", path=None):
        r = ir.validate(d)
        self.assertFalse(r.ok)
        self.assertTrue(any(i.code == code and path in (i.path, None) for i in r.issues), r)
        with self.assertRaises(ir.ScenarioValidationError) as error:
            ir.require_valid(d)
        self.assertEqual(r, error.exception.report)

    def test_n01_n03_structure(self):
        self.bad(dict(data(), schema="next"), "IR_SCHEMA_UNSUPPORTED", "/schema")
        d = data()
        del d["settings"]
        self.bad(d, "IR_FIELD_REQUIRED", "/settings")
        d["a/b~"] = "x"
        self.bad(d, "IR_FIELD_UNKNOWN", "/a~1b~0")
        self.assertEqual(len(ir.validate(d).issues), 2)

    def test_n10_n12_numbers(self):
        for value in (True, False, 1.0):
            self.bad(dict(data(), hz=value), "IR_TYPE_INVALID", "/hz")
        self.bad(dict(data(), seed=2**63))
        self.assertTrue(ir.validate(dict(data(), seed=2**63-1)).ok)

    def test_n13_n20_geometry(self):
        for key in ("terrain", "heights"):
            d = data()
            d["map"][key][1].pop()
            self.bad(d, "IR_MAP_DIMENSIONS")
        d = data()
        d["map"]["heights"][0][0] = -1
        self.bad(d)
        d = data()
        d["map"]["terrain_namespace"] = "other"
        self.bad(d)
        for bad in (0, True, "x", ".."):
            d = data()
            d["map"]["terrain"][0][0] = bad
            self.assertFalse(ir.validate(d).ok)
        for point in ([6, 0], [0, -1], [0, 4]):
            d = data()
            d["entities"][0]["pos"] = point
            self.bad(d, "IR_POSITION_BOUNDS")
        for bounds in ([1, 2, 1, 3], [0, 1, 7, 3]):
            d = data()
            d["areas"][0]["bounds"] = bounds
            self.bad(d, "IR_AREA_BOUNDS")

    def test_n29_n35_owners_and_stock(self):
        for owner, category in ((7, "unit"), (None, "unit"), (1, "gaia")):
            d = data()
            d["entities"][0].update(owner=owner, category=category)
            self.bad(d, "IR_OWNER_INVALID", "/entities/0/owner")
        d = data()
        d["players"][0]["pop_cap"] = 0
        self.bad(d)
        d = data()
        d["players"][1]["stock"]["gold"] = -1
        self.bad(d)
        d = data(4)
        d["resources"][0]["amount"] = 0
        self.bad(d)
        d = data()
        tech = dict(namespace="sim.tech", value="test")
        d["players"][0]["techs"] = [tech, tech]
        self.bad(d)
        d["players"][0].update(techs=[tech], disabled_techs=[tech])
        self.bad(d)

    def test_n36_n37_diplomacy(self):
        d = data(3)
        d["relations"][0]["target"] = 1
        self.bad(d)
        d = data(3)
        d["relations"].append(d["relations"][0])
        self.bad(d, "IR_RELATION_DUPLICATE")
        s = scene(3)
        self.assertEqual([p.id for p in s.players], [1, 3, 7])
        self.assertEqual(len(s.relations), 5)
        self.assertTrue(all(p.team is None for p in s.players))
        self.assertEqual(s.relations[1].stance, "neutral")

    def test_n38_n42_orders(self):
        for args, code in (
                (dict(owner=2), "IR_OWNER_INVALID"),
                (dict(point=None), "IR_VALUE_INVALID"),
                (dict(verb="idle", point=None, target=dict(kind="entity", ref="unit.red")), "IR_REF_KIND_MISMATCH"),
                (dict(verb="gather", point=None, target=dict(kind="resource", ref="unit.blue")), "IR_REF_KIND_MISMATCH"),
                (dict(verb="run"), "IR_VALUE_INVALID"),
                (dict(verb="attack", point=None, target=dict(kind="entity")), "IR_FIELD_REQUIRED"),
                (dict(verb="attack", point=None, target=dict(kind="entity", ref="area.center")), "IR_REF_KIND_MISMATCH")):
            d = data()
            d["initial_orders"][0].update(args)
            self.bad(d, code)

    def test_n43_n45_resource_origin(self):
        d = data(11)
        d["resources"][1]["generated_by"] = "missing"
        self.bad(d, "IR_REF_NOT_FOUND")
        d = data(11)
        d["resources"][0]["generated_by"] = "building.201"
        self.bad(d, "IR_RESOURCE_ORIGIN_INVALID")
        d = data(11)
        d["resources"].append(dict(d["resources"][1], ref="extra"))
        self.bad(d, "IR_RESOURCE_ORIGIN_INVALID")

    def test_bad_namespaces_and_fields(self):
        for ns, ref in (("sim.civ", "test"), ("sim.unit", 1), ("unknown", "test"),
                        ("aoe2de.unit", "17"), ("aoe2de.unit", -2)):
            d = data()
            d["entities"][0]["type"] = dict(namespace=ns, value=ref)
            self.bad(d)
        for key, v in (("hp", 0), ("facing", 360), ("construction", "foundation")):
            d = data()
            d["entities"][0][key] = v
            self.bad(d)
        d = data()
        d["players"][0]["disabled_units"] = []
        self.assertEqual(ir.to_dict(ir.from_dict(d)), data())
