"""Separate death, sight loss and visible range exits for a designated castle target."""
import os
from pathlib import Path
from unittest import TestCase, skipUnless

from sim import Grid, Order, Slot, World, converted
from sim.combat import separation
from sim.economy import audit


def arrange(mode, *, pair=None, reverse=False, owner=1, structure="castle", observer=True,
            kind="depart", distance=8.5):
    foe = 3-owner
    face = -1 if reverse else 1

    def point(x, y):
        return (48-x if reverse else x, y)

    systems = dict(pair.options["systems"]) if pair else {"timing": {}}
    if mode != "off":
        systems["building_guard"] = {"castle_retarget": True} if mode == "new" else {}
    slots = [Slot(i, age=3, civ="britons" if pair else "", facing=face if i == owner else -face) for i in (1, 2)]
    w = World(Grid.plain(48, 32), slots, hz=2, systems=systems, rules=pair.rules if pair else None)
    base = pair.options["base"] if pair else "town_center"
    w.spawn(owner, base, point(5, 6))
    w.spawn(foe, base, point(43, 24))
    actor = w.spawn(owner, structure, point(12, 14))
    b = w.spawn(foe, "ram", point(18.5, 16.5))
    a = w.spawn(foe, "ram", point(12+distance, 13.5), hp=1 if kind == "death" else None)
    if observer:
        w.spawn(owner, "villager", point(25.5, 10.5))
    return w, actor, a, b, point(36.5, 13.5)


def shots(w, actor, tag, target, after=0):
    return [e["tick"] for e in w.events if e["actor"] == actor and e["event"] == tag
            and e["target"] == target and e["tick"] > after and e.get("damage", 1) > 0]


class CastleRetarget(TestCase):
    def attack(self, w, owner, actor, a):
        target = w.contact_id(owner, a)
        self.assertIsNotNone(target)
        row, = w.issue({owner: [Order(actor, "attack", target)]})
        self.assertFalse(row[2])
        return row.serial

    def measure(self, mode, kind, pair=None, owner=1, reverse=False, observer=True):
        w, actor, a, b, goal = arrange(mode, pair=pair, owner=owner, reverse=reverse, kind=kind, observer=observer)
        w.step()
        self.assertEqual(w.units[actor].focus, b)
        self.assertEqual(self.attack(w, owner, actor, a), (1, 1))
        while w.tick < 7:
            w.step()
        self.assertTrue(shots(w, actor, "fire", a))
        if kind == "depart":
            self.assertEqual(w.units[actor].focus, a)
            self.assertFalse(w.issue({3-owner: [Order(a, "move", point=goal)]})[0][2])
        exit_tick = lock = ready = None
        for _ in range(50):
            w.observe(owner)
            if a in w.units and exit_tick is None:
                u, v = w.units[actor], w.units[a]
                if separation(u, v, w.spec(u), w.spec(v)) > w.spec(u).reach + 1e-8:
                    exit_tick, ready = w.tick, u.ready
                    if observer:
                        self.assertIn(a, w.players[owner].visible)
            w.step()
            if lock is None and w.units[actor].focus == b:
                lock = w.tick
                if kind == "depart" and mode == "new" and observer:
                    self.assertIn(a, w.units)
                    self.assertIn(a, w.players[owner].visible)
            audit(w)
        self.assertEqual(w.commanded[actor], (1, 1))
        changes = [e for e in w.events if e["actor"] == actor and e["event"] == "guard_resumed"]
        if mode == "off":
            self.assertIsNone(lock)
            self.assertFalse(changes)
            self.assertFalse(shots(w, actor, "fire", b, 1))
            return
        change, = changes
        fire = shots(w, actor, "fire", b, 1)[0]
        hit = shots(w, actor, "damage", b, fire)[0]
        self.assertEqual(lock, change["tick"] + 1)
        self.assertLessEqual(lock, fire)
        self.assertLess(fire, hit)
        if kind == "death":
            self.assertNotIn(a, w.units)
            self.assertNotIn("reason", change)
        elif mode == "new" and observer:
            self.assertEqual(change.get("reason"), "castle_range_exit")
            self.assertEqual(change["tick"], exit_tick + 1)
            self.assertEqual(fire, max(ready, lock))
            self.assertFalse(shots(w, actor, "fire", a, exit_tick))
        return lock, fire, hit

    def pairs(self, pair=None):
        for kind in ("death", "depart"):
            results = []
            for owner, reverse in ((1, False), (2, True)):
                self.measure("off", kind, pair, owner, reverse)
                old = self.measure("old", kind, pair, owner, reverse)
                new = self.measure("new", kind, pair, owner, reverse)
                if kind == "death":
                    self.assertEqual(old, new)
                else:
                    self.assertLess(new[0], old[0])
                results.append(new)
            self.assertEqual(*results)

    def test_release_and_real_damage_in_both_directions(self):
        self.pairs()

    @skipUnless(os.getenv("AOE2_TEST_PROFILES"), "needs verified Build 188329 conversion")
    def test_registered_release_and_real_damage(self):
        self.pairs(converted.load("match", Path(os.environ["AOE2_TEST_PROFILES"])))

    @skipUnless(os.getenv("AOE2_TEST_PROFILES"), "needs a castle that can produce units")
    def test_only_an_explicit_renewal_blocks_retargeting_at_the_range_boundary(self):
        pair = converted.load("match", Path(os.environ["AOE2_TEST_PROFILES"]))
        for action in ("none", "attack", "rally"):
            with self.subTest(action=action):
                w, actor, a, b, goal = arrange("new", pair=pair)
                w.step()
                self.attack(w, 1, actor, a)
                while w.tick < 7:
                    w.step()
                self.assertFalse(w.issue({2: [Order(a, "move", point=goal)]})[0][2])
                u, v = w.units[actor], w.units[a]
                while separation(u, v, w.spec(u), w.spec(v)) <= w.spec(u).reach + 1e-8:
                    self.assertLess(w.tick, 25)
                    w.step()
                w.observe(1)
                self.assertIn(a, w.players[1].visible)
                self.assertEqual(u.aiming, a)
                if action == "attack":
                    self.assertEqual(self.attack(w, 1, actor, a), (2, w.tick))
                if action == "rally":
                    receipt, = w.issue({1: [Order(actor, "rally", point=(22.5, 16.5))]})
                    self.assertFalse(receipt[2])
                    self.assertEqual(receipt.serial, (2, w.tick))
                edge = w.tick
                for _ in range(10):
                    w.step()
                    audit(w)
                if action == "attack":
                    self.assertEqual(u.order, Order(actor, "attack", a))
                    self.assertFalse(shots(w, actor, "fire", b, edge))
                    self.assertFalse(w.counts["guard_resumed"])
                else:
                    self.assertEqual(u.order, Order(actor, "guard"))
                    self.assertEqual(w.counts["guard_resumed"], 1)
                    result = (shots(w, actor, "fire", b, edge), shots(w, actor, "damage", b, edge))
                    self.assertTrue(all(result))
                    if action == "none":
                        control = result
                    else:
                        self.assertEqual(result, control)

    def test_intervening_loss_of_sight_keeps_existing_guard_path(self):
        # In one normal step a scout can cross *both* boundaries. A slower
        # ram is still visible after leaving range even without a spotter.
        for extra in (False, True):
            w = World(Grid.plain(48, 32), [Slot(1), Slot(2)], hz=2,
                      systems={"timing": {}, "building_guard": {"castle_retarget": extra}})
            actor = w.spawn(1, "castle", (12, 14))
            a = w.spawn(2, "scout", (22.3, 14))
            b = w.spawn(2, "ram", (18.5, 16.5))
            self.attack(w, 1, actor, a)
            self.assertFalse(w.issue({2: [Order(a, "move", point=(35.5, 14))]})[0][2])
            w.step()
            self.assertEqual(w.units[actor].aiming, a)
            w.observe(1)
            self.assertIn(a, w.units)
            self.assertNotIn(a, w.players[1].visible)
            w.step()
            self.assertIsNone(w.units[actor].last_target)
            self.assertEqual([e for e in w.events if e["event"] == "guard_resumed"],
                             [dict(tick=2, actor=actor, event="guard_resumed")])
            w.step()
            self.assertEqual(w.units[actor].focus, b)

    def test_never_in_range_or_inside_minimum_does_not_cancel_designation(self):
        for distance in (2.5, 10.8):
            w, actor, a, b, _ = arrange("new", distance=distance)
            self.attack(w, 1, actor, a)
            for _ in range(9):
                w.step()
            self.assertEqual(w.units[actor].order, Order(actor, "attack", a))
            self.assertFalse(shots(w, actor, "fire", b))
            self.assertFalse(w.counts["guard_resumed"])

    def test_tower_and_repeated_manual_order_keep_their_target(self):
        for kind in ("tower", "castle"):
            w, actor, a, b, goal = arrange("new", structure=kind)
            self.attack(w, 1, actor, a)
            w.step()
            self.assertEqual(w.units[actor].aiming, a)
            self.assertFalse(w.issue({2: [Order(a, "move", point=goal)]})[0][2])
            for _ in range(13):
                if kind == "castle":
                    self.attack(w, 1, actor, a)
                w.step()
            self.assertEqual(w.units[actor].order, Order(actor, "attack", a))
            self.assertFalse(shots(w, actor, "fire", b))
            self.assertFalse(w.counts["guard_resumed"])
        with self.assertRaises(ValueError):
            World(Grid.plain(32, 32), [Slot(1), Slot(2)], systems={"building_guard": {"castle_retarget": 1}})
