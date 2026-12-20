"""One simulation kernel, multiple independent rule profiles."""
from __future__ import annotations

import json
from pathlib import Path
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim import arena, match
from sim.economy import audit, unlocked
from sim.run import run
from sim.rules import prerequisites

STANDARD = Path(__file__).resolve().parents[1] / "standard.json"
BUDGET = (2000, 2000, 2000, 2000)


class CivilizationTest(unittest.TestCase):
    def setUp(self):
        self.rules = Rules.load(STANDARD)

    def world(self, **kwargs):
        options = dict(rules=self.rules, hz=1, limit_s=700)
        options.update(kwargs)
        return World(
            Grid.plain(48, 28, water_y=18),
            [
                Slot(3, stock=BUDGET, civ="agrarian", age=3, cap=22),
                Slot(7, stock=BUDGET, civ="maritime", age=3, cap=21),
                Slot(9, stock=BUDGET, civ="cavalry", age=3, cap=19),
            ],
            **options,
        )

    def test_round_trip_and_stable_reference(self):
        self.assertEqual(
            Rules.load().fingerprint, "f78108ffa1e8861df764187050b287775558f6647a0fa1d6cd5e5069215e2fd4"
        )
        expanded = self.rules.export()
        self.assertNotIn("extends", expanded)
        other = Rules.from_dict(json.loads(json.dumps(expanded)))
        self.assertEqual(self.rules.fingerprint, other.fingerprint)
        self.assertEqual(
            self.rules.profile("cavalry", ["bloodlines"]), other.profile("cavalry", ["bloodlines"])
        )
        with self.assertRaises(ValueError):
            Rules.from_dict(dict(expanded, extends="local.json"))

    def test_independent_seats_and_public_parameters(self):
        w = self.world()
        p, q, r = w.players.values()
        self.assertEqual(w.observe(3).active_players, (3, 7, 9))
        self.assertEqual(w.observe(7).civ, "maritime")
        self.assertIn("bloodlines", w.observe(7).disabled)
        self.assertEqual(w.observe(9).pop_cap, 19)
        self.assertEqual((p.limit, q.limit, r.limit), (5, 0, 0))
        self.assertEqual(p.types["farm"].cost[1], 48)
        self.assertEqual(p.definitions["wheelbarrow"].seconds, 60)
        self.assertAlmostEqual(p.rates["food"], 0.352)
        self.assertEqual(q.types["farm"].cost[1], 60)
        self.assertEqual(r.types["knight"].cost[2], 68)
        self.assertEqual(q.types["knight"].cost[2], 75)
        self.assertAlmostEqual(q.types["galley"].speed, 1.43 * 1.08)
        stable = w.spawn(7, "stable", (6.5, 6.5))
        result = w.issue({7: [Order(stable, "research", item="bloodlines")]})
        self.assertEqual(result[0][2], "locked")
        self.assertEqual(q.stock, list(BUDGET))
        audit(w)

    def test_threshold_counts_distinct_completed_buildings_and_override(self):
        w = self.world()
        tc = w.spawn(3, "town_center", (6, 6))
        research = Order(tc, "research", item="imperial")
        w.spawn(3, "workshop", (12.5, 7.5))
        w.spawn(3, "workshop", (17.5, 7.5))
        w.spawn(3, "monastery", (22.5, 7.5), foundation=True)
        w.spawn(7, "university", (28, 7))
        self.assertEqual(w.issue({3: [research]})[0][2], "locked")
        w.spawn(3, "castle", (14, 14))
        self.assertEqual(w.issue({3: [research]})[0][2], "")
        self.assertEqual(w.issue({3: [research]})[0][2], "duplicate_tech")
        w.advance(until=190)
        self.assertEqual(w.observe(3).age, 4)
        self.assertEqual(w.observe(7).age, 3)
        self.assertTrue(prerequisites(self.rules.techs["imperial"], {"monastery", "workshop"}))
        self.assertFalse(
            prerequisites(self.rules.techs["imperial"], {"university"}, {"monastery": "university"})
        )
        audit(w)

    def test_research_changes_existing_units_and_future_costs_without_fork_leak(self):
        w = self.world()
        tc = w.spawn(3, "town_center", (8, 8))
        u = w.spawn(3, "villager", (4.5, 5.5), hp=10)
        w.advance({3: [Order(tc, "research", item="loom")]}, until=24)
        before = w.fork()
        w.step()
        self.assertEqual(w.units[u].hp, 16)
        self.assertEqual(before.units[u].hp, 10)
        self.assertEqual(w.players[7].types["villager"].hp, 25)
        self.assertEqual(w.rules.types["villager"].hp, 25)
        self.assertNotEqual(w.checksum(), before.checksum())
        before.step()
        self.assertEqual(w.checksum(), before.checksum())
        audit(w)

    def test_new_farm_supply_and_rate_upgrade_are_local(self):
        w = self.world()
        old = w.spawn(3, "farm", (6, 6))
        mill = w.spawn(3, "mill", (8, 8))
        camp = w.spawn(3, "lumber_camp", (11, 8))
        w.advance(
            {
                3: [
                    Order(mill, "research", item="horse_collar"),
                    Order(camp, "research", item="double_bit_axe"),
                ]
            },
            until=25,
        )
        new = w.spawn(3, "farm", (14, 8))
        other = w.spawn(7, "farm", (20, 8))
        self.assertEqual(
            [w.nodes[w.units[k].resource_id].amount for k in (old, new, other)], [175, 250, 175]
        )
        self.assertAlmostEqual(w.players[3].rates["wood"], 1.2 * w.players[7].rates["wood"])
        self.assertTrue(unlocked(w, w.players[3], self.rules.techs["bow_saw"]))
        audit(w)

    def test_queued_conversions_preserve_payment_and_reservations(self):
        raw = self.rules.export()
        raw["types"]["war_galley"]["pop"] = 2
        raw["types"]["war_galley"]["cost"] = [0, 666, 0, 0]
        raw["techs"]["naval_drill"]["seconds"] = 2
        w = self.world(rules=Rules.from_dict(raw))
        w.spawn(3, "house", (6, 6))
        a = w.spawn(3, "dock", (6.5, 20.5))
        b = w.spawn(3, "dock", (12.5, 20.5))
        c = w.spawn(3, "fire_ship", (3.5, 23.5))
        w.advance(
            {3: [Order(a, "research", item="naval_drill"), Order(b, "train", item="galley")]}, until=2
        )
        self.assertEqual(w.units[c].kind, "heavy_fire_ship")
        self.assertEqual(w.units[b].queue[0].item, "war_galley")
        self.assertEqual(w.units[b].queue[0].ticks, 43)
        self.assertEqual(w.players[3].reserved, 2)
        self.assertEqual(
            w.issue({3: [Order(b, "train", item="galley")]})[0][2], "unknown_or_outdated_unit"
        )
        self.assertEqual(w.issue({3: [Order(b, "cancel")]})[0][2], "")
        self.assertEqual(w.players[3].stock, [2000, 1800, 1900, 2000])
        audit(w)

    def test_alternate_producers_and_population(self):
        raw = self.rules.export()
        raw["civilizations"]["mobile"] = {"free_housing": True, "replacements": {"stable": "range"}}
        raw["types"]["knight"]["producers"] = ["barracks"]
        raw["techs"]["loom"]["producers"] = ["mill"]
        r = Rules.from_dict(raw)
        w = World(
            Grid.plain(26, 18), [Slot(5, civ="mobile", age=3, stock=BUDGET, cap=13)], rules=r, hz=1
        )
        a = w.spawn(5, "barracks", (5.5, 5.5))
        b = w.spawn(5, "range", (11.5, 5.5))
        c = w.spawn(5, "mill", (19, 6))
        self.assertEqual(w.players[5].limit, 13)
        self.assertEqual(
            w.issue(
                {
                    5: [
                        Order(a, "train", item="knight"),
                        Order(b, "train", item="knight"),
                        Order(c, "research", item="loom"),
                    ]
                }
            ),
            ((5, a, ""), (5, b, ""), (5, c, "")),
        )
        w.advance(until=30)
        self.assertEqual(w.players[5].pop, 2)
        self.assertIn("loom", w.players[5].techs)
        audit(w)

    def test_profile_in_normal_and_arena(self):
        cfg = match.Match(
            teams=(1, 1, 2), ages=(1, 2, 3), civs=("maritime", "agrarian", "cavalry"), limit_s=6
        )
        w, bots = match.setup(cfg, rules=self.rules)
        self.assertEqual([w.observe(i).age for i in (1, 2, 3)], [1, 2, 3])
        self.assertEqual(run(w, bots, interval=3)["players"]["2"]["civ"], "agrarian")
        game = arena.Arena(
            arena.Army("knight", techs=("bloodlines",), civ="cavalry", age=3),
            arena.Army("knight", civ="maritime"),
        )
        w, _ = arena.setup(game, rules=self.rules, reverse=True)
        self.assertEqual([v.hp for v in w.units.values()], [120, 100])
        self.assertEqual([p.age for p in w.players.values()], [3, 4])
        audit(w)

    def test_invalid_profile_and_undefined_requirements(self):
        for key, val in [
            ("requires_any", ["unknown"]),
            ("producers", ["castle_age"]),
            ("min_required", 9),
        ]:
            raw = self.rules.export()
            raw["techs"]["imperial"][key] = val
            with self.assertRaises(ValueError):
                Rules.from_dict(raw)
        with self.assertRaises(ValueError):
            World(Grid.plain(4, 4), [Slot(5, civ="lost")], rules=self.rules)
        with self.assertRaises(ValueError):
            World(Grid.plain(4, 4), [Slot(5, civ="maritime", techs=["bloodlines"])], rules=self.rules)
        with self.assertRaises(ValueError):
            match.Match(teams=(1, 2, 3), civs=("bad-length",))
