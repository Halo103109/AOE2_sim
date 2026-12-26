"""A projection of settled sight must not prime the world's per-tick aura cache."""
from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
import unittest

from sim import Grid, Order, Rules, Slot, World, converted
from sim.studio.battle import Battle
from sim.tests.test_studio_inspection import frozen

PUBLIC = {"projectiles": {"weapons": {"archer": {"lead_tech": "fletching"}}}}


def scene(rules, systems, techs):
    # Both profiles get the same illustrative aura. The archer actually receives it.
    aura = {"effects": [{"name": "archers", "source": "knight", "targets": ["archer"],
                         "radius": 3, "attack": 2}]}
    w = World(Grid.plain(36, 24), [Slot(1, age=4, techs=techs), Slot(2, age=4)],
              rules=rules, systems={**systems, "auras": aura})
    w.spawn(1, "knight", (6.5, 8.5))
    archer = w.spawn(1, "archer", (7.5, 8.5))
    foe = w.spawn(2, "knight", (11, 8.5))
    battle = Battle(SimpleNamespace(world=w))
    w._refresh()  # Resolving pending sightings is a separate, intentional state change.
    return battle, archer, foe


class ObserverTests(unittest.TestCase):
    def check_views(self, rules, systems, techs):
        battle, uid, foe = scene(rules, systems, techs)
        w = battle.world
        buffed = w._auras.snapshot(w)
        current = w.players[1].types["archer"]
        self.assertEqual(buffed[uid].attack, current.attack + 2)
        self.assertEqual(buffed[uid].projectile, current.projectile)
        if techs:
            self.assertGreater(current.attack, rules.types["archer"].attack)

        for name, read in (("own", lambda: w.observe(1)), ("seat", lambda: battle.snapshot(1)),
                           ("referee", battle.snapshot)):
            with self.subTest(view=name, techs=techs):
                w._aura_specs = buffed
                before = frozen(w)
                warm = read()
                self.assertIs(w._aura_specs, buffed)
                self.assertEqual(frozen(w), before)
                w._aura_specs = None
                before = frozen(w)
                self.assertEqual(read(), warm)
                self.assertIsNone(w._aura_specs)
                self.assertEqual(frozen(w), before)

        knight, archer = w.observe(1).own
        self.assertEqual(archer.id, uid)
        self.assertFalse(hasattr(knight, "projectile_lead"))
        self.assertEqual(archer.projectile_lead, bool(techs))

        # The same volley must play out with cold and populated caches.
        target = w.contact_id(1, foe)
        w.issue({1: [Order(uid, "attack", target)]})
        control = w.fork()
        for _ in range(12):
            w.step()
            control.step()
            w._refresh()
            control._refresh()
            w._aura_specs = None
            self.assertIsNotNone(control._aura_specs)
            self.assertEqual(w.observe(1), control.observe(1))
            self.assertIsNone(w._aura_specs)
            self.assertEqual(w.checksum(), control.checksum())
            self.assertEqual(w.events, control.events)
        self.assertTrue(any(e["event"] == "fire" and e["actor"] == uid for e in w.events))

    def test_projectile_leading_with_and_without_posture(self):
        rules = Rules.load()
        for techs in ((), ("fletching",)):
            for extra in ({}, {"posture": {}}):
                with self.subTest(posture=bool(extra), techs=techs):
                    self.check_views(rules, {**PUBLIC, **extra}, techs)

    def test_projectile_presence_uses_the_seats_upgraded_type(self):
        # This synthetic technology removes projectile speed. Reading rules.types
        # instead of the seat's own types would still expose a projectile marker.
        source = Rules.load()
        data = source.export()
        data["techs"]["fletching"]["effects"] = [
            {"targets": ["archer"], "add": {"projectile": -source.types["archer"].projectile}}]
        rules = Rules.from_dict(data)
        battle, _, _ = scene(rules, PUBLIC, ("fletching",))
        w = battle.world
        self.assertGreater(w.rules.types["archer"].projectile, 0)
        self.assertEqual(w.players[1].types["archer"].projectile, 0)
        w._aura_specs = None
        self.assertFalse(hasattr(w.observe(1).own[1], "projectile_lead"))
        self.assertIsNone(w._aura_specs)

    @unittest.skipUnless(os.environ.get("AOE2_TEST_PROFILES"), "set AOE2_TEST_PROFILES to local live-v1 parent")
    def test_live_projectiles_before_and_after_ballistics(self):
        profile = converted.load("arena", Path(os.environ["AOE2_TEST_PROFILES"]))
        self.assertEqual(profile.rules.fingerprint, converted.LIVE)
        for techs in ((), ("fletching", "ballistics")):
            with self.subTest(techs=techs):
                self.check_views(profile.rules, profile.options, techs)


if __name__ == "__main__":
    unittest.main()
