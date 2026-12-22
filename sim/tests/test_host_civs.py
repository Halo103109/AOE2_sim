"""Local unique-unit bindings must not leak between slots, epochs, or forks."""
from copy import deepcopy
from dataclasses import replace
from unittest import TestCase

from sim.match import Match
from sim.per.host_catalog import Catalog
from sim.per.host_match import ScriptMatch
from sim.per.language import ScriptError
from sim.tests.test_host_match import local


def toy():
    names = {"britons": 1, "byzantines": 7, "example": 8}
    index = dict(schema="sim.catalog.index.v1", types={}, techs={}, lines={},
                 civilizations={k: {"id": v} for k, v in names.items()}, research={})
    data = {"civilization_list": [None]*9}
    for name, i in names.items():
        a, b = (100+i, 200+i) if i == 1 else (200+i, 100+i)
        data["civilization_list"][i] = dict(
            internal_name=name.title(), era="base", unique_unit_id=1000+i,
            elite_unique_unit_id=2000+i, unique_unit_line=-100-i, unique_unit_upgrade_id=300+i,
            unique_tech_id_1=a, unique_tech_id_2=b)
        for tag, age in ((100, 3), (200, 4), (300, 4)):
            index["research"][str(tag+i)] = dict(civ_id=i, age=age)
    return dict(index=index, civilizations=data, labels=list(names))


class BindingsTests(TestCase):
    def test_actual_service_resolves_by_seat_and_age_even_when_reversed(self):
        inputs = toy()
        catalog = Catalog(**inputs)
        pkg = local("""
        (defrule (true) => (up-get-fact civilization 0 1)
          (set-goal 2 my-unique-unit) (set-goal 3 my-elite-unique-unit)
          (set-goal 4 my-unique-unit-line) (set-goal 5 my-unique-unit-upgrade)
          (set-goal 6 my-unique-research) (set-goal 7 my-unique-research-castle)
          (set-goal 8 my-second-unique-research))
        (defrule (goal 2 my-unique-unit) => (set-goal 9 1))""")
        cfg = Match(teams=(1, 1, 2))
        packages = {k: replace(pkg, civ=v) for k, v in enumerate(inputs["labels"], 1)}
        match = ScriptMatch(cfg, packages, catalog=catalog)
        for _ in range(3):
            match.step(ticks=1)
        for seat, i in enumerate((1, 7, 8), 1):
            out = match.scan_summary(seat, goals=tuple(range(1, 10)))
            self.assertEqual(list(out["goals"].values()),
                             [i, 1000+i, 2000+i, -100-i, 300+i, 200+i, 100+i, 100+i, 1])
        self.assertFalse(match.report()["scripts"]["1"]["approximation_tags"])
        self.assertEqual(match.fork().report(), match.report())

    def test_old_catalog_is_unchanged_and_unknown_labels_fail_closed(self):
        inputs = toy()
        old = Catalog(index=inputs["index"])
        self.assertEqual(old.unique["briton"]["my-unique-research"], 461)
        self.assertNotIn("byzantine", old.unique)
        self.assertNotIn("example", old.constants)
        pkg = local("(defrule (true) => (set-goal 1 my-unique-unit))")
        m = ScriptMatch(Match(teams=(None, None)), {1: replace(pkg, civ="byzantines"),
                                                    2: replace(pkg, civ="britons")}, catalog=old)
        with self.assertRaisesRegex(ScriptError, "unknown civilization constant"):
            m.step(ticks=1)
        self.assertEqual(m.turn.tick, 0)

    def test_effective_binding_identity_and_mutation_isolation(self):
        inputs = toy()
        a = Catalog(**inputs)
        self.assertNotEqual(a.digest, Catalog(index=inputs["index"]).digest)
        inputs["labels"].reverse()
        self.assertEqual(a.digest, Catalog(**inputs).digest)
        row = inputs["civilizations"]["civilization_list"][7]
        row["unique_tech_id_1"], row["unique_tech_id_2"] = row["unique_tech_id_2"], row["unique_tech_id_1"]
        self.assertEqual(a.digest, Catalog(**inputs).digest)
        row["unique_unit_id"] = 9001
        self.assertNotEqual(a.digest, Catalog(**inputs).digest)
        b = deepcopy(a)
        b.unique["byzantine"]["my-unique-unit"] = 0
        self.assertEqual(a.unique["byzantine"]["my-unique-unit"], 1007)
        self.assertNotIn(1007, a.objects)

    def test_reject_index_and_identifier_mismatch(self):
        for key, value in (("unique_unit_line", -0.5), ("unique_unit_line", 200),
                           ("unique_unit_id", True), ("elite_unique_unit_id", 1007),
                           ("internal_name", "Example"), ("era", "other"),
                           ("unique_tech_id_1", 101), ("unique_tech_id_2", 207),
                           ("unique_unit_upgrade_id", 301), ("unique_unit_id", 2**31)):
            inputs = toy()
            inputs["civilizations"]["civilization_list"][7][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ScriptError):
                Catalog(**inputs)
        for labels in ((), ("unknown",), ("britons", "britons"), "britons", (True,)):
            inputs = toy()
            inputs["labels"] = labels
            with self.subTest(labels=labels), self.assertRaises(ScriptError):
                Catalog(**inputs)
        inputs = toy()
        inputs["index"]["research"]["207"]["age"] = None
        with self.assertRaisesRegex(ScriptError, "ages"):
            Catalog(**inputs)
