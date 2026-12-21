"""Range auras in isolation: the host's tick hook is driven explicitly by each test."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from random import Random
import unittest
from unittest.mock import patch

from sim import Grid, Rules, Slot, World
from sim.auras import Auras

RULES = Rules.load(Path(__file__).resolve().parents[1] / "standard.json")


def world(slots=None, size=(40, 40)):
    slots = slots or [Slot(1, 0), Slot(2, 0), Slot(3, 1)]
    return World(Grid.plain(*size), slots, rules=RULES, hz=4, trace=False)


def aura(**row):
    base = {"name": "drums", "source": "knight", "targets": ["archer"], "radius": 3, "speed": 1.5}
    base.update(row)
    return Auras({"effects": [base]})


class Settings(unittest.TestCase):
    def test_defaults_and_normalised_settings(self):
        a = aura()
        e = a.effects[0]
        self.assertEqual((e.relation, e.include_self, e.stack, e.max_sources), ("own", False, "once", 1))
        self.assertEqual((e.reload, e.attack, e.regen, e.tech), (1.0, 0.0, 0.0, ""))
        self.assertEqual(a.settings()["effects"][0]["targets"], ["archer"])
        self.assertNotIn("tech", a.settings()["effects"][0])
        self.assertEqual(Auras().effects, ())
        self.assertEqual(Auras({}).effects, ())
        self.assertEqual(Auras({"effects": []}).state(), {"healed": -1})

    def test_rejects_malformed_settings(self):
        bad = [
            {"name": ""}, {"source": 3}, {"targets": []}, {"targets": "archer"},
            {"targets": ["archer", "archer"]}, {"radius": -1}, {"radius": True},
            {"radius": float("inf")}, {"relation": "neutral"}, {"include_self": 1},
            {"stack": "max"}, {"stack": "add"}, {"stack": "add", "max_sources": 0},
            {"max_sources": 2}, {"speed": 0}, {"reload": -0.5}, {"speed": float("nan")},
            {"attack": "2"}, {"regen": -1}, {"tech": ""}, {"tech": 5}, {"colour": "red"},
            {"relation": "enemy", "regen": 2},
            {"speed": 1, "reload": 1, "attack": 0, "regen": 0},
            # 1 + 3*(0.6 - 1) = -0.2 for the third source.
            {"stack": "add", "max_sources": 3, "speed": 0.6},
        ]
        for row in bad:
            with self.subTest(row=row), self.assertRaises(ValueError):
                aura(**row)
        for missing in ("name", "source", "targets", "radius"):
            row = {"name": "x", "source": "knight", "targets": ["archer"], "radius": 1, "speed": 2}
            del row[missing]
            with self.subTest(missing=missing), self.assertRaises(ValueError):
                Auras({"effects": [row]})
        with self.assertRaises(ValueError):
            Auras({"effects": [], "extra": 1})
        with self.assertRaises(ValueError):
            Auras({"effects": {"name": "x"}})
        with self.assertRaises(ValueError):
            Auras([])
        twin = {"name": "x", "source": "knight", "targets": ["archer"], "radius": 1, "speed": 2}
        with self.assertRaises(ValueError):
            Auras({"effects": [twin, dict(twin)]})

    def test_additive_bound_accepts_positive_limit(self):
        # 1 + 2*(0.6 - 1) = 0.2 stays positive.
        self.assertEqual(aura(stack="add", max_sources=2, speed=0.6).effects[0].max_sources, 2)

    def test_bind_checks_kinds_and_tech(self):
        w = world()
        self.assertIsInstance(aura(tech="bloodlines").bind(w), Auras)
        for row in ({"source": "dragon"}, {"targets": ["archer", "phantom"]}, {"tech": "alchemy"}):
            with self.subTest(row=row), self.assertRaises(ValueError):
                aura(**row).bind(w)

    def test_state_restore(self):
        a = aura()
        self.assertEqual(a.restore({"healed": 7}).state(), {"healed": 7})
        for bad in ({}, {"healed": -2}, {"healed": 1.0}, {"healed": 1, "x": 0}, None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                a.restore(bad)


class Range(unittest.TestCase):
    def setUp(self):
        self.w = world()
        self.src = self.w.units[self.w.spawn(1, "knight", (10, 10))]
        self.archer = RULES.types["archer"]

    def put(self, owner, kind, pos):
        return self.w.units[self.w.spawn(owner, kind, pos)]

    def test_boundary_inclusive_and_outside(self):
        a = aura().bind(self.w)
        edge = self.put(1, "archer", (13, 10))
        diag = self.put(1, "archer", (12.4, 11.8))  # distance exactly 3
        out = self.put(1, "archer", (13.01, 10))
        snap = a.snapshot(self.w)
        self.assertEqual(set(snap), {edge.id, diag.id})
        self.assertAlmostEqual(snap[edge.id].speed, self.archer.speed * 1.5)
        self.assertNotIn(out.id, snap)

    def test_zero_radius_reaches_only_same_centre(self):
        a = aura(radius=0).bind(self.w)
        same = self.put(1, "archer", (10, 10))
        near = self.put(1, "archer", (10.001, 10))
        self.assertEqual(set(a.snapshot(self.w)), {same.id})
        self.assertNotIn(near.id, a.snapshot(self.w))

    def test_include_self(self):
        self.assertEqual(aura(targets=["knight"]).snapshot(self.w), {})
        self.assertEqual(set(aura(targets=["knight"], include_self=True).snapshot(self.w)), {self.src.id})
        # A second source covers the first one, so both are affected but each counts only the other.
        mate = self.put(1, "knight", (11, 10))
        self.assertEqual(aura(targets=["knight"]).counts(self.w), {self.src.id: (1,), mate.id: (1,)})
        added = aura(targets=["knight"], include_self=True, stack="add", max_sources=5)
        self.assertEqual(added.counts(self.w), {self.src.id: (2,), mate.id: (2,)})

    def test_movement_in_and_out(self):
        a = aura()
        t = self.put(1, "archer", (20, 10))
        self.assertEqual(a.snapshot(self.w), {})
        t.x = 12
        self.assertIn(t.id, a.snapshot(self.w))
        self.src.x, self.src.y = 30, 30
        self.assertEqual(a.snapshot(self.w), {})

    def test_source_must_be_alive_finished_open_and_researched(self):
        t = self.put(1, "archer", (11, 10))
        a = aura()
        self.src.hp = 0
        self.assertEqual(a.snapshot(self.w), {})
        self.src.hp = 1
        self.src.inside = 999
        self.assertEqual(a.snapshot(self.w), {})
        self.src.inside = 0
        self.w.players[1].defeated = True
        self.assertEqual(a.snapshot(self.w), {})
        self.w.players[1].defeated = False
        del self.w.units[self.src.id]
        self.assertEqual(a.snapshot(self.w), {})
        self.w.units[self.src.id] = self.src
        gated = aura(tech="bloodlines")
        self.assertEqual(gated.snapshot(self.w), {})
        self.w.players[1].techs.append("bloodlines")
        self.assertIn(t.id, gated.snapshot(self.w))

    def test_foundation_source_and_target(self):
        a = aura(source="castle", targets=["archer", "tower"], radius=6, attack=1, speed=1)
        castle = self.w.units[self.w.spawn(1, "castle", (25, 25), foundation=True)]
        t = self.put(1, "archer", (25, 30))
        self.assertEqual(a.snapshot(self.w), {})
        castle.builders_needed = 0
        tower = self.w.units[self.w.spawn(1, "tower", (20, 25), foundation=True)]
        self.assertEqual(set(a.snapshot(self.w)), {t.id})
        tower.builders_needed = 0
        self.assertEqual(set(a.snapshot(self.w)), {t.id, tower.id})

    def test_garrisoned_and_dead_targets_ignored(self):
        t = self.put(1, "archer", (11, 10))
        a = aura()
        t.inside = 12345
        self.assertEqual(a.snapshot(self.w), {})
        t.inside = 0
        t.hp = 0
        self.assertEqual(a.snapshot(self.w), {})

    def test_regen_only_and_immobile_targets_produce_no_spec(self):
        self.put(1, "archer", (11, 10))
        self.assertEqual(aura(speed=1, regen=2).snapshot(self.w), {})
        castle = self.w.units[self.w.spawn(1, "castle", (14, 14))]
        self.assertEqual(aura(targets=["castle"], radius=8).snapshot(self.w), {})
        self.assertIn(castle.id, aura(targets=["castle"], radius=8, reload=0.5).snapshot(self.w))


class Relations(unittest.TestCase):
    def setUp(self):
        # Seats 1 and 2 share team 0; 3 is another team; 4 is solo.
        self.w = world([Slot(1, 0), Slot(2, 0), Slot(3, 1), Slot(4)])
        self.src = self.w.units[self.w.spawn(1, "knight", (10, 10))]
        self.t = {k: self.w.units[self.w.spawn(k, "archer", (11, 10))] for k in (1, 2, 3, 4)}

    def ids(self, *owners):
        return {self.t[k].id for k in owners}

    def test_own_allies_enemy(self):
        self.assertEqual(set(aura().snapshot(self.w)), self.ids(1))
        self.assertEqual(set(aura(relation="allies").snapshot(self.w)), self.ids(1, 2))
        self.assertEqual(set(aura(relation="enemy").snapshot(self.w)), self.ids(3, 4))

    def test_truce_is_neither_ally_nor_enemy(self):
        allied, partner = self.w.allied, self.w.partner

        def truce_allied(a, b):
            return {a, b} == {1, 3} or allied(a, b)

        def truce_partner(a, b):
            return False if {a, b} == {1, 3} else partner(a, b)

        with patch.object(self.w, "allied", truce_allied), patch.object(self.w, "partner", truce_partner):
            self.assertEqual(set(aura(relation="allies").snapshot(self.w)), self.ids(1, 2))
            self.assertEqual(set(aura(relation="enemy").snapshot(self.w)), self.ids(4))

    def test_alliance_change_takes_effect_immediately(self):
        a = aura(relation="allies")
        partner = self.w.partner
        with patch.object(self.w, "partner", lambda x, y: {x, y} == {1, 4} or partner(x, y)):
            self.assertEqual(set(a.snapshot(self.w)), self.ids(1, 2, 4))
        self.assertEqual(set(a.snapshot(self.w)), self.ids(1, 2))

    def test_many_seats_without_teams(self):
        slots = [Slot(k) for k in (3, 9, 14, 21, 40, 77)]
        w = world(slots)
        w.spawn(14, "knight", (10, 10))
        targets = {k: w.spawn(k, "archer", (10.5, 10)) for k in (3, 9, 14, 21, 40, 77)}
        self.assertEqual(set(aura(relation="enemy").snapshot(w)),
                         {v for k, v in targets.items() if k != 14})
        self.assertEqual(set(aura(relation="allies").snapshot(w)), {targets[14]})


class Stacking(unittest.TestCase):
    def setUp(self):
        self.w = world()
        self.t = self.w.units[self.w.spawn(1, "archer", (10, 10))]
        for x in (9, 11, 12):
            self.w.spawn(1, "knight", (x, 10))
        self.base = self.w.players[1].types["archer"]

    def test_once_counts_one_source(self):
        spec = aura(speed=1.2, attack=2).snapshot(self.w)[self.t.id]
        self.assertAlmostEqual(spec.speed, self.base.speed * 1.2)
        self.assertEqual(spec.attack, self.base.attack + 2)

    def test_add_is_linear_and_capped(self):
        spec = aura(stack="add", max_sources=2, speed=1.2, reload=0.8, attack=2).snapshot(self.w)[self.t.id]
        self.assertAlmostEqual(spec.speed, self.base.speed * 1.4)
        self.assertAlmostEqual(spec.reload, self.base.reload * 0.6)
        self.assertEqual(spec.attack, self.base.attack + 4)
        spec = aura(stack="add", max_sources=10, attack=1, speed=1).snapshot(self.w)[self.t.id]
        self.assertEqual(spec.attack, self.base.attack + 3)
        self.assertEqual(aura().counts(self.w)[self.t.id], (1,))

    def test_distinct_effects_combine_in_order(self):
        rows = [
            {"name": "a", "source": "knight", "targets": ["archer"], "radius": 5, "speed": 1.5, "attack": 1},
            {"name": "b", "source": "knight", "targets": ["archer"], "radius": 5, "speed": 0.75,
             "reload": 0.9, "attack": -0.5, "stack": "add", "max_sources": 2},
        ]
        a = Auras({"effects": rows})
        self.assertEqual(a.counts(self.w)[self.t.id], (1, 2))
        spec = a.snapshot(self.w)[self.t.id]
        self.assertAlmostEqual(spec.speed, self.base.speed * 1.5 * 0.5)
        self.assertAlmostEqual(spec.reload, self.base.reload * 0.8)
        self.assertEqual(spec.attack, self.base.attack + 1 - 1)

    def test_negative_attack_clamps_at_zero(self):
        spec = aura(attack=-100, speed=1, relation="own").snapshot(self.w)[self.t.id]
        self.assertEqual(spec.attack, 0)
        self.assertEqual(aura(attack=-1, speed=1, targets=["monk"]).snapshot(self.w), {})


class Specs(unittest.TestCase):
    def setUp(self):
        self.w = world()
        self.w.spawn(1, "knight", (10, 10))

    def test_paired_attack_class_follows_attack(self):
        p = self.w.players[1]
        p.types["archer"] = replace(p.types["archer"], attacks=((3, 4.0), (21, 1.0)))
        p.types["militia"] = replace(p.types["militia"], attacks=((4, 4.0), (3, 0.0)))
        archer = self.w.spawn(1, "archer", (11, 10))
        militia = self.w.spawn(1, "militia", (9, 10))
        snap = aura(targets=["archer", "militia"], speed=1, attack=2).snapshot(self.w)
        self.assertEqual(snap[archer].attacks, ((3, 6.0), (21, 1.0)))
        self.assertEqual(snap[militia].attacks, ((4, 6.0), (3, 0.0)))
        self.assertEqual(snap[archer].attack, p.types["archer"].attack + 2)

    def test_reads_raw_types_without_world_spec_or_writes(self):
        p = self.w.players[1]
        t = self.w.spawn(1, "archer", (11, 10))
        before = (dict(p.types), dict(RULES.types), self.w.checksum())
        a = aura(attack=1, regen=0)
        with patch.object(self.w, "spec", side_effect=AssertionError("recursive World.spec")):
            snap = a.snapshot(self.w)
        self.assertIn(t, snap)
        self.assertEqual((dict(p.types), dict(RULES.types), self.w.checksum()), before)
        self.assertIsNot(snap[t], p.types["archer"])

    def test_researched_base_is_used(self):
        p = self.w.players[1]
        t = self.w.spawn(1, "archer", (11, 10))
        p.types["archer"] = replace(p.types["archer"], speed=2.0)
        self.assertAlmostEqual(aura().snapshot(self.w)[t].speed, 3.0)

    def test_same_definition_is_shared_within_a_tick(self):
        a, b = self.w.spawn(1, "archer", (11, 10)), self.w.spawn(1, "archer", (9, 10))
        snap = aura().snapshot(self.w)
        self.assertIs(snap[a], snap[b])


class Healing(unittest.TestCase):
    def setUp(self):
        self.w = world()
        self.w.spawn(1, "monk", (10, 10))
        self.a = aura(source="monk", targets=["archer", "monk"], speed=1, regen=2, relation="allies")
        self.max = RULES.types["archer"].hp

    def test_heals_per_tick_once_and_caps(self):
        t = self.w.units[self.w.spawn(2, "archer", (11, 10), hp=10)]
        self.assertEqual(self.a.heal(self.w), {t.id: 0.5})
        self.assertEqual(t.hp, 10.5)
        self.assertEqual(self.a.heal(self.w), {})
        self.assertEqual(t.hp, 10.5)
        self.assertEqual(self.a.state(), {"healed": 0})
        self.w.tick += 1
        t.hp = self.max - 0.1
        healed = self.a.heal(self.w)
        self.assertAlmostEqual(healed[t.id], 0.1)
        self.assertEqual(t.hp, self.max)
        self.w.tick += 1
        self.assertEqual(self.a.heal(self.w), {})

    def test_no_revival_no_enemy_no_garrison_no_foundation(self):
        dead = self.w.units[self.w.spawn(1, "archer", (11, 10), hp=5)]
        dead.hp = 0
        foe = self.w.units[self.w.spawn(3, "archer", (11, 10), hp=5)]
        inside = self.w.units[self.w.spawn(1, "archer", (11, 10), hp=5)]
        inside.inside = 777
        self.assertEqual(self.a.heal(self.w), {})
        self.assertEqual((dead.hp, foe.hp, inside.hp), (0, 5, 5))

    def test_additive_regen_and_self(self):
        self.w.spawn(1, "monk", (10, 11))
        t = self.w.units[self.w.spawn(1, "archer", (11, 10), hp=10)]
        a = aura(source="monk", targets=["archer", "monk"], speed=1, regen=2, stack="add", max_sources=4)
        self.assertEqual(a.heal(self.w), {t.id: 1.0})

    def test_without_regen_marks_tick_only(self):
        t = self.w.units[self.w.spawn(1, "archer", (11, 10), hp=10)]
        a = aura(source="monk", targets=["archer"])
        self.assertEqual(a.heal(self.w), {})
        self.assertEqual((t.hp, a.state()), (10, {"healed": 0}))

    def test_restored_state_prevents_double_heal(self):
        t = self.w.units[self.w.spawn(1, "archer", (11, 10), hp=10)]
        fresh = aura(source="monk", targets=["archer"], speed=1, regen=2).restore({"healed": 0})
        self.assertEqual(fresh.heal(self.w), {})
        self.assertEqual(t.hp, 10)


class Determinism(unittest.TestCase):
    def build(self, order):
        w = world([Slot(k, k % 3) for k in range(1, 7)], size=(64, 64))
        rng = Random(1234)
        rows = [(rng.randrange(1, 7), rng.choice(("knight", "archer", "monk")),
                 (rng.uniform(0, 63), rng.uniform(0, 63))) for _ in range(360)]
        for owner, kind, pos in (rows if order else reversed(rows)):
            w.spawn(owner, kind, pos)
        return w

    def effects(self):
        return Auras({"effects": [
            {"name": "march", "source": "knight", "targets": ["archer", "knight"], "radius": 4.5,
             "relation": "allies", "stack": "add", "max_sources": 3, "speed": 1.1},
            {"name": "fear", "source": "monk", "targets": ["knight"], "radius": 0.75,
             "relation": "enemy", "reload": 1.25, "attack": -1},
        ]})

    def test_grid_matches_brute_force(self):
        w = self.build(True)
        a = self.effects()
        expected = {}
        units = [u for u in w.units.values()]
        for index, e in enumerate(a.effects):
            for t in units:
                if t.kind not in e.targets:
                    continue
                n = 0
                for s in units:
                    if s.kind != e.source or (s.id == t.id and not e.include_self):
                        continue
                    if (t.x - s.x) ** 2 + (t.y - s.y) ** 2 > e.radius ** 2 + 1e-9:
                        continue
                    if e.relation == "allies" and not w.partner(s.owner, t.owner):
                        continue
                    if e.relation == "enemy" and w.allied(s.owner, t.owner):
                        continue
                    n += 1
                if n:
                    expected.setdefault(t.id, [0, 0])[index] = min(n, e.max_sources)
        got = a.counts(w)
        self.assertEqual(got, {k: tuple(v) for k, v in expected.items()})
        self.assertTrue(any(row[0] > 1 for row in got.values()))
        self.assertTrue(any(row[1] for row in got.values()))

    def test_replay_independent_of_insertion_order(self):
        # Reversed spawning changes the IDs, so compare per position instead of per ID.
        def keyed(w):
            return sorted(((round(w.units[k].x, 9), round(w.units[k].y, 9)), spec.speed, spec.reload, spec.attack)
                          for k, spec in self.effects().snapshot(w).items())
        first, second, mirror = self.build(True), self.build(True), self.build(False)
        self.assertEqual(self.effects().snapshot(first), self.effects().snapshot(second))
        self.assertEqual(keyed(first), keyed(mirror))


if __name__ == "__main__":
    unittest.main()
