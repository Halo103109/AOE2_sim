"""A saved controller cannot silently replace a seat's chosen strictness or labor mode."""
from dataclasses import replace
from itertools import combinations, product
from os import environ
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from sim import converted
from sim.match import Match
from sim.per import host_snapshot
from sim.per.host_match import Package, ScriptMatch
from sim.per.sources import MappingSource
from sim.session import ReplayError
from sim.studio import branch
from sim.studio.archive import Store
from sim.studio.battle import Battle
from sim.studio.packages import LocalAI, registry
from sim.studio.room import Room
from sim.studio.scenes import build
from sim.tests import studio_standin as standin

SOURCE = b"(defrule (true) => (set-goal 1 1) (disable-self))"


class ScriptSettings(TestCase):
    def setUp(self):
        self.enterContext(standin.pinned())
        self.pair = standin.profiles()["match"]
        self.ai = LocalAI("test", MappingSource({"worker.per": SOURCE}), "worker.per")
        self.cfg = dict(mode="match", seed=771, seats=[dict(ai="a"), dict(ai="b")])

    def make(self, approximate=True, gather=True):
        scripts = dict(a=self.ai, b=replace(self.ai, approximate=approximate, gather=gather))
        return Battle(build(self.cfg, self.pair, scripts=scripts))

    def reject(self, src, dst):
        point = branch.freeze(src)
        before = branch.freeze(dst)
        original = dst.world, dst.s, dst.s.controllers, dst.s.controllers[2]
        with self.assertRaisesRegex(ReplayError, "控制器"):
            branch.restore(point, dst)
        self.assertEqual(branch.freeze(dst), before)
        for old, current in zip(original, (dst.world, dst.s, dst.s.controllers, dst.s.controllers[2])):
            self.assertIs(current, old)
        self.assertNotEqual(branch.bindings(src), branch.bindings(dst))

    def test_same_script_different_modes_rejected_both_ways(self):
        modes = list(product((False, True), repeat=2))
        for left, right in combinations(modes, 2):
            with self.subTest(left=left, right=right):
                a, b = self.make(*left), self.make(*right)
                self.assertEqual(a.s.scripts[2]["digest"], b.s.scripts[2]["digest"])
                self.reject(a, b)
                self.reject(b, a)

    def test_same_modes_restore_after_execution(self):
        for preset in product((False, True), repeat=2):
            with self.subTest(mode=preset):
                a, b = self.make(*preset), self.make(*preset)
                a.start()
                a.advance(8)
                a.pause()
                self.assertFalse(a.error)
                point = branch.freeze(a)
                self.assertEqual(branch.bindings(a), branch.bindings(b))
                self.assertIs(branch.restore(point, b), b)
                self.assertEqual(branch.freeze(b), point)
                for game in (a, b):
                    game.start()
                    game.advance(8)
                    self.assertFalse(game.error)
                self.assertEqual(branch.freeze(a), branch.freeze(b))

    def test_per_snapshot_checks_effective_settings_against_template(self):
        def create():
            package = Package(MappingSource({"w.per": SOURCE}), "w.per")
            return ScriptMatch(Match(), {1: package}, idle=(2,))
        template = create()
        saved = host_snapshot.dumps(template)
        for key in ("allow_approximate", "auto_gather", "shares_only", "script_board_after_arrival"):
            with self.subTest(key=key):
                changed = create()
                ai = changed._policy(1).ai
                if key.startswith("script_"):
                    ai.support.book[key] = True
                else:
                    setattr(ai, key, not getattr(ai, key))
                with self.assertRaises(ReplayError):
                    host_snapshot.loads(template, host_snapshot.dumps(changed))
                self.assertEqual(host_snapshot.dumps(template), saved)

    def test_paired_replay_checks_the_current_seat_settings(self):
        with TemporaryDirectory() as tmp:
            store = Store(Path(tmp))

            def room(approximate, gather):
                scripts = {"a": self.ai, "b": replace(self.ai, approximate=approximate, gather=gather)}
                return Room({"match": self.pair}, store, scripts)

            src = room(True, False)
            src.command(dict(id=1, op="load", config=self.cfg))
            src.battle.advance(6, sampled=src.sample)
            saved = src.command(dict(id=2, op="save"))["saved"]
            request = dict(id=1, op="branch", replay=saved, tick=6, speed=8)
            original = {f.name: f.read_bytes() for f in store.root.iterdir()}
            for approximate, gather in ((False, False), (False, True), (True, True)):
                with self.subTest(approximate=approximate, gather=gather):
                    wrong = room(approximate, gather)
                    with self.assertRaisesRegex(ReplayError, "脚本或开局"):
                        wrong.command(request)
                    self.assertIsNone(wrong.battle)
            resumed = room(True, False)
            resumed.command(request)
            self.assertEqual(resumed.battle.speed, 8)
            self.assertEqual(branch.freeze(src.battle), branch.freeze(resumed.battle))
            self.assertEqual(original, {f.name: f.read_bytes() for f in store.root.iterdir()})

    def test_actual_per_controller_must_match_the_checked_header(self):
        def make():
            p = Package(MappingSource({"w.per": SOURCE}), "w.per")
            return ScriptMatch(Match(), {1: p}, idle=(2,))

        game = make()
        raw = host_snapshot.dumps(game)
        unpack = host_snapshot.graph.load

        def changed(*args, **kw):
            state = unpack(*args, **kw)
            policy = state["policies"][1]
            if field == "period":
                policy.schedule = replace(policy.schedule, every=policy.schedule.every + 1)
            else:
                policy.ai.auto_gather = not policy.ai.auto_gather
            return state

        for field in ("auto_gather", "period"):
            with self.subTest(field=field):
                with patch.object(host_snapshot.graph, "load", changed), self.assertRaisesRegex(ReplayError, "controller"):
                    host_snapshot.loads(game, raw)
                self.assertEqual(host_snapshot.dumps(game), raw)
        self.assertEqual(host_snapshot.dumps(host_snapshot.loads(game, raw)), raw)

    def test_runtime_options_are_bound_even_with_equal_initial_state(self):
        for key in ("allow_approximate", "auto_gather", "shares_only", "batch_misses", "independent_rally"):
            with self.subTest(key=key):
                src = self.make()
                h = src.s.controllers[2]
                setattr(h, key, not getattr(h, key))
                self.reject(src, self.make())

    def test_single_seat_budget_must_match(self):
        src = self.make()
        src.s.controllers[2].machine.budget += 1
        self.reject(src, self.make())


@skipUnless(environ.get("AOE2_TEST_PROFILES") and environ.get("IMMORTAL_REGISTRY"),
            "requires a local converted profile and Immortal registry")
class ImmortalSettings(TestCase):
    def test_real_approximate_point_never_replaces_a_strict_host(self):
        pair = converted.load("match", Path(environ["AOE2_TEST_PROFILES"]))
        packages = registry(Path(environ["IMMORTAL_REGISTRY"]), *converted.script_catalog(pair))
        if "immortal" not in packages:
            self.skipTest("Immortal is not registered")
        package = packages["immortal"]
        cfg = dict(mode="match", seed=771, limit_s=5400,
                   seats=[dict(ai="immortal", civ="franks", difficulty="extreme") for _ in range(2)])

        def make(flag):
            p = replace(package, approximate=flag, gather=False)
            return Battle(build(cfg, pair, scripts={"immortal": p}))

        original, target = make(True), make(False)
        self.assertEqual(original.s.scripts[1]["digest"], target.s.scripts[1]["digest"])
        self.assertTrue(all(c.shares_only for c in original.s.controllers.values()))
        original.start()
        original.advance(2)
        self.assertEqual(original.world.tick, 2)
        self.assertFalse(original.error)
        original.pause()
        new = branch.freeze(target)
        with self.assertRaisesRegex(ReplayError, "控制器"):
            branch.restore(branch.freeze(original), target)
        self.assertEqual(branch.freeze(target), new)
        self.assertTrue(all(not c.allow_approximate and not c.auto_gather for c in target.s.controllers.values()))
