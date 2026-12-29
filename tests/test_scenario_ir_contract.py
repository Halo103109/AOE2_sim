"""V0-01 Rev.2. N numbers refer to acceptance cases."""
import unittest

import tools.scenario_ir as ir
from dataclasses import replace
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).parent / "fixtures" / "scenario_ir"


def data(n=1):
    path, = (ROOT / "valid").glob(f"{n:02}_*.json")
    return json.loads(path.read_text(encoding="utf8"))


def scene(n=1):
    return ir.from_dict(data(n))


class ContractTests(unittest.TestCase):
    def test_14_golden_files(self):
        expected = json.loads((ROOT / "expected/snapshots.json").read_text(encoding="utf8"))
        self.assertEqual(len(expected), 14)
        self.assertEqual(set(expected), {f.name for f in (ROOT / "valid").glob("*.json")})
        for name, row in expected.items():
            with self.subTest(name=name):
                s = ir.loads((ROOT / "valid" / name).read_bytes())
                self.assertTrue(ir.validate(s).ok)
                self.assertEqual(ir.require_valid(s), s)
                self.assertEqual(ir.loads(ir.dumps(s)), s)
                self.assertEqual(ir.from_dict(ir.to_dict(s)), s)
                self.assertEqual(ir.scenario_digest(s), row["scenario_digest"])
                self.assertEqual(ir.content_digest(s), row["content_digest"])
                self.assertEqual(len(ir.dumps(s)), row["size"])
                self.assertEqual([p.id for p in s.players], row["players"])
                self.assertEqual([p.ref for p in s.entities+s.resources], row["refs"])

    def test_immutable_and_input_independent(self):
        d = data()
        s = ir.require_valid(d)
        d["entities"][0]["pos"][0] = 5
        ir.to_dict(s)["players"][0]["stock"]["food"] = 0
        self.assertEqual(s.players[0].stock.food, 100)
        self.assertEqual(s.entities[0].pos, (1.5, 1.5))
        self.assertEqual(s, scene())
        with self.assertRaises(AttributeError):
            s.players[0].stock.food = 7
        with self.assertRaises(TypeError):
            s.map.heights[0][0] = 42
        with self.assertRaises(ir.ScenarioIRError):
            replace(s, areas=[])
        for f in (ir.dumps, ir.to_dict, ir.content_digest, ir.build_index, ir.require_valid):
            with self.assertRaises(ir.ScenarioValidationError):
                f(replace(s, hz=True))

    def test_no_runtime(self):
        code = ("import sys,tools.scenario_ir\n"
                "assert not any(n=='sim' or n.startswith(('sim.', 'AoE2ScenarioParser')) "
                "for n in sys.modules)")
        subprocess.run([sys.executable, "-S", "-B", "-c", code], check=True)

    def test_identity_vs_content(self):
        s = scene()
        v = scene(10)
        self.assertEqual(v.identity.parent_digest, ir.scenario_digest(s))
        self.assertNotEqual(ir.scenario_digest(v), ir.scenario_digest(s))
        self.assertEqual(ir.content_digest(v), ir.content_digest(s))
        for kw in (dict(family_id="new"), dict(variant_id="v1"),
                   dict(parent_digest="a"*64), dict(scenario_id="fixture.new")):
            v = replace(s, identity=replace(s.identity, **kw))
            self.assertNotEqual(ir.scenario_digest(s), ir.scenario_digest(v))
            self.assertEqual(ir.content_digest(s), ir.content_digest(v))
        for v in (replace(s, entities=s.entities[::-1]), replace(s, seed=10),
                  replace(s, identity=replace(s.identity, initial_state="authored_initial")),
                  replace(s, players=(replace(s.players[0], stock=ir.ResourceStock(0, 1, 0, 2)), s.players[1])),
                  replace(s, entities=(replace(s.entities[0], pos=(1, 1)), s.entities[1]))):
            self.assertNotEqual(ir.scenario_digest(s), ir.scenario_digest(v))
            self.assertNotEqual(ir.content_digest(s), ir.content_digest(v))
        order = replace(s.initial_orders[0], actor="unit.red", owner=2)
        z = replace(s, initial_orders=s.initial_orders+(order,))
        self.assertNotEqual(ir.content_digest(z), ir.content_digest(replace(z, initial_orders=z.initial_orders[::-1])))
        s = scene(8)
        v = replace(s, story=replace(s.story, program_digest="f"*64))
        self.assertNotEqual(ir.content_digest(s), ir.content_digest(v))
