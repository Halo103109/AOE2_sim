"""Opt-in local checks. Use the registered Immortal expansion and the pinned live conversion."""
from os import environ
from pathlib import Path
from unittest import TestCase, skipUnless

from sim import converted
from sim.economy import audit
from sim.session import ReplayError
from sim.studio.battle import Battle
from sim.studio.branch import freeze, restore
from sim.studio.packages import LocalAI, registry
from sim.studio.scenes import build


class Legacy(LocalAI):
    """Restore the old default-object behavior without altering the registered package."""

    def bind(self, cfg, owner, difficulty, rules, **settings):
        settings["book"] = dict(settings["book"], script_building_repair=False, script_local_deposit=False)
        return super().bind(cfg, owner, difficulty, rules, **settings)


@skipUnless(environ.get("AOE2_TEST_PROFILES") and environ.get("IMMORTAL_REGISTRY"),
            "requires the local DAT 188329 conversion and registered Immortal v0.10f")
class LiveBuildingOrders(TestCase):
    def setUp(self):
        self.profile = converted.load("match", Path(environ["AOE2_TEST_PROFILES"]))
        self.packages = registry(Path(environ["IMMORTAL_REGISTRY"]), *converted.script_catalog(self.profile))
        bot = self.packages.get("immortal")
        if not bot or not bot.approximate or not bot.gather:
            self.skipTest("requires an assisted approximate Immortal seat")

    def scene(self, adapter):
        scripts = dict(self.packages)
        scripts["immortal"] = adapter(**dict(vars(scripts["immortal"]), script_building_repair=True,
                                              script_local_deposit=True))
        config = dict(mode="match", seed=10, terrain="open", spacing=36, limit_s=5400, wildlife=False,
                      seats=[dict(ai="builtin", civ="franks", difficulty="moderate"),
                             dict(ai="immortal", civ="britons", difficulty="extreme")])
        game = Battle(build(config, self.profile, scripts=scripts))
        ai = game.s.controllers[2]
        if ai.script.digest != "8df5565d74a71ad3fb4b929d71618f8fcdedba0552a08fca9570f7ef174c36f3":
            self.skipTest("different Immortal expansion")
        self.assertEqual(game.world.rules.fingerprint, converted.LIVE)
        self.assertIsNone(game.world.systems.wildlife)
        for key in ("script_building_repair", "script_local_deposit"):
            self.assertIs(ai.support.book[key], adapter is LocalAI)
        return game

    def watch(self, game, enabled):
        world, ai = game.world, game.s.controllers[2]
        worker, center = (2 << 32) + 107, (2 << 32) + 1
        self.assertEqual(world.tick, 3950)
        self.assertEqual(world.units[worker].cargo, 0)
        self.assertEqual(world.units[center].hp, 1200)
        world.trace = True
        game.advance(1)
        self.assertFalse(game.error)
        orders = [o for o in ai.orders if o.actor == worker]
        self.assertEqual(len(orders), 1)
        self.assertNotIn(worker, ai.assisted)
        if enabled:
            self.assertEqual((orders[0].verb, orders[0].target), ("repair", center))
            self.assertEqual(ai.first_approximation["order:default-building-repair"], 5213)
        else:
            self.assertEqual((orders[0].verb, orders[0].point), ("move", world.units[center].pos))
        game.advance(5)
        self.assertFalse(game.error)
        self.assertEqual(game.failed[2], 0)
        charges = [e for e in world.events if e["event"] == "repair_paid" and e["target"] == center]
        if enabled:
            self.assertTrue(charges)
            self.assertEqual((charges[0]["tick"], charges[0]["worker"], tuple(charges[0]["cost"])),
                             (3954, worker, (0, 1, 0, 1)))
        else:
            self.assertFalse(charges)
        carrier = (2 << 32) + 75
        self.assertEqual(world.tick, 3956)
        self.assertEqual(world.units[carrier].cargo, 5)
        game.advance(1)
        self.assertFalse(game.error)
        self.assertNotIn(carrier, ai.assisted)
        self.assertEqual([o.verb for o in ai.orders if o.actor == carrier], ["drop" if enabled else "move"])
        deliveries = [(e["tick"], e["target"], e["resource"], e["amount"]) for e in world.events
                      if e["event"] == "delivery" and e["actor"] == carrier]
        self.assertEqual(deliveries, [(3957, center, "wood", 5)] if enabled else [])
        if enabled:
            self.assertEqual(ai.first_approximation["order:default-local-deposit"], 5213)
            self.assertEqual(world.units[carrier].cargo, 0)
        self.assertEqual(game.failed[2], 0)
        audit(world)
        return world.checksum(), freeze(game).state, tuple(world.players[2].stock)

    def test_workers_repair_or_deliver_at_a_damaged_center(self):
        old, new = self.scene(Legacy), self.scene(LocalAI)
        for game in (old, new):
            game.advance(3950)
            self.assertFalse(game.error)
        self.assertEqual(old.world.checksum(), new.world.checksum())
        point = freeze(new)
        other = self.scene(Legacy)
        before = freeze(other).state
        with self.assertRaisesRegex(ReplayError, "PER"):
            restore(point, other)
        self.assertEqual(freeze(other).state, before)
        self.watch(old, False)
        result = self.watch(new, True)
        self.assertEqual(result, self.watch(restore(point, self.scene(LocalAI)), True))
