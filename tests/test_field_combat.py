"""Real-World integration tests for Battlefield elevation, splash, and FieldShot."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict
import importlib
import json
import sys
import unittest

from sim import Grid, Order, Rules, Slot, World, combat
from sim.battlefield import Battlefield, FieldShot
from sim.model import Shot


def _rules_with_splash_and_healer():
    cfg = Rules.load().export()
    cfg["types"]["mangonel"] = {
        "hp": 50,
        "speed": 0.6,
        "sight": 9,
        "radius": 0.45,
        "group": "siege",
        "cost": [0, 160, 135, 0],
        "seconds": 46,
        "age": 3,
        "producer": "workshop",
        "attack": 40,
        "pierce": False,
        "armor": 0,
        "shield": 6,
        "reach": 7.0,
        "minimum": 2.0,
        "reload": 6.0,
        "windup": 0.0,
        "projectile": 3.5,
        "accuracy": 1.0,
        "shots": 1,
    }
    cfg["types"]["inaccurate_mortar"] = dict(
        cfg["types"]["mangonel"],
        accuracy=0.0,
        attack=40,
    )
    cfg["types"]["cleaver"] = {
        "hp": 120,
        "speed": 1.0,
        "sight": 7,
        "radius": 0.35,
        "group": "cavalry",
        "cost": [70, 0, 75, 0],
        "seconds": 25,
        "age": 3,
        "producer": "stable",
        "attack": 20,
        "pierce": False,
        "armor": 2,
        "shield": 2,
        "reach": 0.6,
        "minimum": 0.0,
        "reload": 2.0,
        "windup": 0.0,
        "projectile": 0.0,
        "accuracy": 1.0,
        "shots": 1,
    }
    cfg["types"]["monk"] = {
        "hp": 30,
        "speed": 0.7,
        "sight": 10,
        "radius": 0.25,
        "group": "support",
        "cost": [0, 0, 100, 0],
        "seconds": 30,
        "age": 3,
        "attack": 0,
        "reach": 0.0,
        "reload": 2.0,
    }
    cfg["techs"]["siege_boost"] = {
        "producer": "workshop",
        "age": 3,
        "seconds": 0.5,
        "cost": [0, 0, 0, 0],
        "groups": ["siege"],
        "changes": {"attack": 20},
    }
    return Rules.from_dict(cfg)


def _elevated_grid(width=24, height=16, *, split_x=12, left=0, right=2):
    heights = [
        [left if x < split_x else right for x in range(width)]
        for _ in range(height)
    ]
    return Grid(["." * width] * height, heights=heights)


class FieldCombatIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = _rules_with_splash_and_healer()

    def test_unconfigured_empty_and_non_battlefield_match_baseline_checksum(self):
        class FakeBattlefield:
            def __init__(self):
                self.calls = 0

            def adjust(self, *args, **kwargs):
                self.calls += 1
                return 999

            def splash(self, *args, **kwargs):
                self.calls += 1
                return ()

        def run_case(bf_obj, attach=True):
            grid = _elevated_grid(left=3, right=0)
            w = World(grid, [Slot(1, age=3), Slot(2, age=3)], seed=7, rules=self.rules, hz=4)
            if attach:
                w.battlefield = bf_obj
            a = w.spawn(1, "archer", (8.5, 8.5))
            b = w.spawn(2, "archer", (12.5, 8.5))
            c = w.spawn(2, "spearman", (13.0, 8.5))
            w.advance({1: [Order(a, "attack", w.contact_id(1, b))]}, until=5)
            return w, (w.units[b].hp if b in w.units else 0.0), (w.units[c].hp if c in w.units else 0.0)

        base_w, base_b, base_c = run_case(None, attach=False)
        fake = FakeBattlefield()
        for label, obj in (
            ("none", None),
            ("dict", {}),
            ("fake", fake),
            ("empty_battlefield", Battlefield({})),
        ):
            with self.subTest(label=label):
                w, hb, hc = run_case(obj, attach=True)
                self.assertEqual((hb, hc), (base_b, base_c))
                self.assertEqual(w.checksum(), base_w.checksum())
                self.assertEqual(w.events, base_w.events)
                self.assertTrue(all(type(s) is Shot for s in w.shots))
        self.assertEqual(fake.calls, 0)

    def test_no_import_cycle_and_missing_battlefield_fallback(self):
        # Importing combat before battlefield and vice versa must never cycle.
        mod_c = importlib.import_module("sim.combat")
        mod_b = importlib.import_module("sim.battlefield")
        self.assertIs(mod_c, combat)
        self.assertIs(mod_b.Battlefield, Battlefield)

        # Simulate an old experiment where sim.battlefield is absent while w.battlefield is set.
        saved = sys.modules.get("sim.battlefield")
        try:
            sys.modules["sim.battlefield"] = None  # causes ModuleNotFoundError on import
            w = World(Grid.plain(20, 16), [Slot(1, age=3), Slot(2, age=3)], rules=self.rules, hz=4)
            w.battlefield = object()
            a = w.spawn(1, "archer", (6.5, 8.5))
            b = w.spawn(2, "spearman", (10.0, 8.5))
            w.advance({1: [Order(a, "attack", w.contact_id(1, b))]}, until=2)
            self.assertLess(w.units[b].hp, w.spec(w.units[b]).hp)
        finally:
            if saved is not None:
                sys.modules["sim.battlefield"] = saved
            else:
                sys.modules.pop("sim.battlefield", None)

    def test_elevation_frozen_at_launch_even_if_attacker_moves_or_dies(self):
        grid = _elevated_grid(24, 16, split_x=12, left=2, right=0)
        bf = Battlefield({"elevation": {"high_multiplier": 1.25, "low_multiplier": 0.75, "threshold": 0.0}})

        # High ground (left, h=2) shooting low ground (right, h=0): archer(4) vs spearman(shield=0) -> 4 * 1.25 = 5.0
        w = World(grid, [Slot(1, age=3), Slot(2, age=3)], seed=1, rules=self.rules, hz=4)
        w.battlefield = bf
        high_a = w.spawn(1, "archer", (10.5, 8.5))
        low_t = w.spawn(2, "spearman", (14.5, 8.5))
        # Ensure accuracy=100% by modifying archer spec via rules? Or use skirmisher (accuracy=1.0, attack=2, pierce=True).
        w2 = World(grid, [Slot(1, age=3), Slot(2, age=3)], seed=1, rules=self.rules, hz=4)
        w2.battlefield = bf
        attacker = w2.spawn(1, "skirmisher", (10.5, 8.5))
        victim = w2.spawn(2, "spearman", (14.5, 8.5))
        # Skirmisher base damage vs spearman: 2 - 0 = 2. High ground: 2 * 1.25 = 2.5.
        w2.issue({1: [Order(attacker, "attack", w2.contact_id(1, victim))]})
        # Step until shot is in flight (windup=0, launches on tick 1, flight_ticks > 1).
        while not w2.shots and w2.tick < 20:
            w2.step()
        self.assertEqual(len(w2.shots), 1)
        self.assertEqual(w2.shots[0].damage, 2.5)
        self.assertIs(type(w2.shots[0]), Shot)  # skirmisher is not a splash weapon -> plain Shot

        # Kill the attacker and move the victim onto high ground before impact?
        # Wait: moving victim out of shot.radius would cause a miss, so test moving attacker to low ground
        # and killing attacker in a forked world.
        fork_dead = w2.fork()
        self.assertEqual(fork_dead.checksum(), w2.checksum())
        # Move attacker onto low ground in w2; kill attacker in fork_dead.
        w2.units[attacker].x = 13.0
        fork_dead.kill(fork_dead.units[attacker], 0)
        due = w2.shots[0].due
        while w2.tick < due:
            w2.step()
            fork_dead.step()
        expected_hp = self.rules.types["spearman"].hp - 2.5
        self.assertAlmostEqual(w2.units[victim].hp, expected_hp)
        self.assertAlmostEqual(fork_dead.units[victim].hp, expected_hp)

        # Low ground (right, h=0) shooting high ground (left, h=2): 2 * 0.75 = 1.5.
        w3 = World(grid, [Slot(1, age=3), Slot(2, age=3)], seed=1, rules=self.rules, hz=4)
        w3.battlefield = bf
        low_s = w3.spawn(1, "skirmisher", (14.5, 8.5))
        high_v = w3.spawn(2, "spearman", (10.5, 8.5))
        w3.issue({1: [Order(low_s, "attack", w3.contact_id(1, high_v))]})
        w3.advance(until=2)
        self.assertAlmostEqual(w3.units[high_v].hp, self.rules.types["spearman"].hp - 1.5)

    def test_field_shot_freezes_splash_spec_across_research_checksum_and_fork(self):
        grid = Grid.plain(28, 16)
        bf = Battlefield({
            "weapons": {
                "mangonel": {
                    "radius": 2.0,
                    "inner_radius": 0.5,
                    "falloff": "flat",
                    "scale": 0.5,
                    "friendly_fire": "none",
                }
            }
        })
        w = World(grid, [Slot(1, age=3), Slot(2, age=3)], seed=3, rules=self.rules, hz=4)
        w.battlefield = bf
        ws = w.spawn(1, "workshop", (4.5, 4.5))
        cat = w.spawn(1, "mangonel", (8.5, 8.5))
        primary = w.spawn(2, "knight", (15.5, 8.5))   # armor=2, hp=100 -> direct 38
        bystander = w.spawn(2, "knight", (16.5, 8.5))  # dist=1.0-0.38=0.62 <= 2.0 -> splash 38*0.5 = 19

        # Launch mangonel shot and start siege_boost (+20 attack, 0.5s = 2 ticks) on the same tick.
        w.issue({
            1: [
                Order(cat, "attack", w.contact_id(1, primary)),
                Order(ws, "research", item="siege_boost"),
            ]
        })
        w.step()
        self.assertEqual(len(w.shots), 1)
        shot = w.shots[0]
        self.assertIsInstance(shot, FieldShot)
        self.assertIsInstance(shot, Shot)
        self.assertEqual(shot.attacker.attack, 40)

        # Ensure asdict + JSON serialization + World.checksum + World.fork all succeed mid-flight.
        raw = json.dumps(asdict(shot), sort_keys=True, allow_nan=False)
        self.assertIn('"attacker"', raw)
        chk = w.checksum()
        clone = w.fork()
        self.assertEqual(clone.checksum(), chk)

        # Complete siege_boost BEFORE impact (flight_ticks for d~6.17 at 3.5/s is ~8 ticks).
        due = shot.due
        self.assertGreater(due, w.tick + 2)
        while w.tick < due:
            w.step()
            clone.step()
            if w.tick == 3:
                self.assertIn("siege_boost", w.players[1].techs)
                self.assertEqual(w.spec(w.units[cat]).attack, 60)

        # Impact must have used the launch-time attack=40 (NOT 60!).
        self.assertAlmostEqual(w.units[primary].hp, 100.0 - 38.0)
        self.assertAlmostEqual(w.units[bystander].hp, 100.0 - 19.0)
        self.assertEqual(w.checksum(), clone.checksum())

        # Damage events for direct and splash happened on the exact same tick, and primary hit once.
        dmg_events = [e for e in w.events if e["event"] == "damage" and e["tick"] == due]
        self.assertEqual({e["target"] for e in dmg_events}, {primary, bystander})
        self.assertEqual(len(dmg_events), 2)

        # A second shot launched AFTER research completes uses attack=60 (direct=58, splash=29).
        w.advance(until=w.time + 7.0)
        self.assertAlmostEqual(w.units[primary].hp, 100.0 - 38.0 - 58.0)
        self.assertAlmostEqual(w.units[bystander].hp, 100.0 - 19.0 - 29.0)

    def test_simultaneous_mutual_splash_kills_and_no_recursion(self):
        grid = Grid.plain(24, 16)
        bf = Battlefield({
            "weapons": {
                "mangonel": {
                    "radius": 2.5,
                    "falloff": "flat",
                    "scale": 1.0,
                    "friendly_fire": "none",
                }
            }
        })
        w = World(grid, [Slot(1, age=3), Slot(2, age=3)], seed=5, rules=self.rules, hz=4)
        w.battlefield = bf
        # Two mangonels with 35 HP each firing at each other's nearby partner (same flight distance).
        m1 = w.spawn(1, "mangonel", (6.5, 8.5), hp=35)
        b1 = w.spawn(1, "spearman", (7.5, 8.5), hp=30)
        m2 = w.spawn(2, "mangonel", (13.5, 8.5), hp=35)
        b2 = w.spawn(2, "spearman", (12.5, 8.5), hp=30)

        w.issue({
            1: [Order(m1, "attack", w.contact_id(1, b2))],
            2: [Order(m2, "attack", w.contact_id(2, b1))],
        })
        w.step()
        self.assertEqual(len(w.shots), 2)
        self.assertEqual(w.shots[0].due, w.shots[1].due)
        due = w.shots[0].due
        while w.tick < due:
            w.step()

        # Both direct targets AND both mangonels (via splash) must die on the exact same tick!
        self.assertEqual(w.units, {})
        deaths = [e for e in w.events if e["event"] == "death"]
        self.assertEqual(len(deaths), 4)
        self.assertTrue(all(e["tick"] == due for e in deaths))
        # Exactly 4 damage events (2 direct + 2 splash), proving no recursive splash!
        damages = [e for e in w.events if e["event"] == "damage"]
        self.assertEqual(len(damages), 4)
        self.assertTrue(all(e["tick"] == due for e in damages))

    def test_friendly_fire_modes_and_melee_splash(self):
        grid = Grid.plain(24, 16)
        for mode, self_dmg, expect_ally, expect_own, expect_self in (
            ("none", False, False, False, False),
            ("own", False, False, True, False),
            ("own", True, False, True, True),
            ("all", False, True, True, False),
        ):
            with self.subTest(mode=mode, self_dmg=self_dmg):
                bf = Battlefield({
                    "weapons": {
                        "cleaver": {
                            "radius": 2.0,
                            "falloff": "flat",
                            "scale": 0.5,
                            "friendly_fire": mode,
                            "friendly_scale": 0.0 if mode == "none" else 0.5,
                            "self_damage": self_dmg,
                        }
                    }
                })
                slots = [Slot(1, team=1, age=3), Slot(2, team=1, age=3), Slot(3, team=2, age=3)]
                w = World(grid, slots, seed=9, rules=self.rules, hz=4)
                w.battlefield = bf
                atk = w.spawn(1, "cleaver", (10.0, 8.5))
                own_b = w.spawn(1, "spearman", (11.0, 9.5))
                ally_b = w.spawn(2, "spearman", (11.0, 7.5))
                foe_p = w.spawn(3, "spearman", (10.9, 8.5))
                foe_b = w.spawn(3, "spearman", (11.5, 8.5))
                w.issue({1: [Order(atk, "attack", w.contact_id(1, foe_p))]})
                w.step()
                # Primary enemy took full 20 direct damage once; enemy bystander took 10 splash.
                self.assertAlmostEqual(w.units[foe_p].hp, self.rules.types["spearman"].hp - 20.0)
                self.assertAlmostEqual(w.units[foe_b].hp, self.rules.types["spearman"].hp - 10.0)
                self.assertEqual(w.units[own_b].hp < self.rules.types["spearman"].hp, expect_own)
                self.assertEqual(w.units[ally_b].hp < self.rules.types["spearman"].hp, expect_ally)
                self.assertEqual(w.units[atk].hp < self.rules.types["cleaver"].hp, expect_self)

    def test_dodge_on_miss_and_attacker_death_before_impact(self):
        grid = Grid.plain(28, 16)
        bf = Battlefield({
            "weapons": {
                "mangonel": {
                    "radius": 2.5,
                    "inner_radius": 0.5,
                    "falloff": "flat",
                    "scale": 0.5,
                    "friendly_fire": "none",
                },
                "inaccurate_mortar": {
                    "radius": 2.0,
                    "falloff": "flat",
                    "scale": 0.5,
                    "on_miss": "splash",
                    "miss_scale": 0.5,
                },
            }
        })

        # 1. Target dodges out of shot.radius (0.58) but stays inside splash radius (2.5),
        #    while attacker dies mid-flight -> miss event + splash damage once (no direct hit).
        w = World(grid, [Slot(1, age=3), Slot(2, age=3)], seed=11, rules=self.rules, hz=4)
        w.battlefield = bf
        cat = w.spawn(1, "mangonel", (6.5, 8.5))
        runner = w.spawn(2, "knight", (13.5, 8.5))
        w.issue({1: [Order(cat, "attack", w.contact_id(1, runner))]})
        w.step()
        due = w.shots[0].due
        # Move runner ~1.2 tiles away (outside shot.radius=0.58, inside weapon.radius=2.5) and kill attacker.
        w.issue({2: [Order(runner, "move", point=(14.7, 8.5))]})
        w.kill(w.units[cat], 0)
        while w.tick < due:
            w.step()
        self.assertEqual(w.counts["miss"], 1)
        # Knight armor=2 -> base=38, splash scale=0.5 -> 19 damage (NOT direct 38, NOT 38+19).
        self.assertAlmostEqual(w.units[runner].hp, 100.0 - 19.0)

        # 2. Accuracy miss with on_miss="splash" still freezes attacker Spec in FieldShot.
        w2 = World(grid, [Slot(1, age=3), Slot(2, age=3)], seed=11, rules=self.rules, hz=4)
        w2.battlefield = bf
        ws = w2.spawn(1, "workshop", (3.5, 3.5))
        mortar = w2.spawn(1, "inaccurate_mortar", (6.5, 8.5))
        target = w2.spawn(2, "knight", (13.5, 8.5))
        w2.issue({
            1: [
                Order(mortar, "attack", w2.contact_id(1, target)),
                Order(ws, "research", item="siege_boost"),
            ]
        })
        w2.step()
        self.assertIsInstance(w2.shots[0], FieldShot)
        self.assertEqual(w2.shots[0].damage, 0)
        due2 = w2.shots[0].due
        while w2.tick < due2:
            w2.step()
        self.assertIn("siege_boost", w2.players[1].techs)
        self.assertEqual(w2.counts["miss"], 1)
        # Frozen attack=40 vs armor=2 -> 38 * 0.5 (scale) * 0.5 (miss_scale) = 9.5
        self.assertAlmostEqual(w2.units[target].hp, 100.0 - 9.5)

    def test_heal_state_consistency_with_splash_damage_and_fork(self):
        grid = Grid.plain(28, 16)
        bf = Battlefield({
            "weapons": {
                "mangonel": {
                    "radius": 2.5,
                    "falloff": "flat",
                    "scale": 0.5,
                    "friendly_fire": "none",
                }
            },
            "healers": {
                "monk": {"range": 4.0, "rate": 8.0},
            },
        })
        w = World(grid, [Slot(1, age=3), Slot(2, age=3)], seed=13, rules=self.rules, hz=4)
        w.battlefield = bf
        cat = w.spawn(1, "mangonel", (6.5, 8.5))
        primary = w.spawn(2, "knight", (13.5, 8.5))
        patient = w.spawn(2, "knight", (14.5, 8.5), hp=18.0)  # would die to 19 splash unless healed first!
        monk = w.spawn(2, "monk", (16.5, 8.5))

        w._refresh()
        self.assertEqual(bf.command(w, w.units[monk], Order(monk, "heal", patient)), "")
        w.issue({1: [Order(cat, "attack", w.contact_id(1, primary))]})

        # Step manually running bf.plan on the frozen tick view before step's combat resolves.
        w.step()
        due = w.shots[0].due
        fork = w.fork()
        self.assertEqual(fork.checksum(), w.checksum())

        def step_with_heal(world):
            world._refresh()
            moves = {}
            bf_inst = world.battlefield
            if monk in world.units and world.units[monk].order.verb == "heal":
                bf_inst.plan(world, world.units[monk], moves)
            world.step()

        while w.tick < due:
            step_with_heal(w)
            step_with_heal(fork)

        self.assertEqual(w.checksum(), fork.checksum())
        # Patient was healed (+2 HP/tick) before impact so survived the 19 splash damage!
        self.assertIn(patient, w.units)
        self.assertGreater(w.units[patient].hp, 0.0)
        self.assertEqual(w.units[monk].order.verb, "heal")

        # Now drop patient to 5 HP and kill it with another splash -> monk cleanly switches to idle.
        w.units[patient].hp = 5.0
        w.shots.append(
            FieldShot(w.tick + 1, cat, 1, "mangonel", primary, 38.0, w.units[primary].pos, 1.0, w.spec(w.units[cat]))
        )
        w.step()
        self.assertNotIn(patient, w.units)
        w._refresh()
        bf.plan(w, w.units[monk], {})
        self.assertEqual(w.units[monk].order, Order(monk, "idle"))


if __name__ == "__main__":
    unittest.main()
