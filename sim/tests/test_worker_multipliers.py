"""Synthetic tests for per-worker-kind work_multiplier rules, effects, and harvest stacking."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import fields
from fractions import Fraction
import json
from pathlib import Path
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.civilizations import Effect
from sim.economy import audit
from sim.harvest import Harvest, MICRO, default_config
from sim.rules import Spec
from sim.session import Session

STANDARD = Path(__file__).resolve().parents[1] / "standard.json"
REFERENCE_FINGERPRINT = "f78108ffa1e8861df764187050b287775558f6647a0fa1d6cd5e5069215e2fd4"


def _extended_rules(
    *,
    rates: dict[str, float] | None = None,
    type_patches: dict[str, dict] | None = None,
    techs: dict[str, dict] | None = None,
    civs: dict[str, dict] | None = None,
) -> Rules:
    data = Rules.load().export()
    data["label"] = "synthetic-worker-multipliers"
    if rates:
        data["rates"].update(rates)
    for name, patch in (type_patches or {}).items():
        data["types"][name].update(patch)
    for name, row in (techs or {}).items():
        data["techs"][name] = row
    if civs:
        data["civilizations"] = civs
    return Rules.from_dict(data)


class SpecAndEffectValidationTests(unittest.TestCase):
    def test_spec_field_order_default_and_neutral_export_stability(self):
        spec_fields = fields(Spec)
        # Preserve the original positional field when extending Spec.
        self.assertEqual([(f.name, f.default) for f in spec_fields[-2:]],
                         [("work_multiplier", 1.0), ("footprint_height", 0)])

        ref = Rules.load()
        self.assertEqual(ref.fingerprint, REFERENCE_FINGERPRINT)
        ref_export = ref.export()
        for row in ref_export["types"].values():
            self.assertNotIn("work_multiplier", row)

        # Explicit neutral 1.0 or int 1 on both gatherers and non-gatherers stays neutral and omitted.
        with_neutral = deepcopy(ref_export)
        with_neutral["types"]["villager"]["work_multiplier"] = 1.0
        with_neutral["types"]["fishing_ship"]["work_multiplier"] = 1
        with_neutral["types"]["knight"]["work_multiplier"] = 1.0
        with_neutral["types"]["town_center"]["work_multiplier"] = 1
        reloaded_neutral = Rules.from_dict(with_neutral)
        self.assertEqual(reloaded_neutral.fingerprint, REFERENCE_FINGERPRINT)
        self.assertEqual(reloaded_neutral.export(), ref_export)
        self.assertIs(type(reloaded_neutral.types["villager"].work_multiplier), float)
        self.assertIs(type(reloaded_neutral.types["fishing_ship"].work_multiplier), float)

        # Standard rules also omit neutral default and keep round-trip fingerprint identical.
        std = Rules.load(STANDARD)
        std_export = std.export()
        for row in std_export["types"].values():
            self.assertNotIn("work_multiplier", row)
        self.assertEqual(Rules.from_dict(json.loads(json.dumps(std_export))).fingerprint, std.fingerprint)

        # Non-default value exports, changes fingerprint, and round-trips through JSON.
        boosted = deepcopy(ref_export)
        boosted["types"]["villager"]["work_multiplier"] = 2
        boosted["types"]["fishing_ship"]["work_multiplier"] = 0.75
        rules_boosted = Rules.from_dict(boosted)
        self.assertNotEqual(rules_boosted.fingerprint, REFERENCE_FINGERPRINT)
        exported = rules_boosted.export()
        self.assertEqual(exported["types"]["villager"]["work_multiplier"], 2.0)
        self.assertIs(type(exported["types"]["villager"]["work_multiplier"]), float)
        self.assertEqual(exported["types"]["fishing_ship"]["work_multiplier"], 0.75)
        self.assertNotIn("work_multiplier", exported["types"]["knight"])
        reloaded = Rules.from_dict(json.loads(json.dumps(exported)))
        self.assertEqual(reloaded.fingerprint, rules_boosted.fingerprint)
        self.assertEqual(reloaded.export(), exported)

    def test_spec_rejects_invalid_values_and_non_gatherers(self):
        bad_values = [
            True,
            False,
            0,
            0.0,
            -0.0,
            -1,
            -0.25,
            float("nan"),
            float("inf"),
            float("-inf"),
            "1.25",
            None,
            [1.25],
            10**400,
        ]
        for bad in bad_values:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    Spec("worker", 25, speed=0.8, gathers=("food",), work_multiplier=bad)
                with self.assertRaises(ValueError):
                    Spec("soldier", 40, speed=1.0, work_multiplier=bad)

        # Non-default work_multiplier is strictly limited to real mobile gatherers.
        with self.assertRaises(ValueError):
            Spec("knight", 100, speed=1.35, work_multiplier=1.2)
        with self.assertRaises(ValueError):
            Spec("town_center", 2400, footprint=4, pop=0, work_multiplier=1.2)
        with self.assertRaises(ValueError):
            Spec("fake_depot", 500, footprint=2, pop=0, gathers=("food",), work_multiplier=1.2)

        # Real gatherers accept strictly positive finite floats (including < 1 and > 1).
        slow = Spec("slow_worker", 25, speed=0.8, gathers=("wood",), work_multiplier=0.5)
        fast = Spec("fast_ship", 60, speed=1.15, medium="water", gathers=("food",), work_multiplier=1.35)
        self.assertEqual(slow.work_multiplier, 0.5)
        self.assertEqual(fast.work_multiplier, 1.35)

    def test_effect_validation_multiply_only_and_gatherer_targets(self):
        # Effect.add rejects work_multiplier both via parse and direct construction.
        with self.assertRaises(ValueError):
            Effect.parse({"targets": ["villager"], "add": {"work_multiplier": 0.2}})
        direct_add = Effect(("villager",), add=(("work_multiplier", 0.2),))
        with self.assertRaises(ValueError):
            direct_add.changes(Rules.load().types["villager"])

        # Effect.multiply rejects invalid numbers and booleans.
        for bad in (True, False, 0, -1.0, float("nan"), float("inf"), float("-inf"), "1.1", None):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    Effect.parse({"targets": ["villager"], "multiply": {"work_multiplier": bad}})

        # Direct Effect with bool also fails.
        direct_bool = Effect(("villager",), multiply=(("work_multiplier", True),))
        with self.assertRaises(ValueError):
            direct_bool.changes(Rules.load().types["villager"])

        # Non-gatherer unit, building, tech, and mixed/non-gatherer groups are rejected at Rules build time.
        for targets, factor in (
            (["knight"], 1.2),
            (["knight"], 1.0),
            (["town_center"], 1.2),
            (["group:cavalry"], 1.15),
            (["group:ship"], 1.15),
            (["group:building"], 1.15),
            (["fletching"], 1.15),
        ):
            with self.subTest(targets=targets, factor=factor):
                with self.assertRaises(ValueError):
                    _extended_rules(
                        techs={
                            "bad_tech": {
                                "producer": "town_center",
                                "age": 1,
                                "seconds": 1,
                                "cost": [0, 0, 0, 0],
                                "effects": [{"targets": targets, "multiply": {"work_multiplier": factor}}],
                            }
                        }
                    )
                with self.assertRaises(ValueError):
                    _extended_rules(
                        civs={
                            "bad_civ": {
                                "effects": [{"targets": targets, "multiply": {"work_multiplier": factor}}],
                            }
                        }
                    )

        # Group targeting only gatherers (group:worker = villager + fishing_ship) is valid.
        r = _extended_rules(
            civs={"workers_union": {"effects": [{"targets": ["group:worker"], "multiply": {"work_multiplier": 1.1}}]}}
        )
        types, _, rates, _, _, _ = r.profile("workers_union")
        self.assertAlmostEqual(types["villager"].work_multiplier, 1.1)
        self.assertAlmostEqual(types["fishing_ship"].work_multiplier, 1.1)
        self.assertEqual(types["knight"].work_multiplier, 1.0)
        self.assertEqual(rates, dict(r.rates))


class WorkerMultiplierRuntimeTests(unittest.TestCase):
    def test_two_tech_stacking_preserves_cargo_capacity_and_exact_micro_work(self):
        # Synthetic base food rate = 0.40/s, hz = 4 -> 0.10 food per tick (400_000 micro-units/tick).
        # Base villager work_multiplier = 1.0; civ = 1.0;
        # tech_a: villager work_multiplier *= 1.25 (500_000 micro/tick), capacity *= 1.2 -> 12
        # tech_b: villager work_multiplier *= 1.20 (600_000 micro/tick), capacity *= 1.5 -> 18
        rules = _extended_rules(
            rates={"food": 0.40},
            techs={
                "tech_a": {
                    "producer": "town_center",
                    "age": 1,
                    "seconds": 1.0,
                    "cost": [0, 0, 0, 0],
                    "effects": [{"targets": ["villager"], "multiply": {"work_multiplier": 1.25, "capacity": 1.2}}],
                },
                "tech_b": {
                    "producer": "town_center",
                    "age": 1,
                    "seconds": 1.0,
                    "cost": [0, 0, 0, 0],
                    "requires": ["tech_a"],
                    "effects": [{"targets": ["villager"], "multiply": {"work_multiplier": 1.20, "capacity": 1.5}}],
                },
            },
        )
        w = World(Grid.plain(24, 16), [Slot(1)], rules=rules, hz=4, limit_s=120)
        tc = w.spawn(1, "town_center", (6, 8))
        # Adjacent to both TC and food node so delivery happens cleanly in 1 tick.
        v = w.spawn(1, "villager", (8.2, 8.0))
        node = w.resource("food", (8.8, 8.0), 100)
        h_node = w.resource_handle(1, node)
        self.assertEqual(w.issue({1: [Order(v, "gather", h_node)]})[0][2], "")

        # 3 ticks at 1.0x: 3 * 400_000 = 1_200_000 micro-units (0 whole units, threshold 4_000_000).
        for _ in range(3):
            w.step()
        self.assertEqual(w.units[v].work, 3 * 400_000)
        self.assertEqual(w.units[v].cargo, 0)

        # Queue tech_a (4 ticks at hz=4). During those 4 ticks, gather runs BEFORE produce:
        # ticks 4..7 each add 400_000 -> total 7 * 400_000 = 2_800_000. On tick 7 produce completes tech_a.
        self.assertEqual(w.issue({1: [Order(tc, "research", item="tech_a")]})[0][2], "")
        for _ in range(4):
            w.step()
        self.assertIn("tech_a", w.players[1].techs)
        self.assertAlmostEqual(w.players[1].types["villager"].work_multiplier, 1.25)
        self.assertEqual(w.players[1].types["villager"].capacity, 12)
        self.assertEqual(w.players[1].rates["food"], 0.40)  # player-wide rate untouched
        self.assertEqual(w.units[v].work, 2_800_000)

        # Next 3 ticks at 1.25x add 500_000 each -> 2_800_000 + 1_500_000 = 4_300_000 -> 1 cargo + 300_000 work.
        for _ in range(3):
            w.step()
        self.assertEqual(w.units[v].cargo, 1)
        self.assertEqual(w.units[v].work, 300_000)

        # Queue tech_b (4 ticks). Existing cargo (1) and fractional work (300_000) are preserved.
        self.assertEqual(w.issue({1: [Order(tc, "research", item="tech_b")]})[0][2], "")
        for _ in range(4):
            w.step()
        self.assertIn("tech_b", w.players[1].techs)
        self.assertAlmostEqual(w.players[1].types["villager"].work_multiplier, 1.25 * 1.20)
        self.assertEqual(w.players[1].types["villager"].capacity, 18)
        self.assertEqual(w.players[1].rates["food"], 0.40)
        # 300_000 + 4 * 500_000 = 2_300_000; cargo still 1.
        self.assertEqual(w.units[v].cargo, 1)
        self.assertEqual(w.units[v].work, 2_300_000)

        # Next 3 ticks at 1.50x add 600_000 each -> 2_300_000 + 1_800_000 = 4_100_000 -> +1 cargo (total 2), 100_000 work.
        for _ in range(3):
            w.step()
        self.assertEqual(w.units[v].cargo, 2)
        self.assertEqual(w.units[v].work, 100_000)

        # Continue until the full 18-capacity load is gathered and delivered cleanly.
        while w.players[1].stock[0] == 0:
            w.step()
        self.assertEqual(w.players[1].stock[0], 18)
        self.assertEqual(w.units[v].cargo, 0)
        self.assertEqual(w.nodes[node].amount, 82)
        audit(w)

    def test_boat_and_villager_isolation_within_same_seat(self):
        rules = _extended_rules(
            rates={"food": 0.50},
            techs={
                "villager_drill": {
                    "producer": "town_center",
                    "age": 1,
                    "seconds": 0.25,
                    "cost": [0, 0, 0, 0],
                    "effects": [{"targets": ["villager"], "multiply": {"work_multiplier": 1.6}}],
                },
                "ship_nets": {
                    "producer": "dock",
                    "age": 1,
                    "seconds": 0.25,
                    "cost": [0, 0, 0, 0],
                    "effects": [{"targets": ["fishing_ship"], "multiply": {"work_multiplier": 1.4}}],
                },
            },
        )
        w = World(Grid.plain(24, 18, water_y=10), [Slot(1)], rules=rules, hz=4, limit_s=60)
        tc = w.spawn(1, "town_center", (5, 6))
        dock = w.spawn(1, "dock", (5.5, 11.5))
        v = w.spawn(1, "villager", (11.5, 7.5))
        ship = w.spawn(1, "fishing_ship", (11.5, 13.5))
        land_food = w.resource("food", (12.0, 7.5), 50, medium="land")
        water_food = w.resource("food", (12.0, 13.5), 50, medium="water")

        # Research ONLY villager_drill first.
        w.issue({1: [Order(tc, "research", item="villager_drill")]})
        w.step()
        self.assertIn("villager_drill", w.players[1].techs)
        self.assertAlmostEqual(w.players[1].types["villager"].work_multiplier, 1.6)
        self.assertEqual(w.players[1].types["fishing_ship"].work_multiplier, 1.0)
        self.assertEqual(w.players[1].rates["food"], 0.50)

        w.issue({
            1: [
                Order(v, "gather", w.resource_handle(1, land_food)),
                Order(ship, "gather", w.resource_handle(1, water_food)),
            ]
        })
        w.step()
        # Villager gets round(0.50 * 1.6 * 1e6) = 800_000; ship stays at round(0.50 * 1.0 * 1e6) = 500_000.
        self.assertEqual(w.units[v].work, 800_000)
        self.assertEqual(w.units[ship].work, 500_000)

        # Now research ship_nets: ship speeds up to 1.4x (700_000/tick), villager remains 1.6x (800_000/tick).
        w.issue({1: [Order(dock, "research", item="ship_nets")]})
        w.step()  # gather uses old multipliers (v: +800k=1.6M, ship: +500k=1.0M); produce completes ship_nets
        self.assertIn("ship_nets", w.players[1].techs)
        self.assertAlmostEqual(w.players[1].types["villager"].work_multiplier, 1.6)
        self.assertAlmostEqual(w.players[1].types["fishing_ship"].work_multiplier, 1.4)
        self.assertEqual(w.players[1].rates["food"], 0.50)

        w.step()  # v: +800k = 2.4M, ship: +700k = 1.7M
        self.assertEqual(w.units[v].work, 2_400_000)
        self.assertEqual(w.units[ship].work, 1_700_000)
        audit(w)

    def test_independent_seats_asymmetric_2v1_and_civ_inheritance(self):
        rules = _extended_rules(
            rates={"wood": 0.40},
            type_patches={"villager": {"work_multiplier": 1.05}},
            techs={
                "sharp_blade": {
                    "producer": "town_center",
                    "age": 1,
                    "seconds": 0.25,
                    "cost": [0, 0, 0, 0],
                    "effects": [{"targets": ["villager"], "multiply": {"work_multiplier": 1.2}}],
                },
            },
            civs={
                "guild": {
                    "effects": [{"targets": ["villager"], "multiply": {"work_multiplier": 1.1}}],
                },
                "sailors": {
                    "effects": [{"targets": ["fishing_ship"], "multiply": {"work_multiplier": 1.3}}],
                },
            },
        )
        # Asymmetric 2v1 (team 1: seats 1 & 2 vs team 2: seat 3).
        slots = [
            Slot(1, team=1, civ="guild", techs=("sharp_blade",)),
            Slot(2, team=1, civ="sailors"),
            Slot(3, team=2),
        ]
        w = World(Grid.plain(32, 16), slots, rules=rules, hz=4, limit_s=60)
        v1 = w.spawn(1, "villager", (5.2, 6.0))
        v2 = w.spawn(2, "villager", (15.2, 6.0))
        v3 = w.spawn(3, "villager", (25.2, 6.0))
        n1 = w.resource("wood", (5.8, 6.0), 50)
        n2 = w.resource("wood", (15.8, 6.0), 50)
        n3 = w.resource("wood", (25.8, 6.0), 50)

        w.issue({
            1: [Order(v1, "gather", w.resource_handle(1, n1))],
            2: [Order(v2, "gather", w.resource_handle(2, n2))],
            3: [Order(v3, "gather", w.resource_handle(3, n3))],
        })
        w.step()

        # Seat 1: 1.05 * 1.1 * 1.2 = 1.386; base = round(0.40 * 1.386 * 1e6) = 554_400.
        # Seat 2 (sailors): villager unaffected by ship bonus -> 1.05; base = round(0.40 * 1.05 * 1e6) = 420_000.
        # Seat 3 (no civ, no tech): villager base 1.05 -> 420_000; fishing_ship stays 1.0.
        self.assertAlmostEqual(w.players[1].types["villager"].work_multiplier, 1.05 * 1.1 * 1.2)
        self.assertAlmostEqual(w.players[2].types["villager"].work_multiplier, 1.05)
        self.assertAlmostEqual(w.players[2].types["fishing_ship"].work_multiplier, 1.3)
        self.assertAlmostEqual(w.players[3].types["villager"].work_multiplier, 1.05)
        self.assertEqual(w.players[3].types["fishing_ship"].work_multiplier, 1.0)
        self.assertEqual(w.rules.types["villager"].work_multiplier, 1.05)
        self.assertEqual(w.units[v1].work, round(0.40 * (1.05 * 1.1 * 1.2) * MICRO))
        self.assertEqual(w.units[v2].work, round(0.40 * 1.05 * MICRO))
        self.assertEqual(w.units[v3].work, round(0.40 * 1.05 * MICRO))
        audit(w)

    def test_harvest_source_stacking_prep_wait_existing_rates_and_capacity(self):
        # Stack ALL multipliers together:
        # 1) base rule food rate = 0.40
        # 2) civ rate multiplier food *= 1.10
        # 3) tech rate multiplier food *= 1.25  -> p.rates["food"] = 0.40 * 1.10 * 1.25 = 0.55
        # 4) villager base work_multiplier = 1.0, civ effect *= 1.10, tech_w *= 1.20 -> 1.32
        # 5) harvest source: hunt has prep_seconds = 0.375 (1.5 ticks at hz=4),
        #    rate_multiplier = 1.15, gatherer_capacities = {"villager": 14}
        #    shore_fish has gatherer_multipliers = {"villager": 1.2, "fishing_ship": 1.5},
        #    gatherer_capacities = {"villager": 6} (ship keeps unit capacity 15).
        rules = _extended_rules(
            rates={"food": 0.40},
            techs={
                "food_rate_boost": {
                    "producer": "mill",
                    "age": 1,
                    "seconds": 0.25,
                    "cost": [0, 0, 0, 0],
                    "rates": {"food": 1.25},
                },
                "villager_work_boost": {
                    "producer": "town_center",
                    "age": 1,
                    "seconds": 0.25,
                    "cost": [0, 0, 0, 0],
                    "effects": [{"targets": ["villager"], "multiply": {"work_multiplier": 1.20}}],
                },
            },
            civs={
                "foragers": {
                    "rates": {"food": 1.10},
                    "effects": [{"targets": ["villager"], "multiply": {"work_multiplier": 1.10}}],
                },
            },
        )
        cfg = default_config()
        cfg["sources"]["hunt"].update({
            "prep_seconds": 0.375,
            "rate_multiplier": 1.15,
            "gatherer_capacities": {"villager": 14},
            "decay_start": "none",
            "decay_rate": 0.0,
        })
        cfg["sources"]["shore_fish"].update({
            "rate_multiplier": 1.0,
            "gatherer_multipliers": {"villager": 1.2, "fishing_ship": 1.5},
            "gatherer_capacities": {"villager": 6},
        })

        w = World(
            Grid.plain(28, 20, water_y=12),
            [Slot(1, civ="foragers", techs=("food_rate_boost", "villager_work_boost"))],
            rules=rules,
            hz=4,
            limit_s=120,
            systems={"harvest": cfg},
        )
        w.spawn(1, "town_center", (5, 7))
        w.spawn(1, "dock", (5.5, 13.5))
        hunter = w.spawn(1, "villager", (7.2, 7.0))
        fisher_v = w.spawn(1, "villager", (13.0, 11.2))
        fisher_ship = w.spawn(1, "fishing_ship", (13.0, 13.0))

        deer = w.resource("food", (7.8, 7.0), 40, source="hunt")
        shore = w.resource("food", (13.0, 12.1), 50, medium="water", source="shore_fish")

        w.issue({
            1: [
                Order(hunter, "gather", w.resource_handle(1, deer)),
                Order(fisher_v, "gather", w.resource_handle(1, shore)),
                Order(fisher_ship, "gather", w.resource_handle(1, shore)),
            ]
        })

        p_food_rate = 0.40 * 1.10 * 1.25
        v_wm = 1.10 * 1.20
        ship_wm = 1.0
        base_v = round(p_food_rate * v_wm * MICRO)
        base_ship = round(p_food_rate * ship_wm * MICRO)

        # Tick 1:
        # - hunter spends full dt=0.25s on prep (0.375 -> 0.125s remaining), produces 0 work!
        # - fisher_v gets round(base_v * 1.2)
        # - fisher_ship gets round(base_ship * 1.5) (uses p_food_rate, NOT villager work_multiplier!)
        w.step()
        self.assertEqual(w.units[hunter].work, 0)
        self.assertEqual(w.units[fisher_v].work, round(base_v * 1.2))
        self.assertEqual(w.units[fisher_ship].work, round(base_ship * 1.5))

        # Tick 2:
        # - hunter finishes remaining 0.125s prep -> half tick (share = 1/2) produces (eff * 1) // 2.
        w.step()
        eff_hunt = round(base_v * 1.15)
        share = Fraction(1, 2)
        self.assertEqual(w.units[hunter].work, (eff_hunt * share.numerator) // share.denominator)

        # Tick 3: hunter gets a full tick of eff_hunt.
        w.step()
        self.assertEqual(w.units[hunter].work, (eff_hunt * share.numerator) // share.denominator + eff_hunt)

        # Verify exact haul capacities: hunter carries past default 10 up to 14;
        # fisher_v caps at 6 (shore_fish gatherer_capacities) while fisher_ship continues past 6 up to 15.
        hunter_peak = 0
        fisher_v_peak = 0
        fisher_ship_peak = 0
        for _ in range(160):
            w.step()
            hunter_peak = max(hunter_peak, w.units[hunter].cargo)
            fisher_v_peak = max(fisher_v_peak, w.units[fisher_v].cargo)
            fisher_ship_peak = max(fisher_ship_peak, w.units[fisher_ship].cargo)
        self.assertEqual(hunter_peak, 14)
        self.assertEqual(fisher_v_peak, 6)
        self.assertEqual(fisher_ship_peak, 15)
        self.assertGreater(w.players[1].stock[0], 0)
        audit(w)
        w.harvest.audit(w)

    def test_midgame_session_save_load_and_fork_determinism(self):
        rules = _extended_rules(
            rates={"food": 0.45, "wood": 0.40},
            type_patches={"villager": {"work_multiplier": 1.05}},
            techs={
                "step_1": {
                    "producer": "town_center",
                    "age": 1,
                    "seconds": 2.0,
                    "cost": [0, 0, 0, 0],
                    "effects": [{"targets": ["villager"], "multiply": {"work_multiplier": 1.2, "capacity": 1.2}}],
                },
                "step_2": {
                    "producer": "town_center",
                    "age": 1,
                    "seconds": 2.0,
                    "cost": [0, 0, 0, 0],
                    "requires": ["step_1"],
                    "effects": [{"targets": ["villager"], "multiply": {"work_multiplier": 1.15}}],
                },
                "ship_rig": {
                    "producer": "dock",
                    "age": 1,
                    "seconds": 2.0,
                    "cost": [0, 0, 0, 0],
                    "effects": [{"targets": ["fishing_ship"], "multiply": {"work_multiplier": 1.25}}],
                },
            },
            civs={
                "crafters": {
                    "rates": {"wood": 1.1},
                    "effects": [{"targets": ["villager"], "multiply": {"work_multiplier": 1.1}}],
                },
            },
        )
        cfg = default_config()
        cfg["sources"]["hunt"].update({
            "prep_seconds": 0.5,
            "rate_multiplier": 1.2,
            "gatherer_capacities": {"villager": 15},
            "decay_start": "none",
            "decay_rate": 0.0,
        })
        cfg["sources"]["shore_fish"].update({
            "gatherer_multipliers": {"fishing_ship": 1.3},
        })

        scenario = {
            "schema": "sim.scenario.v1",
            "map": {"width": 32, "height": 20, "water_y": 12},
            "hz": 4,
            "limit_s": 120,
            "slots": [
                {"id": 1, "team": 1, "civ": "crafters"},
                {"id": 2, "team": 2},
            ],
            "systems": {"harvest": cfg},
            "units": [
                {"label": "tc1", "owner": 1, "kind": "town_center", "pos": [6, 7]},
                {"label": "dock1", "owner": 1, "kind": "dock", "pos": [6.5, 13.5]},
                {"label": "v1", "owner": 1, "kind": "villager", "pos": [8.2, 7.0]},
                {"label": "s1", "owner": 1, "kind": "fishing_ship", "pos": [10.0, 14.0]},
                {"label": "tc2", "owner": 2, "kind": "town_center", "pos": [24, 7]},
                {"label": "v2", "owner": 2, "kind": "villager", "pos": [21.8, 7.0]},
            ],
            "nodes": [
                {"label": "deer1", "kind": "food", "pos": [8.8, 7.0], "amount": 60, "source": "hunt"},
                {"label": "fish1", "kind": "food", "pos": [10.8, 14.0], "amount": 60, "medium": "water", "source": "shore_fish"},
                {"label": "wood2", "kind": "wood", "pos": [21.2, 7.0], "amount": 60},
            ],
            "orders": [
                {"owner": 1, "actor": "v1", "verb": "gather", "target": "deer1"},
                {"owner": 1, "actor": "s1", "verb": "gather", "target": "fish1"},
                {"owner": 1, "actor": "tc1", "verb": "research", "item": "step_1"},
                {"owner": 1, "actor": "dock1", "verb": "research", "item": "ship_rig"},
                {"owner": 2, "actor": "v2", "verb": "gather", "target": "wood2"},
            ],
        }

        s = Session.scenario(scenario, rules=rules, manual=[1, 2], seed=42)
        # Step past step_1 and ship_rig completion while units are mid-haul, then queue step_2.
        for _ in range(10):
            s.step({1: [], 2: []})
        tc1_id = next(u.id for u in s.observe(1).own if u.kind == "town_center")
        s.step({1: [Order(tc1_id, "research", item="step_2")], 2: []})
        # Step 4 more ticks (mid-research of step_2, mid-collection/delivery).
        for _ in range(4):
            s.step({1: [], 2: []})

        # Save mid-game, reload, verify exact checksum and continued identical execution.
        blob = s.dumps()
        rebuilt = Session.loads(blob, expected=s.checksum)
        self.assertEqual(rebuilt.checksum, s.checksum)
        rebuilt.control(manual=(1, 2))
        for _ in range(30):
            s.step({1: [], 2: []})
            rebuilt.step({1: [], 2: []})
        self.assertEqual(rebuilt.checksum, s.checksum)
        self.assertEqual(s.observe(1).stock, rebuilt.observe(1).stock)
        self.assertEqual(s.observe(2).stock, rebuilt.observe(2).stock)
        self.assertIn("step_2", s.observe(1).techs)
        self.assertIn("ship_rig", s.observe(1).techs)
        self.assertNotIn("step_1", s.observe(2).techs)

        # Fork parity check directly on World as well.
        w_orig = s._world
        w_fork = w_orig.fork()
        for w in (w_orig, w_fork):
            w.advance(until=w.time + 15)
            audit(w)
        self.assertEqual(w_orig.checksum(), w_fork.checksum())

    def test_old_session_unchanged_without_work_multiplier(self):
        # A plain scenario with bundled default rules must round-trip with the exact reference fingerprint.
        scenario = {
            "schema": "sim.scenario.v1",
            "map": {"width": 20, "height": 14},
            "hz": 4,
            "limit_s": 30,
            "slots": [{"id": 1}],
            "units": [
                {"label": "tc", "owner": 1, "kind": "town_center", "pos": [6, 7]},
                {"label": "v", "owner": 1, "kind": "villager", "pos": [8.2, 7.0]},
            ],
            "nodes": [{"label": "tree", "kind": "wood", "pos": [8.8, 7.0], "amount": 20}],
            "orders": [{"owner": 1, "actor": "v", "verb": "gather", "target": "tree"}],
        }
        s1 = Session.scenario(scenario, manual=[1], seed=7)
        s2 = Session.scenario(scenario, manual=[1], seed=7)
        for _ in range(25):
            s1.step({1: []})
            s2.step({1: []})
        self.assertEqual(s1.checksum, s2.checksum)
        self.assertEqual(s1.referee_report()["fingerprint"], REFERENCE_FINGERPRINT)
        loaded = Session.loads(s1.dumps(), expected=s1.checksum)
        self.assertEqual(loaded.checksum, s1.checksum)


if __name__ == "__main__":
    unittest.main()
