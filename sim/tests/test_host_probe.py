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

    def test_only_flare_dying_graphic_is_metadata(self):
        from sim.per.host_controller import HostController
        from sim.per import Seat
        from sim import World, Grid, Slot
        g = Grid.plain(37, 30)
        w = World(g, [Slot(1), Slot(3)])
        w.spawn(1, "town_center", (6, 6))
        w.spawn(3, "town_center", (26, 20))
        starts = {1: (6, 6), 3: (26, 20)}
        p = script("(defrule (true) => (fe-cc-effect-amount 0 274 73 1200))")
        a, b = [HostController(p, Seat(k, g.rows, starts), rules=w.rules) for k in (1, 3)]
        view = w.observe(1)
        self.assertFalse(a(view))
        self.assertEqual(a.state.memory["flare_attr"], 1200)
        self.assertNotIn("flare_attr", b.state.memory)
        self.assertEqual(w.observe(1), view)
        self.assertFalse(a.state.approximations)
        for effect in ("0 4 73 1200", "0 274 0 1200", "1 274 73 1200"):
            bad = script(f"(defrule (true) => (fe-cc-effect-amount {effect}))")
            for loose in (False, True):
                self.assertIn("unsupported data effect", probe(bad, allow_approximate=loose)["error"])

    def test_strict_world_rejects_non_equivalent_manager_and_zero_divisor(self):
        for command, marker in (("(up-assign-builders c: 999999 c: 2)", "manager:unknown-builder-type"),
                                ("(up-modify-goal 1 c:z/ 0)", "math:zero-divisor-preserve"),
                                ("(up-modify-sn 1 c:/ 0)", "math:zero-divisor-preserve"),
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
