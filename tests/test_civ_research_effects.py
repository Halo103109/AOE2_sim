"""Synthetic tests for civilization on_research triggers and starting_supplies."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.economy import audit
from sim.run import report
from sim.session import Session

STANDARD = Path(__file__).resolve().parents[1] / "standard.json"
REFERENCE_FINGERPRINT = "f78108ffa1e8861df764187050b287775558f6647a0fa1d6cd5e5069215e2fd4"
STANDARD_FINGERPRINT = "24ddde3f958eca968e93975b2f2f37be3dfd255d7c7562459f721c00cb6d9583"
BUDGET = (3000, 3000, 3000, 3000)


def _rules(
    *,
    base: Rules | None = None,
    rates: dict[str, float] | None = None,
    extra_types: dict[str, dict] | None = None,
    type_patches: dict[str, dict] | None = None,
    supplies: dict[str, list] | None = None,
    tech_patches: dict[str, dict] | None = None,
    extra_techs: dict[str, dict] | None = None,
    civs: dict[str, dict] | None = None,
) -> Rules:
    data = (base or Rules.load()).export()
    data["label"] = "synthetic-civ-research-and-supplies"
    if rates:
        data["rates"].update(rates)
    for name, row in (extra_types or {}).items():
        data["types"][name] = row
    for name, patch in (type_patches or {}).items():
        data["types"][name].update(patch)
    if supplies:
        data.setdefault("supplies", {}).update(supplies)
    for name, patch in (tech_patches or {}).items():
        data["techs"][name].update(patch)
    for name, row in (extra_techs or {}).items():
        data["techs"][name] = row
    if civs is not None:
        data["civilizations"] = civs
    return Rules.from_dict(data)


def _land_water_supply_rules(*, civs: dict[str, dict] | None = None) -> Rules:
    return _rules(
        rates={"food": 0.50},
        extra_types={
            "fish_trap": {
                "hp": 50,
                "footprint": 1,
                "medium": "water",
                "cost": [0, 100, 0, 0],
                "seconds": 0.5,
                "age": 1,
            },
            "grove": {
                "hp": 60,
                "footprint": 1,
                "medium": "land",
                "cost": [0, 40, 0, 0],
                "seconds": 0.5,
                "age": 1,
            },
        },
        type_patches={"farm": {"seconds": 0.5}},
        supplies={"fish_trap": ["food", 715], "grove": ["wood", 100]},
        tech_patches={"feudal": {"requires": [], "seconds": 1.0, "cost": [0, 0, 0, 0]}},
        extra_techs={
            "horse_collar": {
                "producer": "mill",
                "age": 1,
                "seconds": 0.5,
                "cost": [50, 50, 0, 0],
                "supplies": {"farm": 75},
            },
            "heavy_plow": {
                "producer": "mill",
                "age": 1,
                "requires": ["horse_collar"],
                "seconds": 0.5,
                "cost": [75, 75, 0, 0],
                "supplies": {"farm": 125},
            },
            "deep_traps": {
                "producer": "dock",
                "age": 1,
                "seconds": 0.5,
                "cost": [0, 80, 40, 0],
                "supplies": {"fish_trap": 185},
            },
        },
        civs=civs,
    )


class TriggerAndSuppliesValidationTests(unittest.TestCase):
    def test_neutral_export_fingerprint_summary_and_session_unchanged(self):
        ref = Rules.load()
        std = Rules.load(STANDARD)
        self.assertEqual(ref.fingerprint, REFERENCE_FINGERPRINT)
        self.assertEqual(std.fingerprint, STANDARD_FINGERPRINT)

        ref_export = ref.export()
        std_export = std.export()
        for key in ("on_research", "starting_supplies"):
            self.assertNotIn(key, json.dumps(ref_export))
            for civ_row in std_export["civilizations"].values():
                self.assertNotIn(key, civ_row)

        # Explicit empty on_research / starting_supplies are neutral and omitted on export.
        with_empty = deepcopy(std_export)
        with_empty["civilizations"]["agrarian"]["on_research"] = {}
        with_empty["civilizations"]["agrarian"]["starting_supplies"] = {}
        reloaded = Rules.from_dict(with_empty)
        self.assertEqual(reloaded.fingerprint, STANDARD_FINGERPRINT)
        self.assertEqual(reloaded.export(), std_export)
        self.assertNotIn("on_research", reloaded.export()["civilizations"]["agrarian"])
        self.assertNotIn("starting_supplies", reloaded.export()["civilizations"]["agrarian"])

        # Session and referee summary contain neither field when unused.
        scenario = {
            "schema": "sim.scenario.v1",
            "map": {"width": 20, "height": 14},
            "hz": 4,
            "limit_s": 30,
            "slots": [{"id": 1, "civ": "agrarian", "age": 3, "stock": list(BUDGET)}],
            "units": [
                {"label": "tc", "owner": 1, "kind": "town_center", "pos": [6, 7]},
                {"label": "v", "owner": 1, "kind": "villager", "pos": [8.2, 7.0]},
            ],
            "nodes": [],
            "orders": [],
        }
        s = Session.scenario(scenario, rules=std, manual=[1], seed=3)
        s.step({1: []})
        blob = s.dumps()
        summary = json.dumps(s.referee_report())
        self.assertNotIn(b"on_research", blob)
        self.assertNotIn(b"starting_supplies", blob)
        self.assertNotIn("on_research", summary)
        self.assertNotIn("starting_supplies", summary)
        self.assertEqual(s.observe(1).techs, ())

    def test_round_trip_order_invariance_and_extends_reference(self):
        eff_feudal = [{"targets": ["villager"], "multiply": {"work_multiplier": 1.15}, "add": {"hp": 5}}]
        eff_castle = [{"targets": ["villager"], "multiply": {"work_multiplier": 1.1}}]
        r1 = _land_water_supply_rules(
            civs={
                "artisan": {
                    "on_research": {"feudal": eff_feudal, "castle_age": eff_castle},
                    "starting_supplies": {"fish_trap": 900, "farm": 250},
                }
            }
        )
        r2 = _land_water_supply_rules(
            civs={
                "artisan": {
                    "on_research": {"castle_age": eff_castle, "feudal": eff_feudal},
                    "starting_supplies": {"farm": 250, "fish_trap": 900},
                }
            }
        )
        self.assertEqual(r1.fingerprint, r2.fingerprint)
        exported = r1.export()
        civ_out = exported["civilizations"]["artisan"]
        self.assertIsInstance(civ_out["on_research"], dict)
        self.assertEqual(list(civ_out["on_research"]), ["castle_age", "feudal"])
        self.assertEqual(civ_out["starting_supplies"], {"farm": 250, "fish_trap": 900})

        # Both direct dict and JSON round-trip preserve export and fingerprint identically.
        direct = Rules.from_dict(exported)
        via_json = Rules.from_dict(json.loads(json.dumps(exported)))
        self.assertEqual(direct.fingerprint, r1.fingerprint)
        self.assertEqual(via_json.fingerprint, r1.fingerprint)
        self.assertEqual(via_json.export(), exported)

        # extends: "reference" also loads and validates both fields cleanly.
        ext = Rules.from_dict({
            "schema": "sim.rules.v1",
            "label": "ext-trigger-and-supply",
            "extends": "reference",
            "civilizations": {
                "artisan": {
                    "on_research": {"feudal": eff_feudal},
                    "starting_supplies": {"farm": 240},
                }
            },
        })
        types, _, _, supplies, _, _ = ext.profile("artisan", ["feudal"])
        self.assertEqual(types["villager"].hp, 30)
        self.assertAlmostEqual(types["villager"].work_multiplier, 1.15)
        self.assertEqual(supplies["farm"], ("food", 240))

    def test_rejects_invalid_on_research_configs(self):
        valid_eff = [{"targets": ["villager"], "add": {"hp": 5}}]

        for bad in (None, [], [["feudal", valid_eff]], "feudal", 123, True):
            with self.subTest(bad_container=bad):
                with self.assertRaises(ValueError):
                    _rules(civs={"bad": {"on_research": bad}})

        bad_maps = [
            {"": valid_eff},
            {123: valid_eff},
            {"nonexistent_tech": valid_eff},
            {"villager": valid_eff},
            {"town_center": valid_eff},
            {"feudal": []},
            {"feudal": ()},
            {"feudal": None},
            {"feudal": {"targets": ["villager"], "add": {"hp": 5}}},
            {"feudal": ["not-a-dict"]},
            {"feudal": [{}]},
            {"feudal": [{"targets": ["villager"]}]},
            {"feudal": [{"targets": [], "add": {"hp": 5}}]},
            {"feudal": [{"targets": ["villager"], "add": {"hp": 5}, "extra": 1}]},
        ]
        for mapping in bad_maps:
            with self.subTest(bad_map=mapping):
                with self.assertRaises(ValueError):
                    _rules(civs={"bad": {"on_research": mapping}})

        # Disabled tech cannot carry an on_research trigger on the same civ.
        with self.assertRaises(ValueError):
            _rules(civs={"bad": {"disabled": ["fletching"], "on_research": {"fletching": valid_eff}}})

        bad_effects = [
            {"targets": ["ghost_unit"], "add": {"hp": 5}},
            {"targets": ["group:nonexistent"], "add": {"hp": 5}},
            {"targets": ["fletching"], "add": {"hp": 5}},
            {"targets": ["villager"], "add": {"work_multiplier": 0.1}},
            {"targets": ["knight"], "multiply": {"work_multiplier": 1.1}},
            {"targets": ["town_center"], "multiply": {"work_multiplier": 1.1}},
            {"targets": ["group:cavalry"], "multiply": {"work_multiplier": 1.1}},
            {"targets": ["fletching"], "multiply": {"work_multiplier": 1.1}},
            {"targets": ["villager"], "multiply": {"work_multiplier": 0}},
            {"targets": ["villager"], "multiply": {"work_multiplier": -1.0}},
            {"targets": ["villager"], "multiply": {"work_multiplier": True}},
            {"targets": ["villager"], "multiply": {"work_multiplier": float("nan")}},
            {"targets": ["villager"], "add": {"hp": -25}},
            {"targets": ["archer"], "multiply": {"accuracy": 2.0}},
        ]
        for eff in bad_effects:
            with self.subTest(bad_effect=eff):
                with self.assertRaises(ValueError):
                    _rules(civs={"bad": {"on_research": {"feudal": [eff]}}})

        # Duplicate technology in profile(civ, researched) is rejected.
        rules = _rules(civs={"artisan": {"on_research": {"feudal": valid_eff}}})
        with self.assertRaises(ValueError):
            rules.profile("artisan", ["feudal", "feudal"])

    def test_rejects_invalid_starting_supplies_configs(self):
        # Bad containers and malformed pair rows.
        for bad in (None, "farm", 123, True, False, ["farm"], [["farm"]], [["farm", 250, 1]], [123]):
            with self.subTest(bad_container=bad):
                with self.assertRaises(ValueError):
                    _land_water_supply_rules(civs={"bad": {"starting_supplies": bad}})

        # Duplicate keys in pair list.
        for dup in ([("farm", 200), ("farm", 250)], [["farm", 200], ["farm", 200]]):
            with self.subTest(duplicate=dup):
                with self.assertRaises(ValueError):
                    _land_water_supply_rules(civs={"bad": {"starting_supplies": dup}})

        # Unknown building or wrong target (non-supply structure, unit, tech, group, resource).
        for target in (
            "",
            123,
            "unknown_field",
            "house",
            "town_center",
            "mill",
            "dock",
            "villager",
            "fishing_ship",
            "feudal",
            "horse_collar",
            "group:building",
            "food",
        ):
            with self.subTest(bad_target=target):
                with self.assertRaises(ValueError):
                    _land_water_supply_rules(civs={"bad": {"starting_supplies": {target: 250}}})

        # Disabled supply building on the same civilization.
        with self.assertRaises(ValueError):
            _land_water_supply_rules(
                civs={"bad": {"disabled": ["farm"], "starting_supplies": {"farm": 250}}}
            )

        # Non-positive integers, booleans, floats, strings, None, or [resource, amount] lists.
        for bad_amount in (0, -1, -175, True, False, 250.0, 250.5, float("nan"), float("inf"), "250", None, ["food", 250]):
            with self.subTest(bad_amount=bad_amount):
                with self.assertRaises(ValueError):
                    _land_water_supply_rules(civs={"bad": {"starting_supplies": {"farm": bad_amount}}})


class ProfileAndRuntimeBehaviorTests(unittest.TestCase):
    def test_profile_order_general_tech_before_civ_trigger_and_isolation(self):
        rules = _rules(
            extra_techs={
                "loom": {
                    "producer": "town_center",
                    "age": 1,
                    "seconds": 2.0,
                    "cost": [0, 0, 50, 0],
                    "effects": [{"targets": ["villager"], "add": {"hp": 15}}],
                },
            },
            civs={
                "hardy": {
                    "effects": [{"targets": ["villager"], "multiply": {"work_multiplier": 1.1}}],
                    "on_research": {
                        # Applied AFTER loom's general +15 hp:
                        # (25 + 15) * 1.25 = 50, NOT floor(25 * 1.25 + 0.5) + 15 = 46.
                        "loom": [
                            {"targets": ["villager"], "multiply": {"hp": 1.25, "work_multiplier": 1.2}},
                            {"targets": ["villager"], "add": {"hp": 4}},
                        ],
                        "feudal": [
                            {"targets": ["castle_age"], "cost": {"food": 0.75}, "multiply": {"seconds": 0.5}},
                        ],
                    },
                },
                "plain": {},
            },
        )
        types0, techs0, *_ = rules.profile("hardy", ())
        self.assertEqual(types0["villager"].hp, 25)
        self.assertAlmostEqual(types0["villager"].work_multiplier, 1.1)
        self.assertEqual(techs0["castle_age"].cost, (800, 0, 200, 0))
        self.assertEqual(techs0["castle_age"].seconds, 160)

        types1, techs1, *_ = rules.profile("hardy", ("loom", "feudal"))
        self.assertEqual(types1["villager"].hp, 54)  # (25 + 15) * 1.25 + 4
        self.assertAlmostEqual(types1["villager"].work_multiplier, 1.1 * 1.2)
        self.assertEqual(techs1["castle_age"].cost, (600, 0, 200, 0))
        self.assertEqual(techs1["castle_age"].seconds, 80.0)

        for other in ("plain", ""):
            otypes, otechs, *_ = rules.profile(other, ("loom", "feudal"))
            self.assertEqual(otypes["villager"].hp, 40)
            self.assertEqual(otypes["villager"].work_multiplier, 1.0)
            self.assertEqual(otechs["castle_age"].cost, (800, 0, 200, 0))
            self.assertEqual(otechs["castle_age"].seconds, 160)

        self.assertEqual(rules.types["villager"].hp, 25)
        self.assertEqual(rules.types["villager"].work_multiplier, 1.0)

    def test_high_starting_age_applies_once_without_duplication(self):
        rules = _rules(
            tech_patches={"imperial": {"requires": [], "seconds": 1.0, "cost": [0, 0, 0, 0]}},
            civs={
                "era_workers": {
                    "on_research": {
                        "feudal": [{"targets": ["villager"], "add": {"hp": 5}, "multiply": {"work_multiplier": 1.1}}],
                        "castle_age": [{"targets": ["villager"], "add": {"hp": 10}, "multiply": {"work_multiplier": 1.2}}],
                        "imperial": [{"targets": ["villager"], "add": {"hp": 20}, "multiply": {"work_multiplier": 1.25}}],
                    },
                },
                "bystander": {},
            },
        )
        w = World(
            Grid.plain(32, 16),
            [
                Slot(1, team=1, civ="era_workers", age=1, stock=BUDGET),
                Slot(2, team=1, civ="era_workers", age=2, stock=BUDGET),
                Slot(3, team=2, civ="era_workers", age=3, stock=BUDGET),
                Slot(4, team=2, civ="bystander", age=3, stock=BUDGET),
            ],
            rules=rules,
            hz=4,
            limit_s=60,
        )
        self.assertEqual(w.players[1].techs, [])
        self.assertEqual(w.players[1].types["villager"].hp, 25)
        self.assertEqual(w.players[1].types["villager"].work_multiplier, 1.0)

        self.assertEqual(w.players[2].techs, ["feudal"])
        self.assertEqual(w.players[2].types["villager"].hp, 30)
        self.assertAlmostEqual(w.players[2].types["villager"].work_multiplier, 1.1)

        self.assertEqual(w.players[3].techs, ["feudal", "castle_age"])
        self.assertEqual(w.players[3].types["villager"].hp, 40)
        self.assertAlmostEqual(w.players[3].types["villager"].work_multiplier, 1.1 * 1.2)

        self.assertEqual(w.players[4].techs, [])
        self.assertEqual(w.players[4].types["villager"].hp, 25)
        self.assertEqual(w.players[4].types["villager"].work_multiplier, 1.0)

        # Seat 3 spawns a damaged villager (50% HP = 20/40) and researches imperial in-game.
        tc3 = w.spawn(3, "town_center", (8, 8))
        v3 = w.spawn(3, "villager", (11.5, 8.0), hp=20)
        self.assertEqual(w.issue({3: [Order(tc3, "research", item="imperial")]})[0][2], "")
        for _ in range(4):
            w.step()
        self.assertEqual(w.players[3].age, 4)
        self.assertEqual(w.players[3].techs, ["feudal", "castle_age", "imperial"])
        self.assertEqual(w.players[3].types["villager"].hp, 60)
        self.assertAlmostEqual(w.players[3].types["villager"].work_multiplier, 1.1 * 1.2 * 1.25)
        self.assertEqual(w.units[v3].hp, 30)
        audit(w)

        # Age tech that ALREADY has a general effect + civ trigger is still recorded & applied only once.
        hybrid = _rules(
            tech_patches={"feudal": {"effects": [{"targets": ["villager"], "add": {"hp": 5}}]}},
            civs={
                "hybrid_civ": {
                    "on_research": {"feudal": [{"targets": ["villager"], "multiply": {"hp": 1.2}}]}
                }
            },
        )
        w2 = World(Grid.plain(12, 12), [Slot(1, civ="hybrid_civ", age=2, stock=BUDGET)], rules=hybrid, hz=1)
        self.assertEqual(w2.players[1].techs, ["feudal"])
        self.assertEqual(w2.players[1].types["villager"].hp, 36)  # (25 + 5) * 1.2
        audit(w2)

    def test_runtime_clock_hp_ratio_and_work_multiplier_tick_boundary(self):
        rules = _rules(
            rates={"food": 0.40},
            tech_patches={"feudal": {"requires": [], "seconds": 1.0, "cost": [0, 0, 0, 0]}},
            civs={
                "speedy": {
                    "on_research": {
                        "feudal": [
                            {"targets": ["villager"], "multiply": {"work_multiplier": 1.5}, "add": {"hp": 15}},
                        ],
                    },
                },
                "steady": {},
            },
        )
        w = World(
            Grid.plain(28, 16),
            [
                Slot(1, team=1, civ="speedy", age=1, stock=BUDGET),
                Slot(2, team=2, civ="steady", age=1, stock=BUDGET),
            ],
            rules=rules,
            hz=4,
            limit_s=60,
        )
        tc1 = w.spawn(1, "town_center", (6, 8))
        v1 = w.spawn(1, "villager", (8.2, 8.0), hp=10)
        n1 = w.resource("food", (8.8, 8.0), 80)

        tc2 = w.spawn(2, "town_center", (20, 8))
        v2 = w.spawn(2, "villager", (22.2, 8.0), hp=10)
        n2 = w.resource("food", (22.8, 8.0), 80)

        receipts = w.issue({
            1: [Order(tc1, "research", item="feudal"), Order(v1, "gather", w.resource_handle(1, n1))],
            2: [Order(tc2, "research", item="feudal"), Order(v2, "gather", w.resource_handle(2, n2))],
        })
        self.assertTrue(all(reason == "" for _, _, reason in receipts))

        for _ in range(3):
            w.step()
        self.assertEqual(w.players[1].age, 1)
        self.assertEqual(w.units[v1].hp, 10)
        self.assertEqual(w.units[v1].work, 3 * 400_000)

        # Tick 4: gather runs BEFORE produce -> 4 * 400_000; produce completes feudal at tick 4.
        w.step()
        self.assertEqual(w.players[1].age, 2)
        self.assertEqual(w.players[2].age, 2)
        self.assertEqual(w.ages[1][2], 4)
        self.assertEqual(w.ages[2][2], 4)
        self.assertEqual(w.units[v1].hp, 16)
        self.assertEqual(w.units[v2].hp, 10)
        self.assertEqual(w.units[v1].work, 4 * 400_000)
        self.assertEqual(w.units[v2].work, 4 * 400_000)

        # Tick 5: seat 1 gathers at 1.5x (600_000/tick), seat 2 stays at 1.0x (400_000/tick).
        w.step()
        self.assertEqual(w.units[v1].work, 4 * 400_000 + 600_000)
        self.assertEqual(w.units[v2].work, 5 * 400_000)
        audit(w)

    def test_starting_supplies_coexistence_construction_research_and_renew(self):
        rules = _land_water_supply_rules(
            civs={
                "land_civ": {"starting_supplies": {"farm": 260, "grove": 140}},
                "sea_civ": {"starting_supplies": {"fish_trap": 1000}},
                "plain_civ": {},
            }
        )
        # Profile isolation & tech stacking order: starting_supplies first, then tech increments.
        self.assertEqual(rules.profile("land_civ")[3], {"farm": ("food", 260), "fish_trap": ("food", 715), "grove": ("wood", 140)})
        self.assertEqual(rules.profile("sea_civ")[3], {"farm": ("food", 175), "fish_trap": ("food", 1000), "grove": ("wood", 100)})
        self.assertEqual(rules.profile("plain_civ")[3], {"farm": ("food", 175), "fish_trap": ("food", 715), "grove": ("wood", 100)})
        self.assertEqual(rules.profile("")[3], {"farm": ("food", 175), "fish_trap": ("food", 715), "grove": ("wood", 100)})

        self.assertEqual(
            rules.profile("land_civ", ("horse_collar", "heavy_plow"))[3]["farm"],
            ("food", 460),
        )
        self.assertEqual(
            rules.profile("sea_civ", ("deep_traps",))[3]["fish_trap"],
            ("food", 1185),
        )
        self.assertEqual(dict(rules.supplies), {"farm": ("food", 175), "fish_trap": ("food", 715), "grove": ("wood", 100)})

        # Live world with 3 coexisting civs: build land farm + shoreline water fish_trap, research, rebuild.
        w = World(
            Grid.plain(44, 22, water_y=12),
            [
                Slot(1, team=1, civ="land_civ", age=1, stock=BUDGET),
                Slot(2, team=1, civ="sea_civ", age=1, stock=BUDGET),
                Slot(3, team=2, civ="plain_civ", age=1, stock=BUDGET),
            ],
            rules=rules,
            hz=4,
            limit_s=120,
        )
        # Seat 1 (land_civ) builds a farm & grove; Seat 2 (sea_civ) builds a water fish_trap (via fishing_ship) & farm;
        # Seat 3 (plain_civ) builds a farm & water fish_trap (via fishing_ship).
        mill1 = w.spawn(1, "mill", (5, 7))
        v1 = w.spawn(1, "villager", (7.5, 7.5))
        v1_wood = w.spawn(1, "villager", (11.5, 7.5))

        w.spawn(2, "mill", (18, 7))
        dock2 = w.spawn(2, "dock", (18.5, 13.5))
        s2_a = w.spawn(2, "fishing_ship", (21.5, 13.5))
        v2_land = w.spawn(2, "villager", (20.5, 7.5))

        w.spawn(3, "mill", (29, 7))
        v3_land = w.spawn(3, "villager", (31.5, 7.5))
        s3_a = w.spawn(3, "fishing_ship", (32.5, 13.5))

        receipts = w.issue({
            1: [
                Order(v1, "build", point=(9, 8), item="farm"),
                Order(v1_wood, "build", point=(12.5, 7.5), item="grove"),
            ],
            2: [
                Order(s2_a, "build", point=(21.5, 12.5), item="fish_trap"),
                Order(v2_land, "build", point=(22, 8), item="farm"),
            ],
            3: [
                Order(v3_land, "build", point=(33, 8), item="farm"),
                Order(s3_a, "build", point=(32.5, 12.5), item="fish_trap"),
            ],
        })
        self.assertTrue(all(reason == "" for _, _, reason in receipts), receipts)

        # Let villagers and fishing ships finish foundations (0.5s = 2 ticks plus short approach) and auto-gather.
        for _ in range(10):
            w.step()

        def fields_of(owner, kind):
            return [u for u in w.units.values() if u.owner == owner and u.kind == kind and not u.builders_needed]

        f1_a = fields_of(1, "farm")[0]
        g1 = fields_of(1, "grove")[0]
        t2_a = fields_of(2, "fish_trap")[0]
        f2_a = fields_of(2, "farm")[0]
        f3_a = fields_of(3, "farm")[0]
        t3_a = fields_of(3, "fish_trap")[0]

        self.assertEqual(w.nodes[f1_a.resource_id].kind, "food")
        self.assertEqual(w.nodes[f1_a.resource_id].amount + w.units[v1].cargo, 260)
        self.assertEqual(w.nodes[g1.resource_id].kind, "wood")
        self.assertEqual(w.nodes[g1.resource_id].amount + w.units[v1_wood].cargo, 140)
        self.assertEqual(w.nodes[t2_a.resource_id].kind, "food")
        self.assertEqual(w.nodes[t2_a.resource_id].medium, "water")
        self.assertEqual(w.units[s2_a].order.verb, "gather")
        self.assertGreater(w.units[s2_a].cargo, 0)
        self.assertEqual(w.players[2].totals.get("delivered", (0, 0, 0, 0))[0], 0)
        self.assertEqual(w.nodes[t2_a.resource_id].amount + w.units[s2_a].cargo, 1000)
        self.assertEqual(w.nodes[f2_a.resource_id].amount + w.units[v2_land].cargo, 175)
        self.assertEqual(w.nodes[f3_a.resource_id].amount + w.units[v3_land].cargo, 175)
        self.assertEqual(w.units[s3_a].order.verb, "gather")
        self.assertGreater(w.units[s3_a].cargo, 0)
        self.assertEqual(w.players[3].totals.get("delivered", (0, 0, 0, 0))[0], 0)
        self.assertEqual(w.nodes[t3_a.resource_id].amount + w.units[s3_a].cargo, 715)

        # Research horse_collar on seat 1 (+75 -> 335) and deep_traps on seat 2 (+185 -> 1185).
        receipts = w.issue({
            1: [Order(mill1, "research", item="horse_collar")],
            2: [Order(dock2, "research", item="deep_traps")],
        })
        self.assertTrue(all(reason == "" for _, _, reason in receipts), receipts)
        for _ in range(3):
            w.step()
        self.assertIn("horse_collar", w.players[1].techs)
        self.assertIn("deep_traps", w.players[2].techs)

        # Build a second field for each seat after research; old fields keep prior total, new fields get upgraded totals.
        v1_b = w.spawn(1, "villager", (7.5, 4.0))
        s2_b = w.spawn(2, "fishing_ship", (24.5, 13.5))
        s3_b = w.spawn(3, "fishing_ship", (35.5, 13.5))
        receipts = w.issue({
            1: [Order(v1_b, "build", point=(9, 4), item="farm")],
            2: [Order(s2_b, "build", point=(24.5, 12.5), item="fish_trap")],
            3: [Order(s3_b, "build", point=(35.5, 12.5), item="fish_trap")],
        })
        self.assertTrue(all(reason == "" for _, _, reason in receipts), receipts)
        for _ in range(10):
            w.step()

        f1_b = next(u for u in fields_of(1, "farm") if u.id != f1_a.id)
        t2_b = next(u for u in fields_of(2, "fish_trap") if u.id != t2_a.id)
        t3_b = next(u for u in fields_of(3, "fish_trap") if u.id != t3_a.id)

        self.assertEqual(w.players[2].totals.get("delivered", (0, 0, 0, 0))[0], 0)
        self.assertEqual(w.players[3].totals.get("delivered", (0, 0, 0, 0))[0], 0)
        self.assertEqual(w.nodes[f1_b.resource_id].amount + w.units[v1_b].cargo, 335)
        self.assertEqual(w.units[s2_b].order.verb, "gather")
        self.assertGreater(w.units[s2_b].cargo, 0)
        self.assertEqual(w.nodes[t2_b.resource_id].amount + w.units[s2_b].cargo, 1185)
        self.assertEqual(w.units[s3_b].order.verb, "gather")
        self.assertGreater(w.units[s3_b].cargo, 0)
        self.assertEqual(w.nodes[t3_b.resource_id].amount + w.units[s3_b].cargo, 715)
        self.assertEqual(w.nodes[t2_a.resource_id].amount + w.units[s2_a].cargo, 1000)
        self.assertEqual(w.nodes[t3_a.resource_id].amount + w.units[s3_a].cargo, 715)

        # Verify renew refills a spent field to the civ's starting_supplies + researched tech increment.
        small = _land_water_supply_rules(
            civs={"tiny_land": {"starting_supplies": {"farm": 2}}}
        )
        w_renew = World(Grid.plain(20, 14), [Slot(1, civ="tiny_land", age=1, stock=BUDGET)], rules=small, hz=4, limit_s=60)
        w_renew.spawn(1, "town_center", (5, 7))
        mill_r = w_renew.spawn(1, "mill", (10, 7))
        farm_r = w_renew.spawn(1, "farm", (8, 7))
        v_r = w_renew.spawn(1, "villager", (8.0, 6.2))
        self.assertEqual(w_renew.nodes[w_renew.units[farm_r].resource_id].amount, 2)
        h_farm = w_renew.resource_handle(1, w_renew.units[farm_r].resource_id)
        w_renew.issue({1: [Order(v_r, "gather", h_farm), Order(mill_r, "research", item="horse_collar")]})
        for _ in range(40):
            w_renew.step()
            if w_renew.nodes[w_renew.units[farm_r].resource_id].amount == 0 and w_renew.units[v_r].order.verb == "idle":
                break
        self.assertEqual(w_renew.nodes[w_renew.units[farm_r].resource_id].amount, 0)
        self.assertIn("horse_collar", w_renew.players[1].techs)
        self.assertEqual(w_renew.issue({1: [Order(v_r, "renew", target=farm_r)]})[0][2], "")
        for _ in range(10):
            w_renew.step()
        # Renewed amount = 2 (starting_supplies) + 75 (horse_collar) = 77.
        self.assertEqual(w_renew.nodes[w_renew.units[farm_r].resource_id].amount + w_renew.units[v_r].cargo, 77)
        audit(w)
        audit(w_renew)


class SessionReplayAndForkTests(unittest.TestCase):
    def test_multiseat_research_starting_supplies_session_replay_and_fork(self):
        rules = _land_water_supply_rules(
            civs={
                "north": {
                    "starting_supplies": {"farm": 250},
                    "on_research": {
                        "feudal": [
                            {"targets": ["villager"], "multiply": {"work_multiplier": 1.5}, "add": {"hp": 10}},
                        ],
                        "horse_collar": [
                            {"targets": ["villager"], "multiply": {"hp": 1.2}},
                        ],
                    },
                },
                "south": {
                    "starting_supplies": {"fish_trap": 950},
                    "on_research": {
                        "feudal": [{"targets": ["villager"], "add": {"hp": 5}}],
                        "castle_age": [{"targets": ["villager"], "multiply": {"work_multiplier": 1.25}}],
                        "deep_traps": [{"targets": ["fishing_ship"], "multiply": {"work_multiplier": 1.2}}],
                    },
                },
                "neutral": {},
            },
        )
        scenario = {
            "schema": "sim.scenario.v1",
            "map": {"width": 40, "height": 20, "water_y": 12},
            "hz": 4,
            "limit_s": 90,
            "slots": [
                {"id": 1, "team": 1, "civ": "north", "age": 1, "stock": list(BUDGET)},
                {"id": 2, "team": 1, "civ": "south", "age": 3, "stock": list(BUDGET)},
                {"id": 3, "team": 2, "civ": "neutral", "age": 1, "stock": list(BUDGET)},
            ],
            "units": [
                {"label": "tc1", "owner": 1, "kind": "town_center", "pos": [5, 7]},
                {"label": "mill1", "owner": 1, "kind": "mill", "pos": [10, 7]},
                {"label": "v1", "owner": 1, "kind": "villager", "pos": [7.5, 7.0], "hp": 10},
                {"label": "v1_b", "owner": 1, "kind": "villager", "pos": [7.5, 4.0]},
                {"label": "tc2", "owner": 2, "kind": "town_center", "pos": [18, 7]},
                {"label": "dock2", "owner": 2, "kind": "dock", "pos": [18.5, 13.5]},
                {"label": "v2", "owner": 2, "kind": "villager", "pos": [21.5, 11.2]},
                {"label": "s2", "owner": 2, "kind": "fishing_ship", "pos": [21.5, 13.5]},
                {"label": "s2_b", "owner": 2, "kind": "fishing_ship", "pos": [23.5, 13.5]},
                {"label": "tc3", "owner": 3, "kind": "town_center", "pos": [32, 7]},
                {"label": "v3", "owner": 3, "kind": "villager", "pos": [34.5, 7.0]},
            ],
            "nodes": [
                {"label": "f1", "kind": "food", "pos": [8.2, 7.0], "amount": 80},
                {"label": "f3", "kind": "food", "pos": [35.2, 7.0], "amount": 80},
            ],
            "orders": [
                {"owner": 1, "actor": "v1", "verb": "gather", "target": "f1"},
                {"owner": 1, "actor": "tc1", "verb": "research", "item": "feudal"},
                {"owner": 1, "actor": "v1_b", "verb": "build", "point": [9, 4], "item": "farm"},
                {"owner": 2, "actor": "dock2", "verb": "research", "item": "deep_traps"},
                {"owner": 2, "actor": "s2", "verb": "build", "point": [21.5, 12.5], "item": "fish_trap"},
                {"owner": 3, "actor": "v3", "verb": "gather", "target": "f3"},
                {"owner": 3, "actor": "tc3", "verb": "research", "item": "feudal"},
            ],
        }

        s = Session.scenario(scenario, rules=rules, manual=[1, 2, 3], seed=19, interval=0.25)
        # Seat 2 starts at age 3 with feudal (+5 hp -> 30) and castle_age (1.25x work) already active.
        self.assertEqual(s.observe(2).techs, ("feudal", "castle_age"))
        v2_init = next(u for u in s.observe(2).own if u.kind == "villager")
        self.assertEqual(v2_init.hp, 30)
        s2_id, s2_b_id = (
            u.id for u in sorted(
                (u for u in s.observe(2).own if u.kind == "fishing_ship"),
                key=lambda u: u.pos[0],
            )
        )

        # Step 2 ticks (mid-research for seat 1 & 3 feudal; seat 2 finishes fish_trap in plan() then deep_traps in produce()).
        for _ in range(2):
            s.step({1: [], 2: [], 3: []})
        mid_turn = s.turn.index
        self.assertEqual(s.observe(1).age, 1)
        self.assertIn("deep_traps", s.observe(2).techs)
        self.assertAlmostEqual(s._world.players[2].types["fishing_ship"].work_multiplier, 1.2)
        trap2_mid = next(u for u in s._world.units.values() if u.owner == 2 and u.kind == "fish_trap")
        self.assertEqual(trap2_mid.builders_needed, 0)
        self.assertEqual(s._world.nodes[trap2_mid.resource_id].amount, 950)
        self.assertEqual(s._world.units[s2_id].order.verb, "gather")

        # Complete feudal on tick 4, then queue horse_collar on seat 1.
        for _ in range(2):
            s.step({1: [], 2: [], 3: []})
        self.assertEqual(s.observe(1).age, 2)
        self.assertEqual(s.observe(3).age, 2)
        mill1 = next(u.id for u in s.observe(1).own if u.kind == "mill")
        s.step({1: [Order(mill1, "research", item="horse_collar")], 2: [], 3: []})
        self.assertEqual([(r.accepted, r.reason) for r in s.receipts(1)], [(True, "")])

        # Step through horse_collar, build completion, and post-research farm construction.
        for _ in range(10):
            s.step({1: [], 2: [], 3: []})

        # Seat 1: feudal (+10 -> 35) then horse_collar (*1.2 -> 42); damaged v1 10/25 -> 14/35 -> 16.8/42.
        self.assertEqual(s._world.players[1].types["villager"].hp, 42)
        self.assertAlmostEqual(s._world.players[1].types["villager"].work_multiplier, 1.5)
        self.assertEqual(s._world.players[1].supplies["farm"], ("food", 325))
        # Seat 2: first fish_trap finished in plan() on tick 2 before produce() finished deep_traps -> 950,
        # then s2 auto-gathered from it at 1.2x work_multiplier; deep_traps raised seat 2's fish_trap supply to 1135.
        trap2 = next(u for u in s._world.units.values() if u.owner == 2 and u.kind == "fish_trap")
        self.assertEqual(s._world.players[2].totals.get("delivered", (0, 0, 0, 0))[0], 0)
        self.assertEqual(s._world.units[s2_id].order.verb, "gather")
        self.assertGreater(s._world.units[s2_id].cargo, 0)
        self.assertEqual(s._world.nodes[trap2.resource_id].amount + s._world.units[s2_id].cargo, 950)
        self.assertEqual(s._world.players[2].supplies["fish_trap"], ("food", 1135))
        # Seat 3: neutral civ stays 25 HP, 1.0x work, default 175/715 supplies.
        self.assertEqual(s._world.players[3].types["villager"].hp, 25)
        self.assertEqual(s._world.players[3].types["villager"].work_multiplier, 1.0)
        self.assertEqual(s._world.players[3].supplies["farm"], ("food", 175))
        self.assertEqual(s._world.players[3].supplies["fish_trap"], ("food", 715))

        # Seat 1 builds a second farm AFTER horse_collar (-> 325) and seat 2 builds a second fish_trap AFTER deep_traps (-> 1135).
        v1_b = next(u.id for u in s.observe(1).own if u.kind == "villager" and u.hp == 42)
        s.step({
            1: [Order(v1_b, "build", point=(6, 4), item="farm")],
            2: [Order(s2_b_id, "build", point=(23.5, 12.5), item="fish_trap")],
            3: [],
        })
        self.assertEqual([(r.accepted, r.reason) for r in s.receipts(1)], [(True, "")])
        self.assertEqual([(r.accepted, r.reason) for r in s.receipts(2)], [(True, "")])
        for _ in range(10):
            s.step({1: [], 2: [], 3: []})

        farms1 = sorted(
            (u for u in s._world.units.values() if u.owner == 1 and u.kind == "farm" and not u.builders_needed),
            key=lambda u: u.id,
        )
        traps2 = sorted(
            (u for u in s._world.units.values() if u.owner == 2 and u.kind == "fish_trap" and not u.builders_needed),
            key=lambda u: u.id,
        )
        self.assertEqual(len(farms1), 2)
        self.assertEqual(len(traps2), 2)
        self.assertEqual(s._world.players[1].supplies["farm"], ("food", 325))
        self.assertGreater(s._world.nodes[farms1[1].resource_id].amount, 250)
        self.assertEqual(s._world.players[2].totals.get("delivered", (0, 0, 0, 0))[0], 0)
        self.assertGreater(s._world.units[s2_id].cargo, 0)
        self.assertGreater(s._world.units[s2_b_id].cargo, 0)
        self.assertEqual(s._world.nodes[traps2[0].resource_id].amount + s._world.units[s2_id].cargo, 950)
        self.assertEqual(s._world.nodes[traps2[1].resource_id].amount + s._world.units[s2_b_id].cargo, 1135)
        self.assertEqual(
            s._world.players[2].totals["collected"][0],
            s._world.units[s2_id].cargo + s._world.units[s2_b_id].cargo,
        )

        # Save, verify, full replay, reload lockstep, and mid-research fork.
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "trigger_and_supplies_match.json"
            digest = s.save(path)
            self.assertEqual(Session.verify(path, expected=digest), s.turn)
            frames = Session.replay(path, 1, expected=digest)
            self.assertEqual(frames[-1].view, s.observe(1))
            frames_2 = Session.replay(path, 2, expected=digest)
            self.assertEqual(frames_2[-1].view, s.observe(2))

            rebuilt = Session.load(path, expected=digest)
            self.assertEqual(rebuilt.checksum, s.checksum)
            rebuilt.control(manual=(1, 2, 3))
            for _ in range(6):
                s.step({1: [], 2: [], 3: []})
                rebuilt.step({1: [], 2: [], 3: []})
            self.assertEqual(rebuilt.checksum, s.checksum)
            self.assertEqual(rebuilt.referee_report(), s.referee_report())
            self.assertGreater(
                s._world.players[1].totals["collected"][0],
                s._world.players[3].totals["collected"][0],
            )

            # Fork from mid-research turn: cancel feudal on branch B, keep completing on branch A.
            branch_a = Session.load(path, expected=digest, at=mid_turn)
            branch_b = branch_a.fork()
            branch_a.control(manual=(1, 2, 3))
            branch_b.control(manual=(1, 2, 3))
            tc1_mid = next(u.id for u in branch_b.observe(1).own if u.kind == "town_center")
            branch_a.step({1: [], 2: [], 3: []})
            branch_b.step({1: [Order(tc1_mid, "cancel")], 2: [], 3: []})
            for _ in range(5):
                branch_a.step({1: [], 2: [], 3: []})
                branch_b.step({1: [], 2: [], 3: []})

            self.assertEqual(branch_a.observe(1).age, 2)
            self.assertEqual(branch_a._world.players[1].types["villager"].hp, 35)
            self.assertAlmostEqual(branch_a._world.players[1].types["villager"].work_multiplier, 1.5)
            self.assertEqual(branch_a._world.players[1].supplies["farm"], ("food", 250))

            self.assertEqual(branch_b.observe(1).age, 1)
            self.assertEqual(branch_b._world.players[1].types["villager"].hp, 25)
            self.assertEqual(branch_b._world.players[1].types["villager"].work_multiplier, 1.0)
            self.assertEqual(branch_b._world.players[1].supplies["farm"], ("food", 250))
            self.assertEqual(report(branch_a._world)["players"]["1"]["age"], 2)
            self.assertEqual(report(branch_b._world)["players"]["1"]["age"], 1)


if __name__ == "__main__":
    unittest.main()
