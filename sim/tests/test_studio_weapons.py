"""Studio combat facts: the engine's numbers, their sources, and nothing a seat cannot see."""
from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
import unittest.mock

from sim import Grid, Rules, Slot, World
from sim.battlefield import Battlefield
from sim.combat import damage
from sim.studio import weapons
from sim.studio.archive import Store, Tape
from sim.studio.battle import Battle
from sim.tests import studio_standin as standin
from sim.tests.test_studio_inspection import frozen

SIM = Path(__file__).resolve().parents[1]
AURA = {"auras": {"effects": [
    {"name": "slow", "source": "monk", "targets": ["knight"], "radius": 6, "relation": "enemy",
     "reload": 2.0, "attack": 1}]}}


def driver(world):
    with standin.pinned():
        return Battle(SimpleNamespace(world=world, periods={}, scripts={}, controllers={}, source={}, mode="arena"))


def rows(view, owner):
    return {u["kind"]: u for u in view["units"] if u["owner"] == str(owner)}


class Declared(unittest.TestCase):
    def test_reference_ram_shows_bonus_and_reaches_127_without_armour(self):
        rules = Rules.load()
        units, info = weapons.describe(rules, None)
        ram = units["ram"]
        self.assertEqual((ram["attack"], ram["bonus"]), (2, [["building", 125]]))
        self.assertEqual(units["house"]["armor"], 0)
        self.assertEqual(damage(rules.types["ram"], rules.types["house"]), 127)
        self.assertEqual((info["demo"], info["calibrated"]), ("内置参考参数", False))
        self.assertTrue(info["unmodelled"])
        self.assertEqual(ram["weapon"], dict(blast=None, missile=None, volley=None, burst=None))

    def test_demo_marks_follow_content_not_labels(self):
        standard = Rules.load(SIM / "standard.json")
        self.assertEqual(set(weapons.BUNDLED), {Rules.load().fingerprint, standard.fingerprint})
        renamed = Rules.from_dict(dict(standard.export(), label="research-1 (illustrative, uncalibrated)"))
        self.assertEqual(weapons.describe(renamed, None)[1]["demo"], "")

    def test_mechanics_come_from_the_parsed_modules(self):
        units, info = weapons.describe(standin.RULES, standin.SYSTEMS)
        config = standin.SYSTEMS["battlefield"]["weapons"]["elite_skirmisher"]
        blast = units["elite_skirmisher"]["weapon"]["blast"]
        self.assertEqual({k: blast[k] for k in config}, config)
        self.assertEqual(units["crossbowman"]["weapon"]["missile"]["mode"], "pierce")
        self.assertEqual(units["archer"]["weapon"]["missile"]["mode"], "line")  # module default
        self.assertIsNone(units["knight"]["weapon"]["missile"])                 # no projectile at all
        self.assertEqual(units["tower"]["weapon"]["volley"]["maxExtra"], 2)
        self.assertEqual([a["name"] for a in info["auras"]], ["demo_allied_aura"])
        self.assertIsNone(info["elevation"])
        match, info = weapons.describe(standin.RULES, standin.BOOK["systems"])
        full = Battlefield(standin.BOOK["systems"]["battlefield"]).weapons["mangonel"]
        self.assertEqual(match["mangonel"]["weapon"]["blast"]["edge_scale"], full.edge_scale)
        self.assertEqual(info["elevation"]["high_multiplier"], 1.15)

    def test_every_declared_modifier_reaches_the_kinds_it_names(self):
        rules = standin.RULES
        info = weapons.modifiers(rules)
        for name, row in info["techs"].items():
            types = rules.profile("", [name])[0]
            changed = {k for k in types if weapons.changes(rules.types[k], types[k])}
            self.assertEqual(changed, {k for e in row["effects"] for k in e["kinds"]}, name)
        self.assertEqual(info["techs"]["forging"]["effects"][0]["add"], {"attack": 1})
        self.assertEqual(info["civs"]["maritime"]["effects"][0]["multiply"], {"speed": 1.08})
        self.assertNotIn("agrarian", info["civs"])  # cost and time only

    def test_catalog_rows_keep_old_fields_and_are_json(self):
        with standin.pinned():
            from sim.studio import server
            with (unittest.mock.patch.multiple(server, BOOK="b", WEAPONS="w"),
                  unittest.mock.patch.object(server, "load_index", return_value=standin.INDEX),
                  unittest.mock.patch.object(server, "verified")):
                for mode, pair in standin.profiles().items():
                    data = server.metadata_for(mode, pair, {})
                    self.assertEqual(json.loads(json.dumps(data, allow_nan=False)), data)
                    for row in data["units"]:
                        spec = standin.RULES.types[row["kind"]]
                        for key in ("hp", "attack", "reach", "radius", "accuracy", "minimum", "shots"):
                            self.assertEqual(row[key], getattr(spec, key))
                        self.assertIn("weapon", row)


class Effective(unittest.TestCase):
    def world(self, systems=None):
        w = World(Grid.plain(40, 20), [Slot(1, civ="maritime", techs=("forging", "fletching")), Slot(2)],
                  hz=4, rules=standin.RULES, systems=systems)
        w.spawn(1, "knight", (10, 10))
        w.spawn(1, "archer", (8, 10))
        w.spawn(2, "knight", (12, 10))
        return w

    def test_research_differences_equal_the_engine_and_leave_the_world_untouched(self):
        battle = driver(self.world())
        before = frozen(battle.world)
        view = battle.snapshot()
        self.assertEqual(frozen(battle.world), before)
        self.assertEqual(set(view["defs"]), {"1"})
        self.assertEqual(view["defs"]["1"]["knight"], {"attack": 11})
        self.assertEqual(view["defs"]["1"]["archer"], {"attack": 5, "reach": 5})
        for unit in view["units"]:
            own = view["defs"].get(unit["owner"], {}).get(unit["kind"], {})
            spec = battle.world.players[int(unit["owner"])].types[unit["kind"]]
            merged = dict(weapons.values(standin.RULES.types[unit["kind"]]), **own)
            self.assertEqual(merged, weapons.values(spec))

    def test_paired_classes_are_reported_when_research_changes_them(self):
        rules = Rules.from_dict({"schema": "sim.rules.v1", "label": "t", "types": {
            "hall": dict(hp=9, footprint=2), "rider": dict(hp=9, attack=4, group="cavalry",
                attacks={"4": 4, "8": 20}, armors={"4": 1, "3": 2, "8": 0})},
            "techs": {"edge": dict(producer="hall", age=1, seconds=1, changes={"attack": 2, "shield": 1},
                                   groups=["cavalry"])}})
        w = World(Grid.plain(12, 12), [Slot(1, techs=("edge",)), Slot(2)], hz=4, rules=rules)
        w.spawn(1, "rider", (4, 4))
        with unittest.mock.patch.dict("sim.converted.TITLES", {rules.fingerprint: "t"}):
            view = driver(w).snapshot()
        self.assertEqual(view["defs"]["1"]["rider"], dict(
            attack=6, shield=1, attacks=[[4, 6], [8, 20]], armors=[[4, 1], [3, 3], [8, 0]]))

    def test_a_seat_receives_its_own_definitions_only(self):
        battle = driver(self.world())
        other = battle.snapshot(2)
        self.assertTrue(any(u["owner"] == "1" for u in other["units"]))  # the enemy is in sight
        self.assertEqual(other["defs"], {})
        for unit in other["units"]:
            if unit["owner"] == "1":
                self.assertFalse({"attack", "range", "aura", "maxHp", "action", "aimPoint"} & set(unit))
        own = battle.snapshot(1)
        self.assertEqual(set(own["defs"]), {"1"})
        self.assertNotIn("impacts", own)

    def test_aura_is_referee_only_because_it_can_reveal_its_source(self):
        w = self.world(AURA)
        w.spawn(2, "monk", (14, 10))
        battle = driver(w)
        before = frozen(w)
        view = battle.snapshot()
        self.assertEqual(frozen(w), before)
        knight = rows(view, 1)["knight"]
        self.assertEqual(knight["aura"], {"attack": 12, "reload": 3.6})
        self.assertEqual((knight["attack"], view["defs"]["1"]["knight"]["attack"]), (11, 11))
        actual = w.spec(next(u for u in w.units.values() if (u.owner, u.kind) == (1, "knight")))
        self.assertEqual((actual.attack, actual.reload), (12, 3.6))
        self.assertNotIn("aura", rows(view, 2)["knight"])
        self.assertFalse(any("aura" in u for u in battle.snapshot(1)["units"]))

    def test_saved_replay_keeps_definitions(self):
        battle = driver(self.world())
        with TemporaryDirectory() as folder, standin.pinned():
            battle.info = lambda: dict(config={}, run=battle.run)
            store, tape = Store(folder), Tape(battle)
            name = store.save(tape, battle).name
            replay = json.loads(store.read(name))
        self.assertEqual(replay["frames"][0]["defs"]["1"]["knight"], {"attack": 11})


if __name__ == "__main__":
    unittest.main()
