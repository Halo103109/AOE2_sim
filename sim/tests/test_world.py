from dataclasses import FrozenInstanceError, replace
import unittest

from sim import World, Slot, Rules, Order
from sim.economy import audit
from sim.map import Grid
from sim.scenario import reset


class WorldTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = Rules.load()

    def make(self, **kw):
        return World(Grid.plain(32, 24), [Slot(3), Slot(8)], rules=self.rules, **kw)

    def test_replay_and_snapshot_mid_flight(self):
        w = self.make(seed=711)
        a = w.spawn(3, "archer", (3.5, 7.5))
        b = w.spawn(8, "militia", (7.5, 7.5))
        w.advance({3: [Order(a, "attack", b)]}, until=.75)
        self.assertTrue(w.shots)
        snapshot = w.snapshot()
        check = snapshot.checksum()
        r = w.fork(snapshot)
        w.advance(until=15)
        r.advance(until=15)
        self.assertEqual(w.checksum(), r.checksum())
        self.assertEqual(w.events, r.events)
        other = w.fork(snapshot)
        other.advance({8: [Order(b, "move", point=(20, 8))]}, until=15)
        self.assertNotEqual(w.checksum(), other.checksum())
        self.assertEqual(check, snapshot.checksum())
        self.assertEqual(snapshot.tick, 3)
        self.assertEqual(snapshot.units[b].hp, self.rules.types["militia"].hp)

    def test_unseen_reinforcement_cannot_leak_through_own_ids_or_view(self):
        a = self.make()
        u = a.spawn(3, "spearman", (2, 3))
        a.spawn(8, "knight", (21, 17))
        b = a.fork()
        hidden = b.spawn(8, "castle", (26, 16))
        self.assertEqual(a.spawn(3, "villager", (5, 3)), b.spawn(3, "villager", (5, 3)))
        for w in (a, b):
            self.assertEqual(w.issue({3: [Order(u, "attack", hidden)]})[0][2], "no_visible_enemy")
            w.advance(until=5)
        self.assertEqual(a.observe(3), b.observe(3))
        self.assertNotEqual(a.observe(8), b.observe(8))
        with self.assertRaises(FrozenInstanceError):
            a.observe(3).own[0].hp = 0

    def test_hidden_location_is_stale_and_visible_empty_tile_clears_it(self):
        w = self.make()
        a = w.spawn(3, "scout", (4, 5))
        b = w.spawn(8, "spearman", (12, 5))
        first = w.observe(3).visible[0]
        w.advance({3: [Order(a, "move", point=(1, 5))]}, until=3)
        seen = w.observe(3).memory[0]
        self.assertEqual(seen.pos, first.pos)
        w.advance({8: [Order(b, "move", point=(30, 5))]}, until=12)
        self.assertEqual(w.observe(3).memory, (seen,))
        w.advance({3: [Order(a, "move", point=seen.pos)]}, until=20)
        self.assertFalse(w.observe(3).memory)

    def test_commands_are_simultaneous_and_double_ko_is_draw(self):
        w = self.make(victory="last_standing")
        a = w.spawn(3, "knight", (6, 6), hp=1)
        b = w.spawn(8, "knight", (7, 6), hp=1)
        r = w.fork()
        intents = {8: [Order(b, "attack", a)], 3: [Order(a, "attack", b)]}
        w.advance(intents, until=2)
        r.advance(dict(reversed(list(intents.items()))), until=2)
        self.assertEqual(w.events, r.events)
        self.assertEqual(w.checksum(), r.checksum())
        self.assertEqual(w.result()["status"], "draw")
        self.assertEqual(w.counts["death"], 2)
        self.assertRaises(ValueError, w.step)
        audit(w)

    def test_slot_teams_and_conflicts(self):
        w = World(Grid.plain(20, 15), [Slot(6, 1), Slot(2, 1), Slot(9)])
        a, b, c = [w.spawn(k, "archer", (k, 4)) for k in (2, 6, 9)]
        self.assertEqual(w.observe(2).allies, (2, 6))
        self.assertTrue(w.issue({2: [Order(a, "attack", b)]})[0][2])
        self.assertTrue(w.issue({2: [Order(c, "idle")]})[0][2])
        replies = w.issue({2: [Order(a, "attack", c), Order(a, "move", point=(6, 7))]})
        self.assertEqual([r[2] for r in replies], ["conflict"]*2)
        self.assertEqual(w.units[a].order.verb, "idle")

    def test_illegal_and_timeout(self):
        w = self.make(limit_s=5, victory="conquest", trace=False)
        a = w.spawn(3, "villager", (2, 4))
        w.spawn(8, "militia", (24, 10))
        self.assertEqual(w.issue({3: [Order(a, "move", point=(-7, 2))]})[0][2], "invalid_destination")
        self.assertRaises(ValueError, w.spawn, 8, "galley", (13, 8))
        self.assertRaises(ValueError, w.advance, until=1.58)
        w.advance(until=6)
        self.assertEqual(w.result()["status"], "timeout")
        self.assertFalse(w.events)
        self.assertEqual(w.time, 5)

    def test_scenario_reuse_and_streams(self):
        data = dict(schema="sim.scenario.v1", map={"width": 24, "height": 12},
                    slots=[dict(id=5), dict(id=12)], seed=100,
                    units=[dict(label="lead", owner=5, kind="scout", pos=[4, 3]),
                           dict(label="bait", owner=12, kind="archer", pos=[8, 3])],
                    orders=[dict(owner=5, actor="lead", verb="attack", target="bait")])
        a, b = reset(data), reset(data)
        self.assertEqual(a.checksum(), b.checksum())
        a.rng("map").random()
        self.assertEqual(a.rng("combat").random(), b.rng("combat").random())
        self.assertNotEqual(a.rng("next").random(), reset(data, seed=0).rng("next").random())
        data["units"][0]["pos"][0] = 1
        self.assertEqual(a.observe(5).own[0].pos, (4, 3))
        self.assertRaises(ValueError, reset, dict(data, typo=True))

    def test_supply_profile(self):
        original = self.rules.export()
        self.assertEqual(Rules.from_dict(original).fingerprint, self.rules.fingerprint)
        original["types"]["knight"]["hp"] = 10
        changed = Rules.from_dict(original)
        self.assertNotEqual(changed.fingerprint, self.rules.fingerprint)
        self.assertEqual(self.rules.types["knight"].hp, 100)
        self.assertRaises(ValueError, replace, changed.types["knight"], hp=0)
