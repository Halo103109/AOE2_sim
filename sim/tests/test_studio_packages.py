"""Optional PER seats: difficulty symbols, one civilization per seat, early map budget. Public data only."""
from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sim import match
from sim.per.host_catalog import Catalog
from sim.per.sources import MappingSource
from sim.studio.battle import Battle
from sim.studio.packages import DIFFICULTY_SYMBOLS, LocalAI, registry
from sim.studio.scenes import BUDGET, DIFFICULTIES, build, extent
from sim.tests import studio_standin as standin

# Studio level -> the name a script uses, both in #load-if-defined and in (difficulty == name).
LEVELS = {"easiest": "easiest", "standard": "easy", "moderate": "moderate",
          "hard": "hard", "hardest": "hardest", "extreme": "extreme"}
# Goal 10+i: load branch i was included. Goal 20+i: its #load-if-not-defined complement.
# Goal 30+i: the runtime comparison held. Goal 1 always, so a missing branch is not an error.
LEVEL_SCRIPT = "(defrule (true) => (set-goal 1 1))\n" + "".join(f"""
#load-if-defined DIFFICULTY-{name.upper()}
(defrule (true) => (set-goal {10+i} 1))
#end-if
#load-if-not-defined DIFFICULTY-{name.upper()}
(defrule (true) => (set-goal {20+i} 1))
#end-if
(defrule (difficulty == {name}) => (set-goal {30+i} 1))
""" for i, name in enumerate(LEVELS.values()))
CIV_SCRIPT = """
(defrule (true) => (set-goal 1 1))
#load-if-defined CAVALRY-CIV
(defrule (true) => (set-goal 2 1))
#end-if
(defrule (can-train knight-line) => (train knight-line) (disable-self))
"""


def package(text, **options):
    return LocalAI("Probe", MappingSource({"p": text.encode()}), "p", **options)


class Standin(unittest.TestCase):
    def setUp(self):
        self.enterContext(standin.pinned())
        self.profile = standin.profiles()["match"]

    def build(self, script=None, seat=(), *, preview=False, **config):
        config = dict(dict(mode="match", limit_s=6, seats=[dict(ai="p", **dict(seat)), {}]), **config)
        return build(config, self.profile, scripts={"p": script}, preview=preview)


class Difficulty(Standin):
    def test_every_level_has_one_symbol(self):
        self.assertEqual(DIFFICULTY_SYMBOLS.keys(), DIFFICULTIES.keys())
        self.assertEqual(DIFFICULTY_SYMBOLS, {k: "difficulty-" + v for k, v in LEVELS.items()})

    def test_load_branch_and_runtime_fact_agree_and_others_stay_out(self):
        for i, (level, name) in enumerate(LEVELS.items()):
            with self.subTest(level=level):
                s = self.build(package(LEVEL_SCRIPT), dict(difficulty=level))
                defines = s.scripts[1]["defines"]
                self.assertEqual([d for d in defines if d.startswith("difficulty-")], ["difficulty-" + name])
                driver = Battle(s)
                driver.advance(1)
                self.assertFalse(driver.error)
                goals = s.controllers[1].goals
                for base, expected in ((10, {i}), (20, set(range(6)) - {i}), (30, {i})):
                    self.assertEqual({j for j in range(6) if goals.get(base + j) == 1}, expected, base)

    def test_script_with_only_a_standard_branch_loads_there_and_nowhere_else(self):
        only = package("#load-if-defined DIFFICULTY-EASY\n(defrule (true) => (set-goal 1 1))\n#end-if\n")
        for level in LEVELS:
            with self.subTest(level=level):
                if level == "standard":
                    self.assertEqual(self.build(only, dict(difficulty=level)).scripts[1]["rules"], 1)
                else:
                    with self.assertRaisesRegex(ValueError, "no active PER rules"):
                        self.build(only, dict(difficulty=level))


class Civilization(Standin):
    def purchase(self, civ, script):
        """Let the script itself buy one knight and return (gold paid, goals, scenario)."""
        s = self.build(script, dict(civ=civ, age=3), stock=[1000, 1000, 1000, 1000])
        x, y = next(u.pos for u in s.world.units.values() if u.owner == 1 and u.kind == "town_center")
        s.world.spawn(1, "stable", (x + 7.5, y + 0.5))
        driver = Battle(s)
        driver.advance(1)
        self.assertFalse(driver.error)
        self.assertFalse(driver.failed[1])
        self.assertEqual(driver.latest[1]["verbs"].get("train"), 1)
        return 1000 - s.world.players[1].stock[2], s.controllers[1].goals, s

    def test_explicit_civilization_reaches_world_script_preview_and_report(self):
        script = package(CIV_SCRIPT, civ="cavalry")
        paid, goals, s = self.purchase("cavalry", script)
        self.assertEqual((paid, goals.get(2)), (68, 1))
        self.assertEqual(s.world.players[1].types["knight"].cost[2], 68)
        self.assertEqual(s.scripts[1]["civ"], "cavalry")
        self.assertIn("cavalry-civ", s.scripts[1]["defines"])
        self.assertEqual(s.source["seats"][0]["civ"], "cavalry")
        self.assertEqual(s.configuration.civs, ("cavalry", ""))
        self.assertEqual(Battle(s).summary()["result"]["players"]["1"]["civ"], "cavalry")
        self.assertEqual(self.build(script, dict(civ="cavalry"), preview=True)["civs"], ["cavalry", ""])

    def test_generic_seat_with_unrestricted_script_stays_generic_on_both_sides(self):
        paid, goals, s = self.purchase("", package(CIV_SCRIPT))
        self.assertEqual((paid, goals.get(1), goals.get(2, 0)), (75, 1, 0))
        self.assertEqual(s.scripts[1]["civ"], "")
        self.assertFalse([d for d in s.scripts[1]["defines"] if d.endswith("-civ")])

    def test_generic_or_different_seat_is_refused_before_any_world(self):
        scripts = (package(CIV_SCRIPT, civ="cavalry"),
                   # The same promise made through a raw define is not a way around the check.
                   package(CIV_SCRIPT, defines=("random-map", "conquest", "CAVALRY-CIV")))
        with patch.object(match, "setup", side_effect=AssertionError("world was built")):
            for script in scripts:
                for civ, shown in (("", "通用"), ("agrarian", "agrarian")):
                    for preview in (False, True):
                        with self.subTest(civ=civ, preview=preview), self.assertRaisesRegex(
                                ValueError, f"席位 1 · 脚本「Probe」指定文明 cavalry，当前席位为{shown}"):
                            self.build(script, dict(civ=civ), preview=preview)

    def test_direct_bind_has_no_manifest_fallback(self):
        script = package(CIV_SCRIPT, civ="cavalry")
        for civs in ((), ("", ""), ("agrarian", "")):
            with self.subTest(civs=civs), self.assertRaisesRegex(ValueError, "指定文明 cavalry"):
                script.bind(match.Match(civs=civs), 1, "standard", standin.RULES)

    def test_choices_and_contradictions(self):
        rules = standin.RULES
        self.assertEqual(package("", civ="cavalry").choices(rules), ("cavalry",))
        self.assertEqual(package("").choices(rules), ())
        self.assertEqual(package("", playable=("agrarian", "cavalry")).choices(rules), ("agrarian", "cavalry"))
        self.assertEqual(package("", civ="cavalry", playable=("agrarian", "cavalry")).choices(rules), ("cavalry",))
        with self.assertRaisesRegex(ValueError, "互相矛盾"):
            package("", civ="cavalry", defines=("agrarian-civ",)).required

    def test_registry_refuses_a_civilization_missing_from_the_profile(self):
        with TemporaryDirectory() as folder:
            file = Path(folder) / "ai.json"
            for civ, valid in (("cavalry", True), ("britons", False)):
                file.write_text(json.dumps({"p": dict(root=".", entry="p.per", label="Probe", civ=civ)}))
                if valid:
                    self.assertEqual(registry(file, Catalog(standin.RULES))["p"].required, "cavalry")
                else:
                    with self.assertRaisesRegex(ValueError, "briton 不在当前转换档"):
                        registry(file, Catalog(standin.RULES))


class MapBudget(Standin):
    def test_extent_equals_the_real_layout(self):
        books = (standin.BOOK, dict(standin.BOOK, islands=dict(
            half_width=12, depth=20, shore_distance=6, north_water=3, south_water=9, edge_water=4)))
        for book in books:
            for terrain in match.TERRAINS:
                for seats, spacing in ((2, 25), (2, 80), (3, 36), (5, 53), (8, 36), (12, 31)):
                    with self.subTest(terrain=terrain, seats=seats, spacing=spacing):
                        cfg = match.Match(teams=(None,) * seats, terrain=terrain, spacing=spacing)
                        grid, _ = match._layout(cfg, False, book)
                        self.assertEqual(extent(cfg, book), (grid.width, grid.height))

    def test_oversized_map_is_refused_without_building_it(self):
        # No large map is generated, neither here nor by the refusal under test.
        with patch.object(match, "setup", side_effect=AssertionError("world was built")):
            for seats, spacing, size in ((32, 50, "544×544"), (24, 80, "646×646")):
                for preview in (False, True):
                    with self.subTest(seats=seats, preview=preview), self.assertRaisesRegex(
                            ValueError, f"地图 {size} .*{BUDGET.cells}"):
                        self.build(seats=[{}] * seats, spacing=spacing, preview=preview)
            # Within budget, the same path does continue to the generator.
            with self.assertRaisesRegex(AssertionError, "world was built"):
                self.build(seats=[{}] * 32, spacing=25)


class SharedForm(Standin):
    def test_fields_of_the_other_mode_are_accepted_and_have_no_effect(self):
        plain = self.build(seats=[{}, {}])
        extra = self.build(seats=[dict(tactic="bogus", techs=["bogus"], formation="bogus"), {}],
                           rows="junk", units=5)
        self.assertEqual(plain.world.checksum(), extra.world.checksum())
        arena = dict(mode="arena", limit_s=5, seats=[{}, {}], rows=["." * 20] * 12,
                     units=[dict(owner=1, kind="archer", pos=[5, 6]), dict(owner=2, kind="archer", pos=[14, 6])])
        profile = standin.profiles()["arena"]
        a = build(arena, profile)
        b = build(dict(arena, terrain="bogus", stock="bogus", spacing=0, cap=0,
                       seats=[dict(difficulty="bogus", strategy="bogus"), {}]), profile)
        self.assertEqual(a.world.checksum(), b.world.checksum())
        with self.assertRaisesRegex(ValueError, "未知字段"):
            build(dict(arena, bogus=1), profile)


if __name__ == "__main__":
    unittest.main()
