"""Studio picker rows come from the supplied rules and book, with Chinese names."""
from __future__ import annotations

import json
from pathlib import Path
import re
import unittest
from unittest import mock

from sim import match
from sim.rules import Rules
from sim.studio import catalog as module
from sim.studio.catalog import catalog

HERE = Path(__file__).resolve().parents[1]
SECTIONS = ("units", "techs", "civs", "strategies")
UNIT_KEYS = {"kind", "label", "group", "hp", "attack", "reach", "armor", "shield", "speed",
             "medium", "footprint", "age", "pop", "cost", "garrison"}


def kinds(rows):
    return [row["kind"] for row in rows]


def custom(reverse=False):
    types = {
        "zz_guard": {"hp": 70, "attack": 6.5, "armor": -2, "cost": {"gold": 7, "food": 3}, "pop": 2},
        "keep": {"hp": 900, "footprint": 3, "garrison": 9, "cost": [0, 0, 0, 40]},
        "paladin": {"hp": 160, "group": "cavalry", "age": 4},
    }
    techs = {
        "next": {"producer": "keep", "age": 1, "seconds": 5, "cost": [1, 0, 0, 0], "new_age": 2},
        "zz_craft": {"producer": "keep", "age": 2, "seconds": 5, "cost": [1, 0, 0, 0]},
        "ballistics": {"producer": "keep", "age": 3, "seconds": 5, "cost": [1, 0, 0, 0]},
    }
    civs = {"zz_people": {"label": "Other"}, "franks": {}}
    order = (lambda d: dict(reversed(d.items()))) if reverse else dict
    return Rules.from_dict({"schema": "sim.rules.v1", "label": "custom", "types": order(types),
                            "techs": order(techs), "civilizations": order(civs)})


class StudioCatalogTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reference = Rules.load()
        cls.standard = Rules.load(HERE / "standard.json")
        cls.combined = match.openings(HERE / "combined.json")

    def profiles(self):
        return ((self.reference, None), (self.standard, None), (self.standard, self.combined))

    def test_rows_match_the_bundled_profiles(self):
        for rules, book in self.profiles():
            with self.subTest(rules=rules.label, book=book is not None):
                data = catalog(rules, book)
                self.assertEqual(tuple(data), SECTIONS)
                self.assertEqual(kinds(data["units"]), sorted(rules.types))
                self.assertEqual(kinds(data["techs"]),
                                 sorted(k for k, t in rules.techs.items() if not t.new_age))
                self.assertEqual(kinds(data["civs"]), sorted(rules.civilizations))
                self.assertEqual(kinds(data["strategies"]), ["balanced", "boom", "rush"])
                for row in data["units"]:
                    spec = rules.types[row["kind"]]
                    self.assertEqual(set(row), UNIT_KEYS)
                    self.assertEqual(row["cost"], list(spec.cost))
                    for key in UNIT_KEYS - {"kind", "label", "cost"}:
                        self.assertEqual(row[key], getattr(spec, key), (row["kind"], key))
                for row in data["techs"]:
                    self.assertEqual(set(row), {"kind", "label", "age"})
                    self.assertEqual(row["age"], rules.techs[row["kind"]].age)
                for row in data["civs"] + data["strategies"]:
                    self.assertEqual(set(row), {"kind", "label"})

    def test_age_advances_are_not_offered(self):
        for rules in (self.reference, self.standard):
            self.assertTrue({"feudal", "castle_age", "imperial"} <= rules.techs.keys())
            self.assertFalse({"feudal", "castle_age", "imperial"} & set(kinds(catalog(rules)["techs"])))

    def test_every_bundled_name_is_short_distinct_chinese(self):
        for rules, book in self.profiles():
            data = catalog(rules, book)
            for section in SECTIONS:
                labels = [row["label"] for row in data[section]]
                self.assertEqual(len(labels), len(set(labels)), section)
                for label in labels:
                    self.assertRegex(label, r"\A[\u4e00-\u9fff]{1,8}\Z")

    def test_names_agree_with_the_viewer(self):
        source = (HERE / "viewer" / "viewer.js").read_text(encoding="utf8")
        viewer = dict(re.findall(r"\b([a-z_]+):'([\u4e00-\u9fff]+)'", source))
        data = catalog(self.standard)
        shared = [row for row in data["units"] + data["techs"] if row["kind"] in viewer]
        self.assertGreater(len(shared), 40)
        for row in shared:
            self.assertEqual(row["label"], viewer[row["kind"]], row["kind"])

    def test_custom_entries_and_raw_fallback(self):
        data = catalog(custom(), {"plans": {"zz_plan": {}, "rush": {}}})
        self.assertEqual([(r["kind"], r["label"]) for r in data["units"]],
                         [("keep", "keep"), ("paladin", "圣骑士"), ("zz_guard", "zz_guard")])
        self.assertEqual(data["techs"], [{"kind": "ballistics", "label": "弹道学", "age": 3},
                                         {"kind": "zz_craft", "label": "zz_craft", "age": 2}])
        self.assertEqual(data["civs"], [{"kind": "franks", "label": "法兰克"},
                                        {"kind": "zz_people", "label": "zz_people"}])
        self.assertEqual(data["strategies"], [{"kind": "rush", "label": "快攻"},
                                              {"kind": "zz_plan", "label": "zz_plan"}])
        guard = data["units"][2]
        self.assertEqual((guard["attack"], guard["armor"], guard["pop"], guard["cost"]),
                         (6.5, -2, 2, [3, 0, 7, 0]))
        self.assertEqual((data["units"][0]["garrison"], data["units"][0]["footprint"]), (9, 3))

    def test_order_does_not_depend_on_the_document(self):
        plans = {"rush": {}, "boom": {}}
        first = catalog(custom(), {"plans": plans})
        second = catalog(custom(reverse=True), {"plans": dict(reversed(plans.items()))})
        self.assertEqual(json.dumps(first), json.dumps(second))

    def test_json_round_trip_and_isolated_results(self):
        for rules, book in self.profiles():
            before = rules.fingerprint, json.dumps(book)
            data = catalog(rules, book)
            self.assertEqual(json.loads(json.dumps(data, allow_nan=False)), data)
            data["units"][0]["cost"][0] = -1
            data["strategies"].clear()
            fresh = catalog(rules, book)
            self.assertGreaterEqual(fresh["units"][0]["cost"][0], 0)
            self.assertTrue(fresh["strategies"])
            self.assertEqual((rules.fingerprint, json.dumps(book)), before)

    def test_supplied_book_needs_no_file(self):
        with mock.patch.object(module, "openings", side_effect=AssertionError("unexpected read")):
            self.assertEqual(catalog(self.reference, {"plans": {}})["strategies"], [])


if __name__ == "__main__":
    unittest.main()
