"""Synthetic and real-World verification for paired attacks/armors, tech sync, and garrison bounds.

All specs and rules in this module are synthetic test inputs used to verify the
simulator's own damage-class formulas and execution boundaries. They do not
claim live-game accuracy or calibration.
"""
from __future__ import annotations

import json
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.combat import armed, damage
from sim.economy import audit


def _unit(**overrides) -> dict:
    base = {
        "hp": 200,
        "speed": 1.0,
        "sight": 10.0,
        "radius": 0.25,
        "group": "infantry",
        "attack": 10,
        "pierce": False,
        "armor": 0,
        "shield": 0,
        "reach": 0.6,
        "minimum": 0.0,
        "reload": 2.0,
        "windup": 0.0,
        "projectile": 0.0,
        "accuracy": 1.0,
        "shots": 1,
        "age": 1,
        "seconds": 10,
        "cost": [0, 0, 0, 0],
    }
    base.update(overrides)
    return base


def _building(**overrides) -> dict:
    base = {
        "hp": 1500,
        "footprint": 2,
        "sight": 10.0,
        "group": "building",
        "attack": 0,
        "pierce": True,
        "armor": 0,
        "shield": 0,
        "reach": 6.0,
        "minimum": 0.0,
        "reload": 2.0,
        "windup": 0.0,
        "projectile": 7.0,
        "accuracy": 1.0,
        "shots": 1,
        "garrison": 0,
        "needs_crew": False,
        "age": 1,
        "seconds": 20,
        "cost": [0, 0, 0, 0],
    }
    base.update(overrides)
    return base


def _rules(types: dict, techs: dict | None = None, civilizations: dict | None = None) -> Rules:
    doc = {
        "schema": "sim.rules.v1",
        "label": "synthetic-damage-classes-check",
        "types": types,
        "techs": techs or {},
    }
    if civilizations:
        doc["civilizations"] = civilizations
    return Rules.from_dict(doc)


def _fire_once(
    rules: Rules,
    attacker_kind: str,
    defender_kind: str,
    *,
    attacker_pos=(4.0, 8.0),
    defender_pos=(4.9, 8.0),
    slot1_kw: dict | None = None,
    slot2_kw: dict | None = None,
    hz: int = 4,
    max_ticks: int = 24,
):
    """Spawn two opposing units in a real World, fire one attack, and return impact data."""
    s1 = Slot(1, **(slot1_kw or {}))
    s2 = Slot(2, **(slot2_kw or {}))
    w = World(Grid.plain(24, 16), [s1, s2], seed=19, rules=rules, hz=hz)
    atk = w.spawn(1, attacker_kind, attacker_pos)
    dfn = w.spawn(2, defender_kind, defender_pos)
    initial_hp = w.units[dfn].hp

    handle = w.contact_id(1, dfn)
    receipt = w.issue({1: [Order(atk, "attack", handle)]})[0]
    if receipt[2]:
        raise AssertionError(f"attack order rejected: {receipt}")

    fired = None
    for _ in range(max_ticks):
        w.step()
        fires = [e for e in w.events if e["event"] == "fire" and e["actor"] == atk]
        if fires:
            fired = fires[0]
            w.issue({1: [Order(atk, "idle")]})
            break
    if fired is None:
        raise AssertionError("attacker never fired within max_ticks")

    while w.tick < fired["impact"]:
        w.step()

    dmg_events = [e for e in w.events if e["event"] == "damage" and e["actor"] == atk]
    miss_events = [e for e in w.events if e["event"] == "miss" and e["actor"] == atk]
    remaining_hp = w.units[dfn].hp if dfn in w.units else 0.0
    audit(w)
    return w, fired, dmg_events, miss_events, initial_hp - remaining_hp


class PairedDamageFormulaTests(unittest.TestCase):
    def test_missing_classes_explicit_zero_and_class_zero_key(self):
        # Class 0 is a valid integer key and must not be treated as falsy/missing.
        rules = _rules(
            {
                "atk_multi": _unit(
                    attack=9,
                    attacks={"0": 8, "4": 7, "8": 15, "25": 99},
                    armors={"4": 0},
                ),
                "atk_zero": _unit(
                    attack=1,
                    attacks={"4": 0, "11": 0},
                    armors={"4": 0},
                ),
                "atk_no_class4": _unit(
                    attack=5,
                    attacks={"8": 6},
                    armors={"4": 0},
                ),
                "def_explicit_zero": _unit(
                    attack=1,
                    armor=50,
                    attacks={"4": 1},
                    armors={"0": 0, "4": 0, "8": 0},
                ),
                "def_missing_bonus": _unit(
                    attack=1,
                    armor=0,
                    attacks={"4": 1},
                    armors={"4": 0},
                ),
                "def_disjoint": _unit(
                    attack=1,
                    armor=0,
                    attacks={"4": 1},
                    armors={"19": 0},
                ),
                "def_neg_class4": _unit(
                    attack=1,
                    armor=-3,
                    attacks={"4": 1},
                    armors={"4": -3, "11": -4},
                ),
            }
        )
        # Round-trip export/from_dict preserves explicit zeros, negatives, and class 0.
        exported = rules.export()
        reloaded = Rules.from_dict(json.loads(json.dumps(exported)))
        self.assertEqual(reloaded.fingerprint, rules.fingerprint)
        self.assertEqual(dict(reloaded.types["atk_multi"].attacks)[0], 8)

        t = rules.types
        # Explicit 0 in armors matches classes 0, 4, 8 -> 8 + 7 + 15 = 30; absent 25 ignored.
        # Scalar armor=50 is ignored in paired mode.
        self.assertEqual(damage(t["atk_multi"], t["def_explicit_zero"]), 30)
        # Missing classes 0, 8, 25 on defender -> only class 4 (7 - 0 = 7) applies.
        self.assertEqual(damage(t["atk_multi"], t["def_missing_bonus"]), 7)
        # Non-empty disjoint attacks/armors stay in paired mode -> sum 0 -> min damage 1.
        self.assertEqual(damage(t["atk_multi"], t["def_disjoint"]), 1)
        # Explicit 0 attack vs negative armor: (0 - -3) + (0 - -4) = 7.
        self.assertEqual(damage(t["atk_zero"], t["def_neg_class4"]), 7)
        # Missing class 4 & 11 on attacker: negative armors on defender do NOT add damage -> min 1.
        self.assertEqual(damage(t["atk_no_class4"], t["def_neg_class4"]), 1)

        # Verify the same hand-calculated values through real World stepping.
        for atk_k, def_k, expected in (
            ("atk_multi", "def_explicit_zero", 30),
            ("atk_multi", "def_missing_bonus", 7),
            ("atk_multi", "def_disjoint", 1),
            ("atk_zero", "def_neg_class4", 7),
            ("atk_no_class4", "def_neg_class4", 1),
        ):
            with self.subTest(atk=atk_k, dfn=def_k):
                _, _, events, _, lost = _fire_once(rules, atk_k, def_k)
                self.assertEqual(len(events), 1)
                self.assertEqual(events[0]["damage"], expected)
                self.assertEqual(lost, expected)

    def test_negative_attack_negative_armor_and_per_class_clamp_stacking(self):
        rules = _rules(
            {
                "mixed_atk": _unit(
                    attack=10,
                    attacks=[(4, 10), (8, 15), (11, 8), (16, -5), (21, 5)],
                ),
                "neg_atk_vs_deeper_neg": _unit(
                    attack=1,
                    attacks=[(4, 0), (16, -2)],
                ),
                "layered_def": _unit(
                    attack=1,
                    armors=[(4, 3), (8, 4), (11, 12), (16, 0), (3, 5)],
                ),
                "deep_neg_def": _unit(
                    attack=1,
                    armors=[(4, 10), (16, -5)],
                ),
                "cav_no_bonus_armor": _unit(attack=1, armors=[(4, 2), (8, 0)]),
                "cav_partial_bonus_armor": _unit(attack=1, armors=[(4, 2), (8, 10)]),
                "cav_full_bonus_armor": _unit(attack=1, armors=[(4, 2), (8, 20)]),
                "ram_like": _unit(attack=1, armor=-3, armors=[(4, -3), (3, 180)]),
            }
        )
        t = rules.types
        # mixed_atk vs layered_def:
        #   class 4: max(0, 10-3) = 7
        #   class 8: max(0, 15-4) = 11
        #   class 11: max(0, 8-12) = 0  (excess armor must NOT reduce class 4/8)
        #   class 16: max(0, -5-0) = 0  (negative attack must NOT reduce class 4/8)
        #   class 21: missing on defender -> ignored
        #   class 3: missing on attacker -> ignored
        #   total = 18
        self.assertEqual(damage(t["mixed_atk"], t["layered_def"]), 18)
        # Negative attack -2 vs deeper negative armor -5 -> max(0, -2 - (-5)) = 3 (class 4 blocked).
        self.assertEqual(damage(t["neg_atk_vs_deeper_neg"], t["deep_neg_def"]), 3)
        # Bonus-class armor reduces only its own class:
        #   vs (4:2, 8:0)  -> (10-2) + (15-0) = 23
        #   vs (4:2, 8:10) -> (10-2) + (15-10) = 13
        #   vs (4:2, 8:20) -> (10-2) + max(0, 15-20) = 8
        self.assertEqual(damage(t["mixed_atk"], t["cav_no_bonus_armor"]), 23)
        self.assertEqual(damage(t["mixed_atk"], t["cav_partial_bonus_armor"]), 13)
        self.assertEqual(damage(t["mixed_atk"], t["cav_full_bonus_armor"]), 8)
        # Negative melee armor -3 amplifies class 4 attack: 10 - (-3) = 13.
        self.assertEqual(damage(t["mixed_atk"], t["ram_like"]), 13)

        for atk_k, def_k, expected in (
            ("mixed_atk", "layered_def", 18),
            ("neg_atk_vs_deeper_neg", "deep_neg_def", 3),
            ("mixed_atk", "cav_partial_bonus_armor", 13),
            ("mixed_atk", "ram_like", 13),
        ):
            with self.subTest(atk=atk_k, dfn=def_k):
                _, _, _, _, lost = _fire_once(rules, atk_k, def_k)
                self.assertEqual(lost, expected)

    def test_minimum_damage_fractional_floor_and_miss_contrast(self):
        rules = _rules(
            {
                "weak_paired": _unit(attack=4, attacks=[(4, 4), (8, 2)]),
                "frac_atk": _unit(attack=10, attacks=[(4, 10)]),
                "blind_atk": _unit(attack=10, accuracy=0.0, attacks=[(4, 10)]),
                "iron_def": _unit(attack=1, armors=[(4, 20), (8, 10)]),
                "frac_def": _unit(attack=1, armors=[(4, 9.5)]),
                "half_def": _unit(attack=1, armors=[(4, 7.5)]),
            }
        )
        t = rules.types
        # All shared classes blocked -> clamped to minimum damage 1.
        self.assertEqual(damage(t["weak_paired"], t["iron_def"]), 1)
        # Positive sub-1 difference (10 - 9.5 = 0.5) -> clamped to minimum damage 1.
        self.assertEqual(damage(t["frac_atk"], t["frac_def"]), 1)
        # Fractional difference above 1 (10 - 7.5 = 2.5) -> preserved as 2.5.
        self.assertAlmostEqual(damage(t["frac_atk"], t["half_def"]), 2.5)

        _, _, _, _, lost_min = _fire_once(rules, "weak_paired", "iron_def")
        self.assertEqual(lost_min, 1)
        _, _, _, _, lost_frac_min = _fire_once(rules, "frac_atk", "frac_def")
        self.assertEqual(lost_frac_min, 1)
        _, _, _, _, lost_frac = _fire_once(rules, "frac_atk", "half_def")
        self.assertAlmostEqual(lost_frac, 2.5)

        # Accuracy miss deals 0 damage and emits miss (minimum damage 1 applies only to hits).
        _, _, dmg_ev, miss_ev, lost_miss = _fire_once(rules, "blind_atk", "iron_def")
        self.assertEqual(dmg_ev, [])
        self.assertEqual(len(miss_ev), 1)
        self.assertEqual(lost_miss, 0)

    def test_fallback_when_either_side_lacks_paired_classes_and_scalar_stacking(self):
        rules = _rules(
            {
                "paired_melee": _unit(
                    attack=6,
                    pierce=False,
                    bonus={"cavalry": 5, "lancer": 4},
                    attacks=[(4, 50)],
                ),
                "scalar_ranged": _unit(
                    attack=4,
                    pierce=True,
                    reach=5.0,
                    projectile=8.0,
                    bonus={"cavalry": 3, "lancer": 2},
                ),
                "lancer": _unit(
                    group="cavalry",
                    attack=1,
                    armor=10,
                    shield=-2,
                ),
                "armored_with_classes": _unit(
                    group="cavalry",
                    attack=1,
                    armor=10,
                    shield=1,
                    armors=[(4, 99), (3, 99)],
                ),
                "neg_armor_scalar": _unit(
                    group="siege",
                    attack=1,
                    armor=-3,
                    shield=50,
                ),
            }
        )
        t = rules.types
        # Attacker has attacks=[(4, 50)], defender has empty armors -> falls back to scalar!
        # base = max(0, 6 - 10) = 0 (excess armor does NOT eat into bonus)
        # bonus matches both group="cavalry" (+5) and name="lancer" (+4) -> total = 9.
        self.assertEqual(damage(t["paired_melee"], t["lancer"]), 9)
        # Attacker has empty attacks, defender has armors=[(4, 99), (3, 99)] -> falls back to scalar!
        # pierce=True uses shield=1 -> (4 - 1) + 3 (cavalry) = 6.
        self.assertEqual(damage(t["scalar_ranged"], t["armored_with_classes"]), 6)
        # Negative scalar armor in fallback: melee 6 - (-3) = 9; ranged shield=-2 on lancer: (4 - -2) + 3 + 2 = 11.
        self.assertEqual(damage(t["paired_melee"], t["neg_armor_scalar"]), 9)
        self.assertEqual(damage(t["scalar_ranged"], t["lancer"]), 11)
        # Blocked scalar with no matching bonus -> min damage 1.
        self.assertEqual(damage(t["scalar_ranged"], t["neg_armor_scalar"]), 1)

        _, _, _, _, lost_fb1 = _fire_once(rules, "paired_melee", "lancer")
        self.assertEqual(lost_fb1, 9)
        _, _, _, _, lost_fb2 = _fire_once(
            rules, "scalar_ranged", "armored_with_classes", defender_pos=(7.5, 8.0)
        )
        self.assertEqual(lost_fb2, 6)

    def test_zero_scalar_attack_with_paired_attacks_cannot_fire_in_world(self):
        # Engine boundary: damage() evaluates paired attacks, but armed() and World._command
        # gate weapon capability on scalar spec.attack > 0.
        rules = _rules(
            {
                "unarmed_scalar": _unit(attack=0, attacks=[(4, 15)]),
                "dummy": _unit(attack=1, armors=[(4, 0)]),
            }
        )
        self.assertEqual(damage(rules.types["unarmed_scalar"], rules.types["dummy"]), 15)
        w = World(Grid.plain(16, 12), [Slot(1), Slot(2)], rules=rules)
        u = w.spawn(1, "unarmed_scalar", (4.0, 6.0))
        v = w.spawn(2, "dummy", (4.8, 6.0))
        self.assertFalse(armed(w.units[u], w.spec(w.units[u])))
        receipt = w.issue({1: [Order(u, "attack", w.contact_id(1, v))]})[0]
        self.assertEqual(receipt[2], "no_visible_enemy")


class MeleeRangedAndTechSyncTests(unittest.TestCase):
    def _combat_rules(self) -> Rules:
        return _rules(
            types={
                "smith": _building(hp=1000, footprint=3, attack=0),
                "barracks": _building(hp=1000, footprint=3, attack=0),
                "swordsman": _unit(
                    group="infantry",
                    attack=9,
                    pierce=False,
                    armor=1,
                    shield=2,
                    reach=0.6,
                    projectile=0.0,
                    attacks=[(4, 9), (8, 6), (3, 2)],
                    armors=[(4, 1), (3, 2), (1, 0)],
                ),
                "elite_swordsman": _unit(
                    group="infantry",
                    attack=12,
                    pierce=False,
                    armor=2,
                    shield=3,
                    reach=0.6,
                    projectile=0.0,
                    attacks=[(4, 12), (8, 9)],
                    armors=[(4, 2), (3, 3), (1, 0)],
                ),
                "bowman": _unit(
                    group="archer",
                    attack=6,
                    pierce=True,
                    armor=0,
                    shield=1,
                    reach=6.0,
                    projectile=6.0,
                    attacks=[(3, 6), (1, 4), (4, 2)],
                    armors=[(4, 0), (3, 1)],
                ),
                "axethrower": _unit(
                    group="infantry",
                    attack=8,
                    pierce=False,
                    armor=0,
                    shield=1,
                    reach=5.0,
                    projectile=6.0,
                    attacks=[(4, 8), (11, 4)],
                    armors=[(4, 0), (3, 1)],
                ),
                "bonus_only_atk": _unit(
                    group="infantry",
                    attack=5,
                    pierce=False,
                    attacks=[(11, 20)],
                    armors=[(8, 0)],
                ),
                "target_cav": _unit(
                    group="cavalry",
                    attack=5,
                    armor=1,
                    shield=6,
                    attacks=[(4, 5)],
                    armors=[(4, 1), (3, 6), (8, 0), (1, 2), (11, 1)],
                ),
                "ram_target": _unit(
                    group="siege",
                    attack=2,
                    armor=-3,
                    shield=50,
                    attacks=[(4, 2)],
                    armors=[(4, -3), (3, 50)],
                ),
            },
            techs={
                "forging": {
                    "producer": "smith",
                    "age": 1,
                    "seconds": 0.5,
                    "cost": [0, 0, 0, 0],
                    "groups": ["infantry"],
                    "changes": {"attack": 2},
                },
                "fletching": {
                    "producer": "smith",
                    "age": 1,
                    "seconds": 0.5,
                    "cost": [0, 0, 0, 0],
                    "groups": ["archer"],
                    "changes": {"attack": 1, "reach": 1},
                },
                "scale": {
                    "producer": "smith",
                    "age": 1,
                    "seconds": 0.5,
                    "cost": [0, 0, 0, 0],
                    "groups": ["cavalry", "infantry", "siege"],
                    "changes": {"armor": 1, "shield": 2},
                },
                "plate_effect": {
                    "producer": "smith",
                    "age": 1,
                    "seconds": 0.5,
                    "cost": [0, 0, 0, 0],
                    "effects": [
                        {
                            "targets": ["group:cavalry", "ram_target"],
                            "add": {"armor": 2, "shield": 1},
                        }
                    ],
                },
                "bow_mastery": {
                    "producer": "smith",
                    "age": 1,
                    "seconds": 0.5,
                    "cost": [0, 0, 0, 0],
                    "effects": [
                        {
                            "targets": ["group:archer"],
                            "multiply": {"attack": 1.5},
                            "add": {"attack": 1},
                        }
                    ],
                },
                "hybrid_tech": {
                    "producer": "smith",
                    "age": 1,
                    "seconds": 0.5,
                    "cost": [0, 0, 0, 0],
                    "groups": ["infantry"],
                    "changes": {"attack": 1},
                    "effects": [
                        {
                            "targets": ["swordsman"],
                            "add": {"attack": 2},
                        }
                    ],
                },
                "neg_effect": {
                    "producer": "smith",
                    "age": 1,
                    "seconds": 0.5,
                    "cost": [0, 0, 0, 0],
                    "effects": [
                        {
                            "targets": ["ram_target"],
                            "multiply": {"armor": 2},
                        },
                        {
                            "targets": ["swordsman"],
                            "add": {"attack": -1, "armor": -2},
                        },
                    ],
                },
                "upgrade_elite": {
                    "producer": "barracks",
                    "age": 1,
                    "seconds": 0.5,
                    "cost": [0, 0, 0, 0],
                    "convert": ["swordsman", "elite_swordsman"],
                },
            },
            civilizations={
                "iron_civ": {
                    "effects": [
                        {"targets": ["group:infantry"], "add": {"attack": 1}},
                        {"targets": ["group:cavalry"], "add": {"armor": 1, "shield": 1}},
                    ]
                }
            },
        )

    def test_melee_ranged_and_ranged_melee_hybrid_in_world(self):
        rules = self._combat_rules()
        # 1. Pure melee (swordsman): attacks [(4,9),(8,6),(3,2)] vs target_cav [(4,1),(3,6),(8,0),(1,2),(11,1)]
        #    class 4: 9-1=8, class 8: 6-0=6, class 3: max(0,2-6)=0 -> 14, instant hit (flight_ticks=0).
        _, fire_m, _, _, lost_m = _fire_once(rules, "swordsman", "target_cav")
        self.assertEqual(fire_m["flight_ticks"], 0)
        self.assertEqual(lost_m, 14)

        # 2. Pure ranged (bowman): attacks [(3,6),(1,4),(4,2)] vs target_cav [(4,1),(3,6),(8,0),(1,2),(11,1)]
        #    Both class 3 (6-6=0), class 1 (4-2=2), and class 4 (2-1=1) evaluate simultaneously -> 3, delayed flight.
        _, fire_r, _, _, lost_r = _fire_once(
            rules, "bowman", "target_cav", defender_pos=(8.5, 8.0)
        )
        self.assertGreater(fire_r["flight_ticks"], 0)
        self.assertEqual(lost_r, 3)

        # 3. Ranged melee-damage hybrid (axethrower: pierce=False, projectile=6, attacks=[(4,8),(11,4)]):
        #    Fires a delayed projectile that uses melee class 4 (8-1=7) + class 11 (4-1=3) = 10,
        #    completely unaffected by target_cav's high pierce armor class 3 (=6).
        _, fire_h, _, _, lost_h = _fire_once(
            rules, "axethrower", "target_cav", defender_pos=(8.0, 8.0)
        )
        self.assertGreater(fire_h["flight_ticks"], 0)
        self.assertEqual(lost_h, 10)

    def test_primary_attack_and_armor_sync_across_changes_effects_and_civs(self):
        rules = self._combat_rules()

        # Tech.changes rejects negative deltas (only Effect.add allows negative increments).
        bad = rules.export()
        bad["techs"]["forging"]["changes"] = {"armor": -1}
        with self.assertRaises(ValueError):
            Rules.from_dict(bad)

        # Melee sync: civ(+1) + forging(+2) + hybrid_tech(changes:+1, effects:+2) => +6 on class 4 only.
        types, *_ = rules.profile("iron_civ", ["forging", "hybrid_tech"])
        sw = types["swordsman"]
        self.assertEqual(sw.attack, 15)
        self.assertEqual(dict(sw.attacks), {4: 15, 8: 6, 3: 2})
        # Axethrower (pierce=False, ranged): civ(+1) + forging(+2) + hybrid_tech.changes(+1) => +4 on class 4 only.
        ax = types["axethrower"]
        self.assertEqual(ax.attack, 12)
        self.assertEqual(dict(ax.attacks), {4: 12, 11: 4})
        # Missing primary class in attacks/armors is NOT injected by tech updates.
        bo = types["bonus_only_atk"]
        self.assertEqual(bo.attack, 9)
        self.assertEqual(bo.attacks, ((11, 20),))

        # Ranged sync: fletching(+1) -> 7, then bow_mastery(*1.5 + 1) -> 11.5 (delta +4.5 on class 3 only).
        rtypes, *_ = rules.profile("", ["fletching", "bow_mastery"])
        bw = rtypes["bowman"]
        self.assertAlmostEqual(bw.attack, 11.5)
        self.assertEqual(dict(bw.attacks), {3: 11.5, 1: 4, 4: 2})

        # Armor/shield sync: iron_civ(+1/+1) + scale(+1/+2) + plate_effect(+2/+1) => +4/+4 on classes 4 and 3 only.
        atypes, *_ = rules.profile("iron_civ", ["scale", "plate_effect"])
        cav = atypes["target_cav"]
        self.assertEqual((cav.armor, cav.shield), (5, 10))
        self.assertEqual(dict(cav.armors), {4: 5, 3: 10, 8: 0, 1: 2, 11: 1})
        # Missing classes 3 and 4 on bonus_only_atk armors are NOT injected by scale.
        bo_a = atypes["bonus_only_atk"]
        self.assertEqual((bo_a.armor, bo_a.shield), (1, 2))
        self.assertEqual(bo_a.armors, ((8, 0),))
        # Negative armor sync through flat Tech.changes (+1) and Effect.add (+2): -3 -> -2 -> 0.
        ram = atypes["ram_target"]
        self.assertEqual((ram.armor, ram.shield), (0, 53))
        self.assertEqual(dict(ram.armors), {4: 0, 3: 53})

        # Negative Effect.add and Effect.multiply on negative armor:
        # ram_target armor -3 * 2 = -6 (delta -3 -> armors[4] = -6); swordsman attack 9->8, armor 1->-1.
        ntypes, *_ = rules.profile("", ["neg_effect"])
        self.assertEqual(ntypes["ram_target"].armor, -6)
        self.assertEqual(dict(ntypes["ram_target"].armors), {4: -6, 3: 50})
        self.assertEqual((ntypes["swordsman"].attack, ntypes["swordsman"].armor), (8, -1))
        self.assertEqual(dict(ntypes["swordsman"].attacks), {4: 8, 8: 6, 3: 2})
        self.assertEqual(dict(ntypes["swordsman"].armors), {4: -1, 3: 2, 1: 0})

    def test_live_world_research_mid_flight_freeze_seat_isolation_and_conversion(self):
        rules = self._combat_rules()
        w = World(Grid.plain(28, 16), [Slot(1), Slot(2)], seed=31, rules=rules, hz=4)
        smith1 = w.spawn(1, "smith", (2.5, 2.5))
        smith2 = w.spawn(2, "smith", (22.5, 2.5))
        archer1 = w.spawn(1, "bowman", (6.0, 8.0))
        archer2 = w.spawn(2, "bowman", (18.0, 12.0))
        cav2 = w.spawn(2, "target_cav", (11.5, 8.0))

        # Distance ~5.0 tiles, projectile=6.0 -> flight_ticks = ceil(5.0/6.0 * 4) = 4 ticks.
        # Research bow_mastery (0.5s = 2 ticks) completes WHILE first shot is in flight!
        # Pre-tech bowman vs target_cav: (6-6) + (4-2) + (2-1) = 3.
        # Post-tech bowman (attack=10, class 3=10) vs target_cav: (10-6) + (4-2) + (2-1) = 7.
        w.issue(
            {
                1: [
                    Order(archer1, "attack", w.contact_id(1, cav2)),
                    Order(smith1, "research", item="bow_mastery"),
                ]
            }
        )
        w.step()  # tick 1: shot 1 launched with pre-tech damage=3; tech remaining ticks=1.
        self.assertEqual(len(w.shots), 1)
        shot1 = w.shots[0]
        self.assertEqual(shot1.damage, 3)
        self.assertGreater(shot1.due, 2)

        w.step()  # tick 2: economy.produce finishes bow_mastery for seat 1 only.
        self.assertIn("bow_mastery", w.players[1].techs)
        self.assertNotIn("bow_mastery", w.players[2].techs)
        self.assertEqual(dict(w.spec(w.units[archer1]).attacks), {3: 10.0, 1: 4, 4: 2})
        # Seat isolation: seat 2's bowman and shared rules remain unchanged.
        self.assertEqual(dict(w.spec(w.units[archer2]).attacks), {3: 6, 1: 4, 4: 2})
        self.assertEqual(dict(w.rules.types["bowman"].attacks), {3: 6, 1: 4, 4: 2})

        # Advance to impact of shot 1 -> must still deal launch-time damage=3.
        while w.tick < shot1.due:
            w.step()
        self.assertEqual(w.units[cav2].hp, 200 - 3)

        # Wait for shot 2 (launched AFTER bow_mastery completed) -> deals post-tech damage=7.
        shot2_fire = None
        while w.tick < 20:
            w.step()
            fires = [e for e in w.events if e["event"] == "fire" and e["actor"] == archer1]
            if len(fires) >= 2:
                shot2_fire = fires[1]
                w.issue({1: [Order(archer1, "idle")]})
                break
        self.assertIsNotNone(shot2_fire)
        while w.tick < shot2_fire["impact"]:
            w.step()
        self.assertEqual(w.units[cav2].hp, 200 - 3 - 7)

        # Now seat 2 researches scale (+1 armor, +2 shield -> class 4=2, class 3=8) and plate_effect (+2/+1 -> class 4=4, class 3=9).
        # Next bowman shot vs upgraded target_cav: (10-9) + (4-2) + max(0, 2-4) = 3.
        self.assertEqual(w.issue({2: [Order(smith2, "research", item="scale")]})[0][2], "")
        w.step()
        self.assertEqual(w.issue({2: [Order(smith2, "research", item="plate_effect")]})[0][2], "")
        w.advance(until=w.time + 2.0)
        self.assertEqual(dict(w.spec(w.units[cav2]).armors), {4: 4, 3: 9, 8: 0, 1: 2, 11: 1})
        hp_before = w.units[cav2].hp
        w.issue({1: [Order(archer1, "attack", w.contact_id(1, cav2))]})
        shot3_fire = None
        for _ in range(12):
            w.step()
            fires = [e for e in w.events if e["event"] == "fire" and e["actor"] == archer1]
            if len(fires) >= 3:
                shot3_fire = fires[2]
                w.issue({1: [Order(archer1, "idle")]})
                break
        self.assertIsNotNone(shot3_fire)
        while w.tick < shot3_fire["impact"]:
            w.step()
        self.assertEqual(hp_before - w.units[cav2].hp, 3)

        # Conversion tech after group attack tech: forging (+2) applies to converted elite_swordsman too.
        bar1 = w.spawn(1, "barracks", (2.5, 10.5))
        sw1 = w.spawn(1, "swordsman", (10.5, 8.0))
        w.issue(
            {
                1: [
                    Order(smith1, "research", item="forging"),
                    Order(bar1, "research", item="upgrade_elite"),
                ]
            }
        )
        w.advance(until=w.time + 1.0)
        self.assertEqual(w.units[sw1].kind, "elite_swordsman")
        # elite_swordsman base attacks [(4,12),(8,9)] + forging(+2 on class 4) -> [(4,14),(8,9)].
        self.assertEqual(dict(w.spec(w.units[sw1]).attacks), {4: 14, 8: 9})
        # Against upgraded target_cav armors {4:4, 3:9, 8:0, 1:2, 11:1}: (14-4) + (9-0) = 19.
        hp_before = w.units[cav2].hp
        w.issue({1: [Order(sw1, "attack", w.contact_id(1, cav2))]})
        w.step()
        self.assertEqual(hp_before - w.units[cav2].hp, 19)
        audit(w)


class GarrisonedBuildingCombatTests(unittest.TestCase):
    def _garrison_rules(self) -> Rules:
        return _rules(
            types={
                "smith": _building(hp=1000, footprint=3, attack=0),
                "villager": _unit(
                    group="worker",
                    attack=3,
                    attacks=[(4, 3)],
                    armors=[(4, 0), (3, 0)],
                ),
                "champion": _unit(
                    group="infantry",
                    attack=99,
                    attacks=[(4, 99), (3, 99), (11, 99)],
                    armors=[(4, 2), (3, 2)],
                ),
                "tc": _building(
                    hp=2400,
                    footprint=4,
                    attack=5,
                    pierce=True,
                    reach=7.0,
                    minimum=0.0,
                    reload=2.0,
                    projectile=7.0,
                    shots=1,
                    garrison=4,
                    needs_crew=True,
                    attacks=[(3, 5), (11, 6)],
                    armors=[(4, 3), (3, 5)],
                ),
                "tower": _building(
                    hp=850,
                    footprint=2,
                    attack=6,
                    pierce=True,
                    reach=8.0,
                    minimum=2.0,
                    reload=2.0,
                    projectile=7.0,
                    shots=1,
                    garrison=4,
                    needs_crew=False,
                    attacks=[(3, 6), (11, 4)],
                    armors=[(4, 2), (3, 6)],
                ),
                "raider": _unit(
                    hp=400,
                    group="cavalry",
                    attack=5,
                    attacks=[(4, 5)],
                    armors=[(3, 2), (11, 0), (4, 1)],
                ),
                "ironclad": _unit(
                    hp=400,
                    group="siege",
                    attack=5,
                    attacks=[(4, 5)],
                    armors=[(3, 50), (11, 50), (4, 10)],
                ),
            },
            techs={
                "fletching": {
                    "producer": "smith",
                    "age": 1,
                    "seconds": 0.5,
                    "cost": [0, 0, 0, 0],
                    "groups": ["tc", "tower"],
                    "changes": {"attack": 1, "reach": 1},
                }
            },
        )

    def _measure_single_volley(
        self,
        rules: Rules,
        building_kind: str,
        target_kind: str,
        occupant_kinds: tuple[str, ...],
        *,
        target_pos=(13.5, 10.0),
        techs: tuple[str, ...] = (),
    ):
        w = World(Grid.plain(24, 20), [Slot(1, techs=techs), Slot(2)], seed=41, rules=rules, hz=4)
        host = w.spawn(1, building_kind, (8.0, 10.0))
        occupants = [
            w.spawn(1, kind, (5.5, 8.5 + 0.8 * i))
            for i, kind in enumerate(occupant_kinds)
        ]
        if occupants:
            receipts = w.issue({1: [Order(u, "board", host) for u in occupants]})
            self.assertTrue(all(r[2] == "" for r in receipts))
            for _ in range(20):
                if w.units[host].capacity_used == len(occupants):
                    break
                w.step()
            self.assertEqual(w.units[host].capacity_used, len(occupants))

        target = w.spawn(2, target_kind, target_pos)
        hp_before = w.units[target].hp
        fired = None
        for _ in range(12):
            w.step()
            fires = [e for e in w.events if e["event"] == "fire" and e["actor"] == host]
            if fires:
                fired = fires[0]
                break
        if fired is None:
            audit(w)
            return w, host, target, None, 0, 0.0

        while w.tick < fired["impact"]:
            w.step()
        impact_events = [
            e
            for e in w.events
            if e["event"] == "damage" and e["actor"] == host and e["tick"] == fired["impact"]
        ]
        audit(w)
        return w, host, target, fired, len(impact_events), hp_before - w.units[target].hp

    def test_needs_crew_garrison_steps_paired_damage_occupant_independence_and_unload(self):
        rules = self._garrison_rules()
        # tc attacks [(3, 5), (11, 6)] vs raider armors [(3, 2), (11, 0), (4, 1)] => 3 + 6 = 9 per arrow.
        # Expected shots = spec.shots(1) + capacity_used // 2 (with cap=0 unarmed -> 0 shots).
        for count, expected_shots in ((0, 0), (1, 1), (2, 2), (3, 2), (4, 3)):
            with self.subTest(crew=count):
                w, host, target, fired, hits, lost = self._measure_single_volley(
                    rules, "tc", "raider", ("villager",) * count
                )
                if expected_shots == 0:
                    self.assertIsNone(fired)
                    self.assertEqual(lost, 0.0)
                    # Even an explicit attack order on an empty needs_crew building must not fire.
                    self.assertEqual(w.issue({1: [Order(host, "attack", w.contact_id(1, target))]})[0][2], "")
                    w.advance(until=w.time + 2.0)
                    self.assertEqual(w.counts["fire"], 0)
                    self.assertEqual(w.units[target].hp, 400)
                else:
                    self.assertEqual(fired["shots"], expected_shots)
                    self.assertEqual(hits, expected_shots)
                    self.assertEqual(lost, expected_shots * 9)

        # Occupant's own attack stats (99 vs 3) do NOT alter building per-arrow damage.
        _, _, _, fired_champ, hits_champ, lost_champ = self._measure_single_volley(
            rules, "tc", "raider", ("champion", "champion")
        )
        self.assertEqual((fired_champ["shots"], hits_champ, lost_champ), (2, 2, 18))

        # Per-arrow minimum damage floor: vs ironclad (50/50 armor), each arrow clamps to 1 -> 3 arrows = 3 dmg.
        _, _, _, fired_min, hits_min, lost_min = self._measure_single_volley(
            rules, "tc", "ironclad", ("villager",) * 4
        )
        self.assertEqual((fired_min["shots"], hits_min, lost_min), (3, 3, 3))

        # Tech sync on garrisoned building: fletching (+1 attack) raises class 3 from 5->6, leaves class 11=6
        # -> each arrow deals (6-2) + (6-0) = 10 -> 3 arrows = 30 damage.
        w_tech, host_tech, target_tech, fired_tech, hits_tech, lost_tech = self._measure_single_volley(
            rules, "tc", "raider", ("villager",) * 4, techs=("fletching",)
        )
        self.assertEqual(dict(w_tech.spec(w_tech.units[host_tech]).attacks), {3: 6, 11: 6})
        self.assertEqual((fired_tech["shots"], hits_tech, lost_tech), (3, 3, 30))

        # Unload empties needs_crew building and stops further fire.
        self.assertEqual(w_tech.issue({1: [Order(host_tech, "unload")]})[0][2], "")
        self.assertEqual(w_tech.units[host_tech].capacity_used, 0)
        fires_before = w_tech.counts["fire"]
        w_tech.advance(until=w_tech.time + 4.0)
        self.assertEqual(w_tech.counts["fire"], fires_before)
        audit(w_tech)

    def test_uncrewed_tower_minimum_range_capacity_cap_foundation_and_inflight_board(self):
        rules = self._garrison_rules()
        # tower (needs_crew=False, shots=1, minimum=2): attacks [(3,6),(11,4)] vs raider [(3,2),(11,0)] => 8/arrow.
        for count, expected_shots in ((0, 1), (1, 1), (2, 2)):
            with self.subTest(tower_crew=count):
                _, _, _, fired, hits, lost = self._measure_single_volley(
                    rules, "tower", "raider", ("villager",) * count, target_pos=(13.5, 10.0)
                )
                self.assertEqual((fired["shots"], hits, lost), (expected_shots, expected_shots, expected_shots * 8))

        # Target inside minimum range (tower footprint=2 centered at (8,10), edge x=9.0; raider r=0.25 at 10.5 => sep=1.25 < 2.0):
        # Even with 4 garrisoned villagers, tower must NOT fire inside minimum range.
        _, _, _, fired_close, _, lost_close = self._measure_single_volley(
            rules, "tower", "raider", ("villager",) * 4, target_pos=(10.5, 10.0)
        )
        self.assertIsNone(fired_close)
        self.assertEqual(lost_close, 0.0)

        # Unload on needs_crew=False tower reverts shot count to base spec.shots=1 (keeps firing).
        w_t, tower_id, target_id, fired_2, _, _ = self._measure_single_volley(
            rules, "tower", "raider", ("villager", "villager"), target_pos=(13.5, 10.0)
        )
        self.assertEqual(fired_2["shots"], 2)
        self.assertEqual(w_t.issue({1: [Order(tower_id, "unload")]})[0][2], "")
        self.assertEqual(w_t.units[tower_id].capacity_used, 0)
        fires_before = len([e for e in w_t.events if e["event"] == "fire" and e["actor"] == tower_id])
        w_t.advance(until=w_t.time + 3.0)
        fires_after = [e for e in w_t.events if e["event"] == "fire" and e["actor"] == tower_id]
        self.assertGreater(len(fires_after), fires_before)
        self.assertEqual(fires_after[-1]["shots"], 1)

        # Foundation cannot fire and rejects boarding; full building rejects extra boarding;
        # passenger boarding while a projectile is in flight dodges the hit as a miss.
        w = World(Grid.plain(24, 20), [Slot(1), Slot(2)], seed=47, rules=rules, hz=4)
        found = w.spawn(1, "tower", (6.0, 14.0), hp=1, foundation=True)
        v_test = w.spawn(1, "villager", (4.5, 14.0))
        self.assertFalse(armed(w.units[found], w.spec(w.units[found])))
        self.assertEqual(w.issue({1: [Order(v_test, "board", found)]})[0][2], "cannot_board")

        tc = w.spawn(1, "tc", (8.0, 8.0))
        crew = [w.spawn(1, "villager", (5.5, 6.5 + 0.7 * i)) for i in range(5)]
        # Race 5 villagers into garrison=4 TC -> 4 board, 5th gets 'full' and stays outside.
        w.issue({1: [Order(u, "board", tc) for u in crew]})
        w.advance(until=3.0)
        self.assertEqual(w.units[tc].capacity_used, 4)
        self.assertEqual(w.counts["full"], 1)
        outside = [u for u in crew if not w.units[u].inside]
        self.assertEqual(len(outside), 1)
        self.assertEqual(w.issue({1: [Order(outside[0], "board", tc)]})[0][2], "cannot_board")

        # Launch a slow ranged shot at an outside villager who boards a tower before impact -> miss, 0 dmg.
        shelter = w.spawn(1, "tower", (14.0, 6.0))
        runner = w.spawn(1, "villager", (14.0, 4.4))
        sniper = w.spawn(2, "tower", (20.0, 4.0))
        w.step()
        shot = next(s for s in w.shots if s.source == sniper and s.target == runner)
        self.assertGreater(shot.due, w.tick)
        self.assertEqual(w.issue({1: [Order(runner, "board", shelter)]})[0][2], "")
        while w.tick < shot.due:
            w.step()
        self.assertEqual(w.units[runner].inside, shelter)
        self.assertEqual(w.units[runner].hp, rules.types["villager"].hp)
        self.assertTrue(any(e["event"] == "miss" and e["actor"] == sniper and e["target"] == runner for e in w.events))
        audit(w)


if __name__ == "__main__":
    unittest.main()
