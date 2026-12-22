from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
import json

from sim import Rules
from sim.match import Match
from sim.per.host import inspect
from sim.per.host_catalog import Catalog
from sim.per.host_loader import load
from sim.per.host_probe import probe
from sim.per.host_services import Services
from sim.per.language import ScriptError
from sim.per.sources import MappingSource
from sim.tests.test_host_vm import script


class ProbeTests(TestCase):
    def test_deterministic_completion_and_helper_separation(self):
        p = script("(defrule (true) => (train villager) (disable-self))")
        kwargs = dict(seconds=30, every=2, auto_gather=True, seat=3, seed=11,
                      config=Match(teams=(1, 1, 2), limit_s=60))
        first = probe(p, **kwargs)
        self.assertEqual(first, probe(p, **kwargs))
        self.assertTrue(first["ok"])
        self.assertFalse(first["training_eligible"])
        self.assertEqual(first["scans"], 31)
        self.assertEqual(first["accepted"]["train/villager"], 1)
        self.assertGreater(first["accepted"]["helper/gather"], 0)
        self.assertEqual(first["completed"], [{"tick": 50, "event": "trained", "item": "villager"}])
        self.assertFalse(first["approximations"])
        self.assertFalse(first["rejected"])

    def test_partial_probe_reveals_first_failure_and_prior_orders(self):
        p = script("""(defrule (true) => (train villager) (disable-self))
                      (defrule (game-time >= 1) => (unimplemented))""")
        self.assertEqual(len(inspect(p)["gaps"]), 2)
        self.assertEqual(len(inspect(p, service=Services)["gaps"]), 1)
        result = probe(p, seconds=5, allow_approximate=True)
        self.assertFalse(result["ok"])
        self.assertIn("#1 unimplemented", result["error"])
        self.assertEqual(result["failed_tick"], 2)
        self.assertEqual(result["accepted"], {"train/villager": 1})
        self.assertEqual(result["completed"], [])

    def test_strict_world_rejects_non_equivalent_manager_and_zero_divisor(self):
        for command, marker in (("(up-assign-builders c: 70 c: 2)", "manager:up-assign-builders"),
                                ("(up-modify-goal 1 c:/ 0)", "math:zero-divisor-preserve"),
                                ("(up-get-point 2998 2)", "point:reversed-arguments")):
            p = script("(defrule (true) => "+command+")")
            result = probe(p)
            self.assertFalse(result["ok"])
            self.assertIn(marker, result["error"])
            alt = probe(p, allow_approximate=True)
            self.assertTrue(alt["ok"])
            self.assertIn(marker, alt["approximations"])
            self.assertFalse(alt["training_eligible"])

    def test_mismatched_cap_or_catalog_is_rejected(self):
        p = load(MappingSource({"p": b"(defrule (true) => (do-nothing))"}),
                 "p", defines=("population-cap-200",))
        with self.assertRaisesRegex(ValueError, "population cap"):
            probe(p, config=Match(cap=100))
        with TemporaryDirectory() as tmp:
            rules = Path(tmp) / "rules.json"
            index = Path(tmp) / "index.json"
            rules.write_text(json.dumps(Rules.load().export()), encoding="utf-8")
            info = dict(schema="sim.catalog.index.v1", types={"archer": {"id": 4}},
                        techs={}, lines={}, rules_sha256=sha256(rules.read_bytes()).hexdigest())
            index.write_text(json.dumps(info), encoding="utf-8")
            catalog = Catalog.load(rules, index)
            result = probe(p, config=Match(cap=200), catalog=catalog)
            self.assertEqual(result["catalog"], catalog.digest)
            rules.write_bytes(rules.read_bytes()+b" ")
            with self.assertRaisesRegex(ScriptError, "digest"):
                Catalog.load(rules, index)
