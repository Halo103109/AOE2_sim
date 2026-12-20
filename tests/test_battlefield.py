"""Standalone unit tests for sim.battlefield (CORE-06).

Exercises Battlefield directly against real World instances, combat.move,
and synthetic rules on real ``Grid(rows, heights=...)`` elevation without requiring
host combat.py hooks. Healing tests refresh the shared view at the outer tick level,
as the host does, because Battlefield never refreshes sight on its own.
"""
from __future__ import annotations

from dataclasses import replace
import json
from math import hypot
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.battlefield import Battlefield
from sim.combat import damage as base_damage, move, separation
from sim.economy import audit
from sim.model import Shot


def ElevatedGrid(rows, heights):
    """Real ``sim.map.Grid`` carrying immutable integer tile heights."""
    return Grid(rows, heights=heights)


class LegacyGrid:
    """Grid-like stand-in from before elevation existed: no ``elevation`` attribute."""


class InertGrid:
    """Grid-like stand-in whose ``elevation`` attribute is not callable."""
    elevation = None


def siege_rules():
    """Reference rules augmented with synthetic mangonel, monk, and paired-class siege."""
    data = Rules.load().export()
    data["types"]["mangonel"] = {
        "hp": 50,
        "speed": 0.6,
        "attack": 40,
        "pierce": False,
        "armor": 0,
        "shield": 6,
        "bonus": {"building": 35, "siege": 12},
        "reach": 7.0,
        "minimum": 3.0,
        "reload": 6.0,
        "projectile": 3.5,
        "accuracy": 1.0,
        "radius": 0.45,
        "sight": 9.0,
        "group": "siege",
        "age": 3,
        "producer": "workshop",
        "cost": [0, 160, 135, 0],
        "seconds": 46,
    }
    data["types"]["heavy_mortar"] = {
        "hp": 60,
        "speed": 0.5,
        "attack": 30,
        "pierce": False,
        "attacks": [[4, 30], [11, 40]],
        "armors": [[4, 0], [20, 0]],
        "reach": 8.0,
        "minimum": 3.0,
        "reload": 5.0,
        "projectile": 4.0,
        "radius": 0.45,
        "sight": 10.0,
        "group": "siege",
        "age": 3,
        "producer": "workshop",
        "cost": [0, 180, 150, 0],
        "seconds": 50,
    }
    data["types"]["plated_guard"] = {
        "hp": 120,
        "speed": 0.9,
        "attack": 6,
        "armor": 2,
        "shield": 2,
        "armors": [[4, 12], [11, 35]],
        "group": "infantry",
        "age": 3,
        "producer": "barracks",
        "cost": [60, 0, 30, 0],
        "seconds": 25,
    }
    data["types"]["monk"] = {
        "hp": 30,
        "speed": 0.8,
        "sight": 9.0,
        "radius": 0.25,
        "group": "monk",
        "age": 3,
        "producer": "town_center",
        "cost": [0, 0, 100, 0],
        "seconds": 51,
    }
    return Rules.from_dict(data)


def apply_volley(w: World, bf: Battlefield, shots):
    """Simulate host combat.resolve integration for a list of impact shots."""
    due = {}
    for shot in shots:
        target = w.units.get(shot.target)
        if (
            not target
            or target.inside
            or not shot.damage
            or (
                shot.radius >= 0
                and hypot(target.x - shot.aim[0], target.y - shot.aim[1]) > shot.radius
            )
        ):
            w.event("miss", shot.source, target=shot.target)
        else:
            due.setdefault(target.id, []).append(shot)
        for extra in bf.splash(w, shot):
            due.setdefault(extra.target, []).append(extra)

    fallen = []
    for key, hits in due.items():
        victim = w.units[key]
        for hit in hits:
            actual = min(victim.hp, hit.damage)
            victim.hp -= actual
            w.event(
                "damage",
                hit.source,
                target=key,
                damage=actual,
                weapon=hit.kind,
                overkill=hit.damage - actual,
                hp=victim.hp,
            )
            if actual and victim.hp == 0:
                fallen.append((victim, hit.source))
    for victim, source in fallen:
        if victim.id in w.units:
            w.kill(victim, source)


class EmptyAndStateTests(unittest.TestCase):
    def test_empty_or_none_config_preserves_old_behavior(self):
        rules = siege_rules()
        grid = ElevatedGrid(["." * 16] * 16, [[x // 8 for x in range(16)] for _ in range(16)])
        for cfg in (None, {}, {"schema": "sim.battlefield.v1"}):
            with self.subTest(cfg=cfg):
                bf = Battlefield(cfg)
                self.assertEqual(bf.state(), {})
                self.assertEqual(json.loads(json.dumps(bf.state())), {})

                w = World(grid, [Slot(1), Slot(2)], rules=rules)
                w.battlefield = bf
                a = w.spawn(1, "mangonel", (12.5, 8.5))
                b = w.spawn(2, "archer", (4.5, 8.5))
                c = w.spawn(2, "villager", (5.0, 8.5))
                monk = w.spawn(1, "monk", (11.5, 8.5))
                hurt = w.spawn(1, "knight", (10.5, 8.5), hp=50)

                self.assertEqual(bf.adjust(w, w.units[a], w.units[b], 20), 20)
                shot = Shot(1, a, 1, "mangonel", b, 40.0, w.units[b].pos, 0.45)
                self.assertEqual(bf.splash(w, shot), ())
                self.assertEqual(w.units[c].hp, rules.types["villager"].hp)
                self.assertEqual(bf.command(w, w.units[monk], Order(monk, "heal", hurt)), "cannot_heal")

                # Snapshot and fork must preserve attached Battlefield cleanly.
                snap = w.snapshot()
                forked = w.fork(snap)
                self.assertIsInstance(forked.battlefield, Battlefield)
                self.assertEqual(forked.battlefield.state(), {})


class ElevationTests(unittest.TestCase):
    def test_missing_elevation_api_defaults_to_zero(self):
        bf = Battlefield(
            {"elevation": {"high_multiplier": 1.25, "low_multiplier": 0.75}}
        )
        w = World(Grid.plain(20, 20), [Slot(1), Slot(2)], rules=siege_rules())
        a = w.spawn(1, "archer", (4.5, 8.5))
        b = w.spawn(2, "archer", (8.5, 8.5))
        # A real Grid without explicit heights is flat: elevation is 0 everywhere.
        self.assertTrue(callable(w.grid.elevation))
        self.assertEqual(w.grid.elevation(w.units[a].pos), 0)
        self.assertEqual(bf.adjust(w, w.units[a], w.units[b], 12), 12)
        # Objects without a (callable) elevation API keep the old zero default.
        for legacy in (LegacyGrid(), InertGrid()):
            with self.subTest(grid=type(legacy).__name__):
                w.grid = legacy
                self.assertEqual(bf.adjust(w, w.units[a], w.units[b], 12), 12)

    def test_high_low_equal_threshold_min_damage_and_zero(self):
        heights = [[0 if x < 8 else (1 if x < 12 else 3) for x in range(20)] for _ in range(16)]
        grid = ElevatedGrid(["." * 20] * 16, heights)
        bf = Battlefield(
            {
                "elevation": {
                    "high_multiplier": 1.25,
                    "low_multiplier": 0.75,
                    "threshold": 1.0,
                    "min_damage": 1.0,
                }
            }
        )
        w = World(grid, [Slot(1), Slot(2)], rules=siege_rules())
        low = w.spawn(1, "archer", (4.5, 8.5))      # h = 0
        mid = w.spawn(2, "archer", (9.5, 8.5))      # h = 1 (delta = 1 == threshold)
        high = w.spawn(2, "archer", (14.5, 8.5))    # h = 3 (delta = 3 > threshold)

        # Within or equal to threshold -> unchanged
        self.assertEqual(bf.adjust(w, w.units[mid], w.units[low], 10), 10)
        self.assertEqual(bf.adjust(w, w.units[low], w.units[mid], 10), 10)
        # Strictly above threshold -> high_multiplier
        self.assertEqual(bf.adjust(w, w.units[high], w.units[low], 12), 15.0)
        # Strictly below -threshold -> low_multiplier
        self.assertEqual(bf.adjust(w, w.units[low], w.units[high], 12), 9.0)
        # Downhill clamp to min_damage=1.0
        self.assertEqual(bf.adjust(w, w.units[low], w.units[high], 1), 1.0)
        # Accuracy miss (damage=0) stays 0
        self.assertEqual(bf.adjust(w, w.units[high], w.units[low], 0), 0)

    def test_elevation_reflects_symmetrically(self):
        width = 24
        left_h = [[0 if x < 10 else 2 for x in range(width)] for _ in range(12)]
        right_h = [list(reversed(row)) for row in left_h]
        bf = Battlefield({"elevation": {"high_multiplier": 1.25, "low_multiplier": 0.75}})
        results = []
        for sign, heights in ((1, left_h), (-1, right_h)):
            x = lambda v: v if sign == 1 else width - v
            w = World(ElevatedGrid(["." * width] * 12, heights), [Slot(1, facing=sign), Slot(2, facing=-sign)])
            a = w.spawn(1, "archer", (x(12.5), 6.5))
            b = w.spawn(2, "knight", (x(7.5), 6.5))
            results.append((
                bf.adjust(w, w.units[a], w.units[b], 8),
                bf.adjust(w, w.units[b], w.units[a], 8),
            ))
        self.assertEqual(results[0], results[1])
        self.assertEqual(results[0], (10.0, 6.0))


class SplashTests(unittest.TestCase):
    def test_splash_falloff_defense_boundaries_and_no_direct_hp_mutation(self):
        rules = siege_rules()
        w = World(Grid.plain(32, 24), [Slot(1), Slot(2)], rules=rules)
        bf = Battlefield(
            {
                "weapons": {
                    "mangonel": {
                        "radius": 2.0,
                        "inner_radius": 0.5,
                        "falloff": "linear",
                        "scale": 1.0,
                        "edge_scale": 0.25,
                    }
                }
            }
        )
        shooter = w.spawn(1, "mangonel", (4.5, 10.5))
        aim = (12.0, 10.0)
        primary = w.spawn(2, "archer", aim)
        # Mobile radius=0.25 -> edge distance = 0.75 - 0.25 = 0.5 (inside inner_radius -> factor=1.0)
        near_villager = w.spawn(2, "villager", (12.75, 10.0))
        # Knight radius=0.38, armor=2 -> center dist 1.63 -> edge dist 1.25 -> t=0.5 -> factor=0.625
        mid_knight = w.spawn(2, "knight", (13.63, 10.0))
        # Archer radius=0.25 -> center dist 2.25 -> edge dist 2.00 (exact outer edge -> factor=0.25)
        edge_archer = w.spawn(2, "archer", (14.25, 10.0))
        # Archer just outside radius (edge dist 2.05) -> missed
        far_archer = w.spawn(2, "archer", (14.30, 10.0))
        # 4x4 castle centered at (12.0, 13.0): edge at y=11.0 -> edge dist = 1.0 -> t=1/3 -> factor=0.75
        castle = w.spawn(2, "castle", (12.0, 13.0))

        shot = Shot(1, shooter, 1, "mangonel", primary, 40.0, aim, 0.45)
        extras = bf.splash(w, shot)

        # Does not mutate any unit HP directly
        self.assertEqual(w.units[near_villager].hp, rules.types["villager"].hp)
        self.assertEqual(w.units[mid_knight].hp, rules.types["knight"].hp)
        self.assertEqual(w.units[castle].hp, rules.types["castle"].hp)

        by_target = {s.target: s for s in extras}
        # Primary target never duplicated, far unit excluded
        self.assertNotIn(primary, by_target)
        self.assertNotIn(far_archer, by_target)
        self.assertEqual(set(by_target), {near_villager, mid_knight, edge_archer, castle})

        # Verify per-victim armor & bonus & falloff
        m_spec = w.players[1].types["mangonel"]
        self.assertEqual(by_target[near_villager].damage, base_damage(m_spec, w.spec(w.units[near_villager])))
        # Knight has armor=2 -> raw=38, factor=0.625 -> 23.75
        self.assertAlmostEqual(by_target[mid_knight].damage, 38.0 * 0.625)
        # Edge archer has armor=0 -> raw=40, factor=0.25 -> 10.0
        self.assertAlmostEqual(by_target[edge_archer].damage, 10.0)
        # Castle has armor=8, bonus building=+35 -> raw=(40-8)+35=67, factor=0.75 -> 50.25
        self.assertAlmostEqual(by_target[castle].damage, 67.0 * 0.75)

        # Merge into resolve-style volley and check HP + deaths + audit
        apply_volley(w, bf, [shot])
        self.assertNotIn(primary, w.units)
        self.assertNotIn(near_villager, w.units)
        self.assertAlmostEqual(w.units[mid_knight].hp, 100.0 - 23.75)
        self.assertAlmostEqual(w.units[edge_archer].hp, 30.0 - 10.0)
        self.assertAlmostEqual(w.units[castle].hp, 4800.0 - 50.25)
        audit(w)

    def test_flat_quadratic_zero_edge_and_paired_armor_classes(self):
        rules = siege_rules()
        w = World(Grid.plain(32, 24), [Slot(1), Slot(2)], rules=rules)
        aim = (10.0, 10.0)
        shooter = w.spawn(1, "heavy_mortar", (4.5, 10.5))
        primary = w.spawn(2, "villager", aim)
        # Plated guard radius=0.25, center at 11.25 -> edge dist 1.0
        # Attacks [(4, 30), (11, 40)] vs armors [(4, 12), (11, 35)] -> (30-12)+(40-35) = 23
        guard = w.spawn(2, "plated_guard", (11.25, 10.0))
        # Exact outer boundary (edge dist 2.0)
        edge_v = w.spawn(2, "villager", (12.25, 10.0))

        shot = Shot(1, shooter, 1, "heavy_mortar", primary, 30.0, aim, 0.45)

        # Quadratic falloff with edge_scale=0 -> edge_v gets 0 (excluded), guard at t=0.5 gets 0.25x
        bf_quad = Battlefield(
            {"weapons": {"heavy_mortar": {"radius": 2.0, "falloff": "quadratic"}}}
        )
        quad = {s.target: s.damage for s in bf_quad.splash(w, shot)}
        self.assertEqual(set(quad), {guard})
        self.assertAlmostEqual(quad[guard], 23.0 * 0.25)

        # Flat falloff with scale=0.5 -> both guard and edge_v hit at 0.5x
        bf_flat = Battlefield(
            {"weapons": {"heavy_mortar": {"radius": 2.0, "falloff": "flat", "scale": 0.5}}}
        )
        flat = {s.target: s.damage for s in bf_flat.splash(w, shot)}
        self.assertEqual(set(flat), {guard, edge_v})
        self.assertAlmostEqual(flat[guard], 23.0 * 0.5)
        # Villager has no paired armors -> fallback attack=30, armor=0 -> 30 * 0.5 = 15.0
        self.assertAlmostEqual(flat[edge_v], 15.0)

        # min_damage floor on positive-factor splash hit
        bf_min = Battlefield(
            {
                "weapons": {
                    "heavy_mortar": {
                        "radius": 2.0,
                        "falloff": "linear",
                        "scale": 0.1,
                        "edge_scale": 0.01,
                        "min_damage": 5.0,
                    }
                }
            }
        )
        floored = {s.target: s.damage for s in bf_min.splash(w, shot)}
        self.assertEqual(floored[guard], 5.0)
        self.assertEqual(floored[edge_v], 5.0)

    def test_excludes_garrisoned_units_and_handles_target_dodge_death_and_shooter_death(self):
        rules = siege_rules()
        w = World(Grid.plain(32, 24), [Slot(1), Slot(2)], rules=rules)
        bf = Battlefield(
            {"weapons": {"mangonel": {"radius": 2.0, "falloff": "flat", "scale": 0.5}}}
        )
        shooter = w.spawn(1, "mangonel", (4.5, 10.5))
        aim = (12.0, 10.0)
        primary = w.spawn(2, "archer", aim)
        bystander = w.spawn(2, "villager", (12.5, 10.0))
        garrisoned = w.spawn(2, "villager", (12.4, 10.0))
        tc = w.spawn(2, "town_center", (20.0, 10.0))
        # Place garrisoned unit inside TC while its last pos remains near aim
        w.units[garrisoned].inside = tc
        w.units[tc].capacity_used = 1

        shot = Shot(3, shooter, 1, "mangonel", primary, 40.0, aim, 0.45)

        # Case 1: Primary target dodges outside shot.radius (0.45) but stays inside splash
        # radius (2.0): the direct hit misses, so the blast still reaches it.
        dodged = w.fork()
        dodged.units[primary].x = 12.8
        extras_dodged = bf.splash(dodged, shot)
        self.assertEqual([s.target for s in extras_dodged], [primary, bystander])
        archer_raw = base_damage(rules.types["mangonel"], rules.types["archer"])
        self.assertEqual(extras_dodged[0].damage, archer_raw * 0.5)
        self.assertEqual(extras_dodged[1].damage, 20.0)

        # Case 2: Primary target dies AND shooter dies in flight before impact
        both_dead = w.fork()
        both_dead.kill(both_dead.units[primary], 0)
        both_dead.kill(both_dead.units[shooter], 0)
        extras_dead = bf.splash(both_dead, shot)
        self.assertEqual([s.target for s in extras_dead], [bystander])
        self.assertEqual(extras_dead[0].damage, 20.0)
        apply_volley(both_dead, bf, [shot])
        self.assertAlmostEqual(both_dead.units[bystander].hp, 5.0)
        self.assertEqual(both_dead.units[garrisoned].hp, 25.0)

        # Case 3: Primary target garrisons before impact
        garr = w.fork()
        garr.units[primary].inside = tc
        garr.units[tc].capacity_used = 2
        extras_garr = bf.splash(garr, shot)
        self.assertEqual([s.target for s in extras_garr], [bystander])

    def test_miss_policy_none_vs_splash(self):
        rules = siege_rules()
        w = World(Grid.plain(32, 24), [Slot(1), Slot(2)], rules=rules)
        shooter = w.spawn(1, "mangonel", (4.5, 10.5))
        aim = (12.0, 10.0)
        primary = w.spawn(2, "archer", aim)
        bystander = w.spawn(2, "villager", (12.5, 10.0))

        missed_shot = Shot(2, shooter, 1, "mangonel", primary, 0.0, aim, 0.45)

        bf_none = Battlefield({"weapons": {"mangonel": {"radius": 1.5, "on_miss": "none"}}})
        self.assertEqual(bf_none.splash(w, missed_shot), ())

        bf_stray = Battlefield(
            {
                "weapons": {
                    "mangonel": {
                        "radius": 1.5,
                        "falloff": "flat",
                        "on_miss": "splash",
                        "miss_scale": 0.5,
                    }
                }
            }
        )
        # An accuracy miss is not a direct hit, so the untouched primary at the aim point
        # is splashed like everyone else, scaled by miss_scale.
        extras = bf_stray.splash(w, missed_shot)
        self.assertEqual([s.target for s in extras], [primary, bystander])
        archer_raw = base_damage(rules.types["mangonel"], rules.types["archer"])
        self.assertAlmostEqual(extras[0].damage, archer_raw * 0.5)
        self.assertAlmostEqual(extras[1].damage, 20.0)

    def test_friendly_fire_modes_and_self_damage_in_asymmetric_teams(self):
        rules = siege_rules()
        # 2v1 team configuration: slots 1 & 2 on team 1, slot 3 on team 2
        w = World(
            Grid.plain(32, 24),
            [Slot(1, team=1), Slot(2, team=1), Slot(3, team=2)],
            rules=rules,
        )
        aim = (10.0, 10.0)
        shooter = w.spawn(1, "ram", (9.4, 10.0))
        primary = w.spawn(3, "archer", aim)
        enemy_bystander = w.spawn(3, "villager", (10.5, 10.0))
        own_knight = w.spawn(1, "knight", (10.5, 10.5))
        ally_knight = w.spawn(2, "knight", (10.5, 9.5))

        shot = Shot(1, shooter, 1, "ram", primary, 2.0, aim, -1.0)

        bf_none = Battlefield({"weapons": {"ram": {"radius": 2.0, "falloff": "flat", "friendly_fire": "none"}}})
        self.assertEqual({s.target for s in bf_none.splash(w, shot)}, {enemy_bystander})

        bf_own = Battlefield(
            {
                "weapons": {
                    "ram": {
                        "radius": 2.0,
                        "falloff": "flat",
                        "friendly_fire": "own",
                        "friendly_scale": 0.5,
                    }
                }
            }
        )
        own_hits = {s.target: s.damage for s in bf_own.splash(w, shot)}
        self.assertEqual(set(own_hits), {enemy_bystander, own_knight})
        self.assertEqual(own_hits[enemy_bystander], 2.0)
        # ram attack=2 vs knight armor=2 -> base_damage=1 -> * 0.5 = 0.5
        self.assertEqual(own_hits[own_knight], 0.5)

        bf_all = Battlefield(
            {
                "weapons": {
                    "ram": {
                        "radius": 2.0,
                        "falloff": "flat",
                        "friendly_fire": "all",
                        "friendly_scale": 0.5,
                    }
                }
            }
        )
        all_hits = {s.target: s.damage for s in bf_all.splash(w, shot)}
        self.assertEqual(set(all_hits), {enemy_bystander, own_knight, ally_knight})
        self.assertEqual(all_hits[ally_knight], 0.5)

        bf_self = Battlefield(
            {
                "weapons": {
                    "ram": {
                        "radius": 2.0,
                        "falloff": "flat",
                        "friendly_fire": "all",
                        "friendly_scale": 0.5,
                        "self_damage": True,
                    }
                }
            }
        )
        self_hits = {s.target: s.damage for s in bf_self.splash(w, shot)}
        self.assertIn(shooter, self_hits)

    def test_melee_splash_respects_coastline_while_ranged_siege_splashes_ships(self):
        rules = siege_rules()
        w = World(Grid.plain(24, 24, water_y=12), [Slot(1), Slot(2)], rules=rules)
        bf = Battlefield(
            {
                "weapons": {
                    "ram": {"radius": 2.0, "falloff": "flat"},
                    "mangonel": {"radius": 2.0, "falloff": "flat"},
                }
            }
        )
        ram = w.spawn(1, "ram", (8.5, 11.2))
        mang = w.spawn(1, "mangonel", (4.5, 11.2))
        target = w.spawn(2, "villager", (9.2, 11.5))
        ship = w.spawn(2, "galley", (9.2, 12.5))

        # Melee ram (reach=0.55 < 1) cannot splash mobile ship across coastline
        ram_shot = Shot(1, ram, 1, "ram", target, 2.0, w.units[target].pos, -1.0)
        self.assertEqual(bf.splash(w, ram_shot), ())

        # Ranged mangonel (reach=7 >= 1) CAN splash mobile ship across coastline
        mang_shot = Shot(1, mang, 1, "mangonel", target, 40.0, w.units[target].pos, 0.45)
        self.assertEqual([s.target for s in bf.splash(w, mang_shot)], [ship])

    def test_dead_shooter_preserves_player_tech_upgrades_and_ffa_is_hostile(self):
        rules = siege_rules()
        # Slot 1 has forging (+1 cavalry attack); Slots 1, 2, 3 are all solo (team=None -> hostile)
        w = World(
            Grid.plain(24, 20),
            [Slot(1, techs=("forging",)), Slot(2), Slot(3)],
            rules=rules,
        )
        bf = Battlefield(
            {
                "weapons": {
                    "knight": {"radius": 1.5, "falloff": "flat", "friendly_fire": "none"}
                },
                "healers": {"monk": {"range": 4.0, "rate": 4.0}},
            }
        )
        knight = w.spawn(1, "knight", (8.0, 10.0))
        monk = w.spawn(1, "monk", (6.0, 10.0))
        primary = w.spawn(2, "villager", (8.8, 10.0))
        slot2_v = w.spawn(2, "villager", (9.2, 10.0))
        slot3_v = w.spawn(3, "villager", (8.8, 10.5))
        own_v = w.spawn(1, "villager", (8.5, 9.5))

        shot = Shot(1, knight, 1, "knight", primary, 11.0, w.units[primary].pos, -1.0)
        # Kill shooter before impact; player 1's forging (+1 -> 11) must still apply
        w.kill(w.units[knight], 0)
        hits = {s.target: s.damage for s in bf.splash(w, shot)}
        self.assertEqual(hits, {slot2_v: 11.0, slot3_v: 11.0})
        self.assertNotIn(own_v, hits)

        # In FFA, solo slot 2 is hostile to slot 1 -> heal rejected as enemy_target
        h2 = w.contact_id(1, slot2_v)
        self.assertEqual(bf.command(w, w.units[monk], Order(monk, "heal", h2)), "enemy_target")

    def test_splash_reflection_symmetry(self):
        rules = siege_rules()
        width = 32
        bf = Battlefield(
            {
                "weapons": {
                    "mangonel": {
                        "radius": 2.0,
                        "inner_radius": 0.4,
                        "falloff": "linear",
                        "edge_scale": 0.2,
                        "friendly_fire": "all",
                        "friendly_scale": 0.5,
                    }
                }
            }
        )
        outcomes = []
        for sign in (1, -1):
            x = lambda v: v if sign == 1 else width - v
            w = World(
                Grid.plain(width, 20),
                [Slot(1, facing=sign), Slot(2, facing=-sign)],
                rules=rules,
            )
            shooter = w.spawn(1, "mangonel", (x(5.3), 10.0))
            aim = (x(12.3), 10.0)
            primary = w.spawn(2, "archer", aim)
            u_a = w.spawn(2, "knight", (x(13.7), 10.4))
            u_b = w.spawn(2, "villager", (x(11.6), 9.4))
            u_ally = w.spawn(1, "spearman", (x(12.8), 11.1))
            shot = Shot(2, shooter, 1, "mangonel", primary, 40.0, aim, 0.45)
            extras = bf.splash(w, shot)
            apply_volley(w, bf, [shot])
            outcomes.append((
                [(s.target, s.damage) for s in extras],
                [(uid, u.hp) for uid, u in sorted(w.units.items())],
            ))
        self.assertEqual(outcomes[0], outcomes[1])


class HealingTests(unittest.TestCase):
    def make_heal_bf(self, **overrides):
        cfg = {"range": 4.0, "rate": 4.0}
        cfg.update(overrides)
        return Battlefield({"healers": {"monk": cfg}})

    def test_heal_own_unit_approaches_caps_at_max_hp_and_idles(self):
        rules = siege_rules()
        for hz in (4, 10):
            with self.subTest(hz=hz):
                w = World(Grid.plain(32, 20), [Slot(1)], rules=rules, hz=hz)
                bf = self.make_heal_bf(range=3.0, rate=4.0)
                monk = w.spawn(1, "monk", (4.5, 10.5))
                knight = w.spawn(1, "knight", (11.5, 10.5), hp=95.0)

                self.assertEqual(bf.command(w, w.units[monk], Order(monk, "heal", knight)), "")
                self.assertEqual(w.units[monk].order, Order(monk, "heal", knight))
                self.assertEqual(w.observe(1).own[0].order, Order(monk, "heal", knight))

                # Approach with combat.travel + combat.move until healed to full
                healed_ticks = 0
                for _ in range(hz * 20):
                    w.tick += 1
                    moves = {}
                    before_hp = w.units[knight].hp
                    bf.plan(w, w.units[monk], moves)
                    if w.units[knight].hp > before_hp:
                        healed_ticks += 1
                    move(w, moves)
                    w._dirty = True
                    w._refresh()  # host freezes the next tick's shared view
                    if w.units[monk].order.verb == "idle":
                        break

                self.assertEqual(w.units[monk].order.verb, "idle")
                self.assertEqual(w.units[knight].hp, 100.0)
                # 5 HP needed at rate 4 HP/s -> ceil(5 / (4/hz)) ticks
                expected_ticks = 5 if hz == 4 else 13
                self.assertEqual(healed_ticks, expected_ticks)
                self.assertLessEqual(
                    separation(
                        w.units[monk],
                        w.units[knight],
                        w.spec(w.units[monk]),
                        w.spec(w.units[knight]),
                    ),
                    3.0 + 1e-8,
                )
                audit(w)

    def test_two_healers_and_already_full_hp_never_overheal(self):
        rules = siege_rules()
        w = World(Grid.plain(24, 20), [Slot(1)], rules=rules, hz=4)
        bf = self.make_heal_bf(range=4.0, rate=8.0)  # 2 HP per tick
        m1 = w.spawn(1, "monk", (6.5, 10.5))
        m2 = w.spawn(1, "monk", (7.5, 10.5))
        knight = w.spawn(1, "knight", (8.5, 10.5), hp=99.0)

        self.assertEqual(bf.command(w, w.units[m1], Order(m1, "heal", knight)), "")
        self.assertEqual(bf.command(w, w.units[m2], Order(m2, "heal", knight)), "")
        moves = {}
        bf.plan(w, w.units[m1], moves)
        bf.plan(w, w.units[m2], moves)
        self.assertEqual(w.units[knight].hp, 100.0)
        self.assertEqual(w.units[m1].order.verb, "idle")
        self.assertEqual(w.units[m2].order.verb, "idle")
        heal_events = [e for e in w.events if e["event"] == "heal"]
        self.assertEqual(len(heal_events), 1)
        self.assertEqual(heal_events[0]["amount"], 1.0)

        # Full HP target idles immediately without emitting heal event
        self.assertEqual(bf.command(w, w.units[m1], Order(m1, "heal", knight)), "")
        bf.plan(w, w.units[m1], {})
        self.assertEqual(w.units[m1].order.verb, "idle")
        self.assertEqual(len([e for e in w.events if e["event"] == "heal"]), 1)
        audit(w)

    def test_heal_visible_ally_via_public_handle_and_never_track_fog(self):
        rules = siege_rules()
        w = World(
            Grid.plain(40, 20),
            [Slot(1, team=1), Slot(2, team=1), Slot(3, team=2)],
            rules=rules,
            hz=4,
        )
        bf = self.make_heal_bf(range=3.0, rate=8.0)
        monk = w.spawn(1, "monk", (6.5, 10.5))
        ally_near = w.spawn(2, "knight", (11.5, 10.5), hp=60.0)
        ally_far = w.spawn(2, "knight", (32.5, 10.5), hp=60.0)
        enemy = w.spawn(3, "knight", (9.5, 10.5), hp=60.0)

        view = w.observe(1)
        ally_handle = w.contact_id(1, ally_near)
        enemy_handle = w.contact_id(1, enemy)
        self.assertIsNotNone(ally_handle)
        self.assertNotEqual(ally_handle, ally_near)

        # Raw internal referee ID of ally is rejected; unseen ally is rejected identically
        self.assertEqual(bf.command(w, w.units[monk], Order(monk, "heal", ally_near)), "no_visible_target")
        self.assertEqual(bf.command(w, w.units[monk], Order(monk, "heal", ally_far)), "no_visible_target")
        self.assertEqual(bf.command(w, w.units[monk], Order(monk, "heal", 9999)), "no_visible_target")
        # Visible enemy rejected
        self.assertEqual(bf.command(w, w.units[monk], Order(monk, "heal", enemy_handle)), "enemy_target")

        # Visible ally contact handle accepted and stored as public handle
        self.assertEqual(bf.command(w, w.units[monk], Order(monk, "heal", ally_handle)), "")
        self.assertEqual(w.units[monk].order, Order(monk, "heal", ally_handle))
        self.assertEqual(w.observe(1).own[0].order, Order(monk, "heal", ally_handle))
        self.assertIn(ally_handle, {c.id for c in view.visible})

        # Step closer and verify movement
        moves = {}
        bf.plan(w, w.units[monk], moves)
        self.assertIn(monk, moves)
        move(w, moves)
        w._dirty = True
        w._refresh()  # host freezes the next tick's shared view

        # Re-issuing identical order preserves existing path
        cached_path = list(w.units[monk].path)
        self.assertEqual(bf.command(w, w.units[monk], Order(monk, "heal", ally_handle)), "")
        self.assertEqual(w.units[monk].path, cached_path)

        # Case A: Ally leaves sight while its last-seen spot stays in view -> cleared from memory, healer idles
        w_vanish = w.fork()
        w_vanish.units[ally_near].x = 28.5
        w_vanish._dirty = True
        w_vanish._refresh()  # host freezes the next tick's shared view
        pos_before = w_vanish.units[monk].pos
        moves = {}
        bf.plan(w_vanish, w_vanish.units[monk], moves)
        self.assertEqual(moves, {})
        self.assertEqual(w_vanish.units[monk].pos, pos_before)
        self.assertEqual(w_vanish.units[monk].order.verb, "idle")

        # Case B: Ally is spotted by a scout, then scout dies -> ally remains in fog memory (not visible!)
        w_fog = World(
            Grid.plain(48, 20),
            [Slot(1, team=1), Slot(2, team=1)],
            rules=rules,
            hz=4,
        )
        m_fog = w_fog.spawn(1, "monk", (4.5, 10.5))
        scout = w_fog.spawn(1, "scout", (24.5, 10.5))
        ally_fog = w_fog.spawn(2, "knight", (26.5, 10.5), hp=50.0)
        fog_handle = w_fog.contact_id(1, ally_fog)
        self.assertIsNotNone(fog_handle)
        self.assertEqual(bf.command(w_fog, w_fog.units[m_fog], Order(m_fog, "heal", fog_handle)), "")
        # Kill the spotter scout -> ally_fog is now in fog memory, NOT in visible
        w_fog.kill(w_fog.units[scout], 0)
        fog_view = w_fog.observe(1)
        self.assertIn(fog_handle, {c.id for c in fog_view.memory})
        self.assertNotIn(fog_handle, {c.id for c in fog_view.visible})

        # plan() must NOT chase the fog-remembered position; must cancel to idle with no move
        pos_before = w_fog.units[m_fog].pos
        moves = {}
        bf.plan(w_fog, w_fog.units[m_fog], moves)
        self.assertEqual(moves, {})
        self.assertEqual(w_fog.units[m_fog].pos, pos_before)
        self.assertEqual(w_fog.units[m_fog].order.verb, "idle")

        # Issuing heal on a fog-remembered ally is also rejected
        self.assertEqual(
            bf.command(w_fog, w_fog.units[m_fog], Order(m_fog, "heal", fog_handle)),
            "no_visible_target",
        )

        # Replacement occupant at same spot gets a new handle; old dead handle cannot heal it
        w_rep = World(Grid.plain(24, 20), [Slot(1, team=1), Slot(2, team=1)], rules=rules)
        m_rep = w_rep.spawn(1, "monk", (6.5, 10.5))
        first_ally = w_rep.spawn(2, "knight", (9.5, 10.5), hp=50.0)
        old_handle = w_rep.contact_id(1, first_ally)
        w_rep.kill(w_rep.units[first_ally], 0)
        second_ally = w_rep.spawn(2, "knight", (9.5, 10.5), hp=50.0)
        new_handle = w_rep.contact_id(1, second_ally)
        self.assertNotEqual(old_handle, new_handle)
        self.assertEqual(
            bf.command(w_rep, w_rep.units[m_rep], Order(m_rep, "heal", old_handle)),
            "no_visible_target",
        )
        self.assertEqual(
            bf.command(w_rep, w_rep.units[m_rep], Order(m_rep, "heal", new_handle)),
            "",
        )

        # Complete end-to-end healing of visible ally using public handle
        for _ in range(4 * 30):
            w.tick += 1
            moves = {}
            bf.plan(w, w.units[monk], moves)
            move(w, moves)
            w._dirty = True
            w._refresh()  # host freezes the next tick's shared view
            if w.units[monk].order.verb == "idle":
                break
        self.assertEqual(w.units[ally_near].hp, 100.0)
        self.assertEqual(w.units[monk].order.verb, "idle")
        audit(w)

    def test_rejected_targets_dead_garrisoned_buildings_siege_self_and_excluded(self):
        rules = siege_rules()
        w = World(Grid.plain(32, 24, water_y=16), [Slot(1)], rules=rules)
        bf = self.make_heal_bf(exclude_groups=["ship"], exclude_kinds=["scout"])

        monk = w.spawn(1, "monk", (6.5, 10.5))
        knight = w.spawn(1, "knight", (8.5, 10.5), hp=50.0)
        ram = w.spawn(1, "ram", (8.5, 11.5), hp=50.0)
        mangonel = w.spawn(1, "mangonel", (8.5, 12.5), hp=20.0)
        house = w.spawn(1, "house", (10.0, 10.0), hp=100.0)
        foundation = w.spawn(1, "house", (14.0, 10.0), hp=1.0, foundation=True)
        scout = w.spawn(1, "scout", (7.5, 10.5), hp=20.0)
        ship = w.spawn(1, "galley", (6.5, 16.5), hp=50.0)
        tc = w.spawn(1, "town_center", (20.0, 10.0))
        garrisoned = w.spawn(1, "villager", (8.0, 10.0), hp=10.0)
        w.units[garrisoned].inside = tc
        w.units[tc].capacity_used = 1

        # Non-healer unit cannot heal
        self.assertEqual(bf.command(w, w.units[knight], Order(knight, "heal", monk)), "cannot_heal")
        # Wrong verb / wrong actor / non-int target
        self.assertEqual(bf.command(w, w.units[monk], Order(monk, "move", knight)), "unknown")
        self.assertEqual(bf.command(w, w.units[monk], Order(knight, "heal", knight)), "unavailable")
        self.assertEqual(bf.command(w, w.units[monk], Order(monk, "heal", True)), "invalid_target")
        # Self heal blocked by default
        self.assertEqual(bf.command(w, w.units[monk], Order(monk, "heal", monk)), "self_target")
        # Garrisoned target
        self.assertEqual(bf.command(w, w.units[monk], Order(monk, "heal", garrisoned)), "garrisoned")
        # Buildings (finished & foundation)
        self.assertEqual(bf.command(w, w.units[monk], Order(monk, "heal", house)), "ineligible_target")
        self.assertEqual(bf.command(w, w.units[monk], Order(monk, "heal", foundation)), "ineligible_target")
        # Siege units
        self.assertEqual(bf.command(w, w.units[monk], Order(monk, "heal", ram)), "ineligible_target")
        self.assertEqual(bf.command(w, w.units[monk], Order(monk, "heal", mangonel)), "ineligible_target")
        # Configured exclude_groups & exclude_kinds
        self.assertEqual(bf.command(w, w.units[monk], Order(monk, "heal", ship)), "ineligible_target")
        self.assertEqual(bf.command(w, w.units[monk], Order(monk, "heal", scout)), "ineligible_target")
        # Dead target
        dead_id = w.spawn(1, "villager", (7.5, 9.5), hp=10.0)
        w.kill(w.units[dead_id], 0)
        self.assertEqual(bf.command(w, w.units[monk], Order(monk, "heal", dead_id)), "no_visible_target")
        # Garrisoned healer cannot accept command
        w.units[monk].inside = tc
        self.assertEqual(bf.command(w, w.units[monk], Order(monk, "heal", knight)), "unavailable")

        # Self heal allowed when explicitly enabled
        w.units[monk].inside = 0
        w.units[monk].hp = 15.0
        bf_self = self.make_heal_bf(self_heal=True, rate=8.0)
        self.assertEqual(bf_self.command(w, w.units[monk], Order(monk, "heal", monk)), "")
        bf_self.plan(w, w.units[monk], {})
        self.assertEqual(w.units[monk].hp, 17.0)

    def test_heal_interruptions_order_change_death_garrison_and_target_retreat(self):
        rules = siege_rules()
        w = World(Grid.plain(32, 20), [Slot(1)], rules=rules, hz=4)
        bf = self.make_heal_bf(range=3.0, rate=8.0)
        monk = w.spawn(1, "monk", (6.5, 10.5))
        knight = w.spawn(1, "knight", (8.5, 10.5), hp=50.0)
        tc = w.spawn(1, "town_center", (20.0, 10.0))

        self.assertEqual(bf.command(w, w.units[monk], Order(monk, "heal", knight)), "")
        bf.plan(w, w.units[monk], {})
        self.assertEqual(w.units[knight].hp, 52.0)

        # Interruption 1: new order replaces heal
        w_move = w.fork()
        w_move.units[monk].assign(Order(monk, "move", point=(2.5, 10.5)))
        bf.plan(w_move, w_move.units[monk], {})
        self.assertEqual(w_move.units[knight].hp, 52.0)

        # Interruption 2: target killed mid-heal -> healer idles
        w_dead = w.fork()
        w_dead.kill(w_dead.units[knight], 0)
        bf.plan(w_dead, w_dead.units[monk], {})
        self.assertEqual(w_dead.units[monk].order.verb, "idle")

        # Interruption 3: target garrisons mid-heal -> healer idles
        w_garr = w.fork()
        w_garr.units[knight].inside = tc
        w_garr.units[tc].capacity_used = 1
        bf.plan(w_garr, w_garr.units[monk], {})
        self.assertEqual(w_garr.units[monk].order.verb, "idle")
        self.assertEqual(w_garr.units[knight].hp, 52.0)

        # Interruption 4: healer garrisons mid-heal -> no healing occurs
        w_inside = w.fork()
        w_inside.units[monk].inside = tc
        bf.plan(w_inside, w_inside.units[monk], {})
        self.assertEqual(w_inside.units[knight].hp, 52.0)

        # Target moves out of range (own unit) -> healer chases and resumes healing
        w_chase = w.fork()
        w_chase.units[knight].x = 12.5
        moves = {}
        bf.plan(w_chase, w_chase.units[monk], moves)
        self.assertIn(monk, moves)
        self.assertEqual(w_chase.units[knight].hp, 52.0)
        move(w_chase, moves)
        self.assertGreater(w_chase.units[monk].x, 6.5)

    def test_heal_approach_and_ticks_reflect_symmetrically(self):
        rules = siege_rules()
        width = 28
        bf = self.make_heal_bf(range=2.5, rate=8.0)
        traces = []
        for sign in (1, -1):
            x = lambda v: v if sign == 1 else width - v
            w = World(Grid.plain(width, 16), [Slot(1, facing=sign)], rules=rules, hz=4)
            monk = w.spawn(1, "monk", (x(5.5), 8.5))
            knight = w.spawn(1, "knight", (x(16.5), 8.5), hp=84.0)
            for y in range(6, 11):
                w.spawn(1, "wall", (x(11.5), y + 0.5))
            self.assertEqual(bf.command(w, w.units[monk], Order(monk, "heal", knight)), "")

            rows = []
            for _ in range(120):
                w.tick += 1
                moves = {}
                bf.plan(w, w.units[monk], moves)
                move(w, moves)
                w._dirty = True
                w._refresh()  # host freezes the next tick's shared view
                rows.append((
                    round(x(w.units[monk].x), 6),
                    round(w.units[monk].y, 6),
                    w.units[knight].hp,
                    w.units[monk].order.verb,
                ))
                if w.units[monk].order.verb == "idle":
                    break
            self.assertEqual(w.units[knight].hp, 100.0)
            traces.append(rows)
        self.assertEqual(traces[0], traces[1])


    def test_combined_siege_elevation_dodge_splash_and_heal_flow(self):
        rules = siege_rules()
        heights = [[2 if x < 10 else 0 for x in range(32)] for _ in range(20)]
        grid = ElevatedGrid(["." * 32] * 20, heights)
        bf = Battlefield(
            {
                "schema": "sim.battlefield.v1",
                "weapons": {
                    "mangonel": {
                        "radius": 2.0,
                        "inner_radius": 0.5,
                        "falloff": "linear",
                        "edge_scale": 0.25,
                        "friendly_fire": "none",
                    }
                },
                "elevation": {"high_multiplier": 1.25, "low_multiplier": 0.75},
                "healers": {"monk": {"range": 3.5, "rate": 8.0}},
            }
        )
        w = World(grid, [Slot(1), Slot(2)], rules=rules, hz=4)
        w.battlefield = bf

        # High-ground mangonel (h=2) fires at low-ground archer (h=0)
        mangonel = w.spawn(1, "mangonel", (7.5, 10.0))
        aim = (13.5, 10.0)
        primary = w.spawn(2, "archer", aim)
        survivor = w.spawn(2, "knight", (14.5, 10.0))
        monk = w.spawn(2, "monk", (19.5, 10.0))

        raw = base_damage(w.spec(w.units[mangonel]), w.spec(w.units[primary]))
        elevated = bf.adjust(w, w.units[mangonel], w.units[primary], raw)
        self.assertEqual(elevated, 50.0)  # 40 * 1.25
        shot = Shot(3, mangonel, 1, "mangonel", primary, elevated, aim, 0.45)

        # During flight, primary dodges out of shot.radius using combat.move
        for _ in range(3):
            w.tick += 1
            move(w, {primary: (w.units[primary].x + 0.24, w.units[primary].y)})
            w._dirty = True
            w._refresh()  # host freezes the next tick's shared view
        self.assertGreater(hypot(w.units[primary].x - aim[0], w.units[primary].y - aim[1]), shot.radius)

        # Impact: primary dodged the direct hit (miss) but is still inside the blast, so it
        # takes exactly one splash hit (not the elevated direct 50) and dies; knight is hurt.
        expected = {e.target: e.damage for e in bf.splash(w, shot)}
        self.assertIn(primary, expected)
        self.assertLess(expected[primary], elevated)
        apply_volley(w, bf, [shot])
        primary_hits = [e for e in w.events if e["event"] == "damage" and e["target"] == primary]
        self.assertEqual(len(primary_hits), 1)
        self.assertEqual(primary_hits[0]["damage"] + primary_hits[0]["overkill"], expected[primary])
        self.assertNotIn(primary, w.units)
        self.assertLess(w.units[survivor].hp, 100.0)

        # Defender monk heals wounded knight back to full HP
        self.assertEqual(bf.command(w, w.units[monk], Order(monk, "heal", survivor)), "")
        for _ in range(4 * 25):
            w.tick += 1
            moves = {}
            bf.plan(w, w.units[monk], moves)
            move(w, moves)
            w._dirty = True
            w._refresh()  # host freezes the next tick's shared view
            if w.units[monk].order.verb == "idle":
                break
        self.assertEqual(w.units[survivor].hp, 100.0)
        self.assertEqual(w.units[monk].order.verb, "idle")
        audit(w)


class IntegrationRegressionTests(unittest.TestCase):
    """Regressions found while integrating CORE-03 terrain with CORE-06 battlefield."""

    def splash_world(self, **weapon):
        rules = siege_rules()
        w = World(Grid.plain(32, 24), [Slot(1, team=1), Slot(2, team=2)], rules=rules)
        cfg = {"radius": 2.0, "falloff": "flat", "scale": 0.5}
        cfg.update(weapon)
        bf = Battlefield({"weapons": {"mangonel": cfg}})
        shooter = w.spawn(1, "mangonel", (4.5, 10.5))
        aim = (12.0, 10.0)
        primary = w.spawn(2, "archer", aim)
        bystander = w.spawn(2, "villager", (12.5, 10.0))
        return rules, w, bf, shooter, aim, primary, bystander

    # --- elevation -------------------------------------------------------------------

    def test_real_grid_heights_drive_adjust_and_survive_world_copy(self):
        heights = [[3 if x < 6 else 0 for x in range(16)] for _ in range(12)]
        grid = Grid(["." * 16] * 12, heights=heights)
        w = World(grid, [Slot(1), Slot(2)], rules=siege_rules())
        self.assertIsNot(w.grid, grid)
        self.assertEqual(w.grid.heights, grid.heights)
        bf = Battlefield({"elevation": {"high_multiplier": 1.5, "low_multiplier": 0.5,
                                        "threshold": 2.0}})
        hill = w.spawn(1, "archer", (2.5, 6.5))
        flat = w.spawn(2, "archer", (10.5, 6.5))
        self.assertEqual(w.grid.elevation(w.units[hill].pos), 3)
        self.assertEqual(bf.adjust(w, w.units[hill], w.units[flat], 8), 12.0)
        self.assertEqual(bf.adjust(w, w.units[flat], w.units[hill], 8), 4.0)
        # Heights stay with the referee grid through snapshot and fork.
        forked = w.fork(w.snapshot())
        self.assertEqual(bf.adjust(forked, forked.units[hill], forked.units[flat], 8), 12.0)

    def test_generated_landscape_heights_feed_elevation(self):
        from sim.landscape import layout
        from sim.match import Match, openings

        book = dict(openings(), landscape={
            "hills": {"count_per_seat": 2, "max_height": 3, "radius": 5}})
        grid, _, _ = layout(Match(teams=(None, None), terrain="open"), False, book, seed=11)
        cells = [(x, y) for y, row in enumerate(grid.rows) for x, c in enumerate(row) if c == "."]
        top = max(cells, key=lambda c: (grid.heights[c[1]][c[0]], c))
        low = min(cells, key=lambda c: (grid.heights[c[1]][c[0]], c))
        self.assertGreater(grid.heights[top[1]][top[0]], grid.heights[low[1]][low[0]])
        w = World(grid, [Slot(1), Slot(2)], rules=siege_rules())
        a = w.spawn(1, "archer", (top[0] + 0.5, top[1] + 0.5))
        b = w.spawn(2, "archer", (low[0] + 0.5, low[1] + 0.5))
        bf = Battlefield({"elevation": {"high_multiplier": 1.25, "low_multiplier": 0.75}})
        self.assertEqual(bf.adjust(w, w.units[a], w.units[b], 8), 10.0)
        self.assertEqual(bf.adjust(w, w.units[b], w.units[a], 8), 6.0)

    # --- splash primary-target handling ----------------------------------------------

    def test_direct_hit_primary_is_excluded_and_hit_only_once(self):
        rules, w, bf, shooter, aim, primary, bystander = self.splash_world()
        shot = Shot(3, shooter, 1, "mangonel", primary, 10.0, aim, 0.45)
        self.assertEqual([e.target for e in bf.splash(w, shot)], [bystander])
        apply_volley(w, bf, [shot])
        hits = [e for e in w.events if e["event"] == "damage" and e["target"] == primary]
        self.assertEqual([h["damage"] for h in hits], [10.0])
        # A shot without hit radius (melee, radius < 0) is a direct hit wherever it lands.
        melee = Shot(3, shooter, 1, "mangonel", primary, 10.0, (12.3, 10.0), -1.0)
        self.assertEqual([e.target for e in bf.splash(w, melee)], [bystander])

    def test_dodged_primary_inside_blast_is_splashed_unless_ineligible(self):
        rules, w, bf, shooter, aim, primary, bystander = self.splash_world()
        shot = Shot(3, shooter, 1, "mangonel", primary, 40.0, aim, 0.45)
        archer_raw = base_damage(rules.types["mangonel"], rules.types["archer"])

        dodged = w.fork()
        dodged.units[primary].x = 13.0
        got = {e.target: e.damage for e in bf.splash(dodged, shot)}
        self.assertEqual(got, {primary: archer_raw * 0.5, bystander: 20.0})
        apply_volley(dodged, bf, [shot])
        self.assertEqual(sum(1 for e in dodged.events
                             if e["event"] == "damage" and e["target"] == primary), 1)
        self.assertEqual(sum(1 for e in dodged.events
                             if e["event"] == "miss" and e["target"] == primary), 1)

        # Moved out of the blast entirely -> no splash on the primary.
        fled = w.fork()
        fled.units[primary].x = 16.0
        self.assertEqual([e.target for e in bf.splash(fled, shot)], [bystander])

        # Dead primary (removed) or garrisoned primary -> never splashed.
        dead = w.fork()
        dead.kill(dead.units[primary], 0)
        self.assertEqual([e.target for e in bf.splash(dead, shot)], [bystander])
        inside = w.fork()
        tc = inside.spawn(2, "town_center", (24.0, 10.0))
        inside.units[primary].x = 12.8
        inside.units[primary].inside = tc
        inside.units[tc].capacity_used = 1
        self.assertEqual([e.target for e in bf.splash(inside, shot)], [bystander])

        # Shooter died in flight: dodged primary still splashed with owner's definition.
        orphan = w.fork()
        orphan.units[primary].x = 13.0
        orphan.kill(orphan.units[shooter], 0)
        self.assertEqual({e.target: e.damage for e in bf.splash(orphan, shot)}, got)

    def test_dodged_friendly_primary_follows_friendly_fire_rules(self):
        rules = siege_rules()
        w = World(Grid.plain(32, 24), [Slot(1, team=1), Slot(2, team=1), Slot(3, team=2)],
                  rules=rules)
        shooter = w.spawn(1, "mangonel", (4.5, 10.5))
        aim = (12.0, 10.0)
        own = w.spawn(1, "archer", (13.0, 10.0))     # dodged, own unit
        ally = w.spawn(2, "archer", (11.0, 10.0))    # dodged, teammate
        foe = w.spawn(3, "villager", (12.0, 11.0))
        archer_raw = base_damage(rules.types["mangonel"], rules.types["archer"])
        for target in (own, ally):
            shot = Shot(3, shooter, 1, "mangonel", target, 40.0, aim, 0.45)
            for mode, expect in (
                ("none", set()),
                ("own", {own}),
                ("all", {own, ally}),
            ):
                with self.subTest(target=target, mode=mode):
                    cfg = {"radius": 2.0, "falloff": "flat", "scale": 0.5, "friendly_fire": mode}
                    if mode != "none":
                        cfg["friendly_scale"] = 0.5
                    bf = Battlefield({"weapons": {"mangonel": cfg}})
                    got = {e.target: e.damage for e in bf.splash(w, shot)}
                    self.assertEqual(set(got) - {foe}, expect)
                    self.assertIn(foe, got)
                    for victim in expect:
                        self.assertEqual(got[victim], archer_raw * 0.25)

    def test_accuracy_miss_obeys_on_miss_for_primary(self):
        rules, w, bf_none, shooter, aim, primary, bystander = self.splash_world(on_miss="none")
        missed = Shot(3, shooter, 1, "mangonel", primary, 0.0, aim, 0.45)
        self.assertEqual(bf_none.splash(w, missed), ())

        bf_miss = Battlefield({"weapons": {"mangonel": {
            "radius": 2.0, "falloff": "flat", "scale": 0.5, "on_miss": "splash",
            "miss_scale": 0.5}}})
        archer_raw = base_damage(rules.types["mangonel"], rules.types["archer"])
        got = {e.target: e.damage for e in bf_miss.splash(w, missed)}
        self.assertEqual(got, {primary: archer_raw * 0.25, bystander: 10.0})
        apply_volley(w, bf_miss, [missed])
        hits = [e for e in w.events if e["event"] == "damage" and e["target"] == primary]
        self.assertEqual([h["damage"] for h in hits], [archer_raw * 0.25])

    def test_frozen_attacker_spec_ignores_research_during_flight(self):
        rules, w, bf, shooter, aim, primary, bystander = self.splash_world()
        frozen = w.players[1].types["mangonel"]
        shot = Shot(3, shooter, 1, "mangonel", primary, 40.0, aim, 0.45)
        before = bf.splash(w, shot)
        # Research completes after launch and before impact.
        w.players[1].types["mangonel"] = replace(frozen, attack=frozen.attack * 2)
        upgraded = {e.target: e.damage for e in bf.splash(w, shot)}
        self.assertEqual(upgraded[bystander], 40.0)   # default: owner's current definition
        self.assertEqual(bf.splash(w, shot, attacker=frozen), before)
        self.assertEqual(bf.splash(w, shot, attacker=None),
                         tuple(e for e in bf.splash(w, shot)))
        # The frozen spec still applies after the shooter dies in flight.
        w.kill(w.units[shooter], 0)
        self.assertEqual(bf.splash(w, shot, attacker=frozen), before)
        for bad in ("mangonel", 1, {"attack": 40}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                bf.splash(w, shot, attacker=bad)

    # --- healing: frozen view, partner, defeated ---------------------------------------

    def heal_world(self, slots):
        rules = siege_rules()
        w = World(Grid.plain(48, 20), slots, rules=rules, hz=4)
        bf = Battlefield({"healers": {"monk": {"range": 3.0, "rate": 8.0}}})
        monk = w.spawn(1, "monk", (6.5, 10.5))
        ally = w.spawn(2, "knight", (8.5, 10.5), hp=60.0)
        w._refresh()
        return w, bf, monk, ally, w.contact_id(1, ally)

    def test_heal_never_refreshes_and_uses_the_frozen_view(self):
        w, bf, monk, ally, handle = self.heal_world([Slot(1, team=1), Slot(2, team=1)])
        calls = []
        real = w._refresh
        w._refresh = lambda: calls.append(w.tick)
        self.assertEqual(bf.command(w, w.units[monk], Order(monk, "heal", handle)), "")

        # The ally walks out of sight after the view was frozen this tick.
        w.units[ally].x = 40.5
        w._dirty = True
        bf.command(w, w.units[monk], Order(monk, "heal", handle))
        bf.plan(w, w.units[monk], {})
        self.assertEqual(calls, [])
        self.assertTrue(w._dirty)
        self.assertIn(ally, w.players[1].visible)
        self.assertEqual(w.units[monk].order, Order(monk, "heal", handle))

        # Only the host's outer refresh changes what the healer can see.
        w._refresh = real
        w._refresh()
        bf.plan(w, w.units[monk], {})
        self.assertEqual(w.units[monk].order.verb, "idle")
        self.assertEqual(bf.command(w, w.units[monk], Order(monk, "heal", handle)),
                         "no_visible_target")

        # A unit that appeared since the last refresh cannot be targeted until refreshed.
        fresh = w.spawn(2, "knight", (7.5, 11.5), hp=50.0)
        self.assertNotIn(fresh, w.players[1].handles)
        self.assertIsNone(w.players[1].handles.get(fresh))

    def test_partner_overrides_allied_for_healing(self):
        w, bf, monk, ally, handle = self.heal_world([Slot(1, team=1), Slot(2, team=2)])
        self.assertEqual(bf.command(w, w.units[monk], Order(monk, "heal", handle)), "enemy_target")

        # Truce: combat protection says allied, but there is no partnership.
        w.allied = lambda a, b: True
        self.assertEqual(bf.command(w, w.units[monk], Order(monk, "heal", handle)), "")
        w.partner = lambda a, b: w.players[a].slot.side == w.players[b].slot.side
        self.assertEqual(bf.command(w, w.units[monk], Order(monk, "heal", handle)), "enemy_target")

        # A cross-team alliance is a partner even if allied() were to disagree.
        w.allied = lambda a, b: w.players[a].slot.side == w.players[b].slot.side
        w.partner = lambda a, b: True
        self.assertEqual(bf.command(w, w.units[monk], Order(monk, "heal", handle)), "")
        bf.plan(w, w.units[monk], {})
        self.assertEqual(w.units[ally].hp, 62.0)

        # Alliance downgraded to truce mid-heal -> healer stops at once.
        w.allied = lambda a, b: True
        w.partner = lambda a, b: a == b
        bf.plan(w, w.units[monk], {})
        self.assertEqual(w.units[ally].hp, 62.0)
        self.assertEqual(w.units[monk].order.verb, "idle")

    def test_units_of_defeated_players_cannot_be_healed(self):
        w, bf, monk, ally, handle = self.heal_world([Slot(1, team=1), Slot(2, team=1)])
        self.assertEqual(bf.command(w, w.units[monk], Order(monk, "heal", handle)), "")
        bf.plan(w, w.units[monk], {})
        self.assertEqual(w.units[ally].hp, 62.0)
        w.players[2].defeated = True
        bf.plan(w, w.units[monk], {})
        self.assertEqual(w.units[ally].hp, 62.0)
        self.assertEqual(w.units[monk].order.verb, "idle")
        self.assertEqual(bf.command(w, w.units[monk], Order(monk, "heal", handle)),
                         "defeated_target")


class InvalidConfigTests(unittest.TestCase):
    def test_invalid_configs_are_rejected(self):
        bad_configs = [
            [],
            "invalid",
            123,
            True,
            {"unknown": {}},
            {"schema": "sim.battlefield.v99"},
            {"weapons": []},
            {"weapons": {"": {"radius": 1.0}}},
            {"weapons": {"mangonel": "bad"}},
            {"weapons": {"mangonel": {}}},
            {"weapons": {"mangonel": {"radius": 0}}},
            {"weapons": {"mangonel": {"radius": -1.0}}},
            {"weapons": {"mangonel": {"radius": True}}},
            {"weapons": {"mangonel": {"radius": float("nan")}}},
            {"weapons": {"mangonel": {"radius": float("inf")}}},
            {"weapons": {"mangonel": {"radius": 1.0, "typo": 1}}},
            {"weapons": {"mangonel": {"radius": 1.0, "inner_radius": 1.5}}},
            {"weapons": {"mangonel": {"radius": 1.0, "inner_radius": -0.1}}},
            {"weapons": {"mangonel": {"radius": 1.0, "falloff": "cubic"}}},
            {"weapons": {"mangonel": {"radius": 1.0, "scale": 0}}},
            {"weapons": {"mangonel": {"radius": 1.0, "edge_scale": 1.5}}},
            {"weapons": {"mangonel": {"radius": 1.0, "edge_scale": -0.1}}},
            {"weapons": {"mangonel": {"radius": 1.0, "falloff": "flat", "edge_scale": 0.5}}},
            {"weapons": {"mangonel": {"radius": 1.0, "inner_radius": 1.0, "edge_scale": 0.5}}},
            {"weapons": {"mangonel": {"radius": 1.0, "friendly_fire": "sometimes"}}},
            {"weapons": {"mangonel": {"radius": 1.0, "friendly_fire": "none", "friendly_scale": 0.5}}},
            {"weapons": {"mangonel": {"radius": 1.0, "friendly_fire": "all", "friendly_scale": 0.0}}},
            {"weapons": {"mangonel": {"radius": 1.0, "friendly_fire": "none", "self_damage": True}}},
            {"weapons": {"mangonel": {"radius": 1.0, "friendly_fire": "all", "self_damage": 1}}},
            {"weapons": {"mangonel": {"radius": 1.0, "on_miss": "explode"}}},
            {"weapons": {"mangonel": {"radius": 1.0, "on_miss": "none", "miss_scale": 0.5}}},
            {"weapons": {"mangonel": {"radius": 1.0, "on_miss": "splash", "miss_scale": 0.0}}},
            {"weapons": {"mangonel": {"radius": 1.0, "min_damage": -1}}},
            {"elevation": []},
            {"elevation": {"unknown": 1}},
            {"elevation": {"high_multiplier": 0.9}},
            {"elevation": {"high_multiplier": True}},
            {"elevation": {"low_multiplier": 0.0}},
            {"elevation": {"low_multiplier": 1.2}},
            {"elevation": {"threshold": -0.5}},
            {"elevation": {"min_damage": -1.0}},
            {"healers": []},
            {"healers": {"": {"range": 4, "rate": 4}}},
            {"healers": {"monk": "bad"}},
            {"healers": {"monk": {"range": 4}}},
            {"healers": {"monk": {"rate": 4}}},
            {"healers": {"monk": {"range": -1, "rate": 4}}},
            {"healers": {"monk": {"range": 4, "rate": 0}}},
            {"healers": {"monk": {"range": 4, "rate": True}}},
            {"healers": {"monk": {"range": 4, "rate": float("inf")}}},
            {"healers": {"monk": {"range": 4, "rate": 4, "self_heal": "no"}}},
            {"healers": {"monk": {"range": 4, "rate": 4, "exclude_groups": "ship"}}},
            {"healers": {"monk": {"range": 4, "rate": 4, "exclude_groups": [""]}}},
            {"healers": {"monk": {"range": 4, "rate": 4, "exclude_kinds": [123]}}},
            {"healers": {"monk": {"range": 4, "rate": 4, "extra": 1}}},
        ]
        for cfg in bad_configs:
            with self.subTest(cfg=cfg):
                with self.assertRaises(ValueError):
                    Battlefield(cfg)


if __name__ == "__main__":
    unittest.main()
