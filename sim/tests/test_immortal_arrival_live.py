"""Offline reproduction. Requires the operator's own Immortal and DAT conversion."""
from os import environ
from pathlib import Path
from unittest import TestCase, skipUnless

from sim import converted
from sim.economy import audit
from sim.session.codec import ReplayError
from sim.studio.battle import Battle
from sim.studio.branch import freeze, restore
from sim.studio.packages import LocalAI, registry
from sim.studio.scenes import build


class LegacyOrderAI(LocalAI):
    def bind(self, cfg, owner, difficulty, rules, **settings):
        settings["book"] = dict(settings["book"], script_board_after_arrival=False)
        return super().bind(cfg, owner, difficulty, rules, **settings)


@skipUnless(environ.get("AOE2_TEST_PROFILES") and environ.get("IMMORTAL_REGISTRY"),
            "requires a local DAT 188329 conversion and Immortal v0.10f")
class RealBoardOrders(TestCase):
    def setUp(self):
        self.package = converted.load("match", Path(environ["AOE2_TEST_PROFILES"]))
        self.scripts = registry(Path(environ["IMMORTAL_REGISTRY"]),
                                *converted.script_catalog(self.package))
        if "immortal" not in self.scripts:
            self.skipTest("Immortal is not registered")
        bot = self.scripts["immortal"]
        if not bot.approximate or not bot.gather:
            self.skipTest("requires the registered gathering helper and approximate mode")

    def scene(self, enabled):
        scripts = dict(self.scripts)
        if not enabled:
            scripts["immortal"] = LegacyOrderAI(**vars(scripts["immortal"]))
        cfg = dict(mode="match", seed=10, terrain="open", spacing=36, limit_s=300,
                   wildlife="illustrative", reverse=False,
                   seats=[dict(ai="immortal", civ="britons", difficulty="extreme"),
                          dict(ai="builtin", civ="franks", difficulty="moderate")])
        game = Battle(build(cfg, self.package, scripts=scripts))
        ai = game.s.controllers[1]
        if ai.script.digest != "f745fc813cc75b5456625103e289485137f087525ce3ed37814d9e67548e6af2":
            self.skipTest("different Immortal expansion")
        self.assertEqual(game.world.rules.fingerprint, converted.LIVE)
        self.assertFalse(game.world.livestock.verified)
        self.assertIs(ai.support.book.get("script_board_after_arrival", False), enabled)
        return game

    def advance(self, game, tick):
        game.advance(tick - game.world.tick)
        self.assertFalse(game.error)
        self.assertEqual(game.world.tick, tick)
        self.assertEqual(game.failed[1], 0)
        audit(game.world)

    def watch(self, game, enabled):
        w, ai = game.world, game.s.controllers[1]
        villager, second, tc = (1 << 32) + 14, (1 << 32) + 15, (1 << 32) + 1
        w.trace = True
        self.advance(game, 551)
        self.assertEqual([(o.verb, o.point) for o in ai.orders if o.actor == second],
                         [("move", (14.5, 36.5))])
        self.advance(game, 566)
        prefix = w.checksum()
        self.assertEqual(w.units[villager].cargo, 9)
        self.advance(game, 567)
        self.assertEqual([(o.verb, o.target) for o in ai.orders if o.actor == villager],
                         [("board", tc)] if enabled else [("gather", -1)])
        self.assertEqual(villager in ai.assisted, not enabled)
        self.assertEqual(ai.approximation_counts.get("order:board-after-arrival", 0), int(enabled))
        self.assertEqual(w.units[villager].inside, tc if enabled else 0)
        # The unload is issued at the start of tick 570. Observe after that batch.
        self.advance(game, 571)
        self.assertFalse(w.units[villager].inside)
        self.assertEqual([(e["event"], e["tick"]) for e in w.events
                          if e["event"] in ("boarded", "unloaded") and e["actor"] == villager],
                         [("boarded", 567), ("unloaded", 570)] if enabled else [])
        self.advance(game, 600)
        deliveries = [(e["tick"], e["resource"], e["amount"]) for e in w.events
                      if e["event"] == "delivery" and e["actor"] == villager]
        self.assertEqual(deliveries, [(575, "food", 9)] if enabled else [(596, "food", 10)])
        return prefix, w.checksum(), tuple(w.players[1].totals["delivered"]), freeze(game).state

    def test_only_the_confirmed_no_progress_step_yields(self):
        old = self.scene(False)
        self.advance(old, 548)
        before = self.watch(old, False)
        new = self.scene(True)
        self.advance(new, 548)
        point = freeze(new)
        other = self.scene(False)
        before_restore = freeze(other).state
        with self.assertRaisesRegex(ReplayError, "PER"):
            restore(point, other)
        self.assertEqual(freeze(other).state, before_restore)
        after = self.watch(new, True)
        self.assertEqual(before[0], after[0])
        self.assertNotEqual(before[1], after[1])
        self.assertEqual(before[2][0], 573)
        self.assertEqual(after[2][0], 572)
        self.assertEqual(after, self.watch(restore(point, self.scene(True)), True))
