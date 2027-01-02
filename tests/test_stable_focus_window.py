"""Exercise the research scopes with a public script. No live files."""
from contextlib import redirect_stderr
from io import StringIO
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from sim import Grid, Order, Slot, World, combat
from sim.per.host_facts import Facts
from sim.per.sources import MappingSource
from sim.studio.packages import LocalAI
from tools import stable_focus_window as window
from tools import stable_probe as probe


class FocusWindows(TestCase):
    def test_each_window_forks_the_untouched_game(self):
        text = b"""
            (defrule (true) => (set-strategic-number 251 0))
            (defrule (player-valid focus-player) => (set-goal 70 1))
            (defrule (player-valid focus-player) => (set-goal 71 1))
        """
        package = LocalAI("Public", MappingSource({"p.per": text}), "p.per", approximate=True, gather=True)
        args = SimpleNamespace(fixture=True, seed=771, reverse=False, at=[2, 8], ticks=4, rule=1)
        old = Facts.execute
        with probe.inputs(args) as (pair, _):
            scripts = {"probe": package}
            rows = window.windows(args, pair, scripts)
            self.assertIs(Facts.execute, old)
            direct = probe.opening(args, pair, scripts)
            chain = window.sha256(bytes.fromhex(probe.codec.digest(probe.state(direct, 0))))
            for row in rows:
                while direct.world.tick < row["stop"]:
                    frame = probe.advance(direct, direct.world.tick, len(direct.world.events))
                    chain.update(bytes.fromhex(probe.codec.digest(frame)))
                self.assertEqual(chain.hexdigest(), row["frames_sha256"])
                self.assertEqual(row["verified_frames"], 4)
                for key, count in (("selected", 2), ("all_focus", 4)):
                    self.assertEqual(row[key]["uses"], [count, count])
                    self.assertEqual(row[key]["first_frame_change"], row["start"] + 1)
                    # Goals alone change the VM without forcing any game action.
                    self.assertIsNone(row[key]["first_world_change"])
                    self.assertEqual(row[key]["seats"], row["control"])
        self.assertIs(Facts.execute, old)

    def test_one_defense_can_recover_in_just_one_disposable_copy(self):
        def make():
            w = World(Grid.plain(32, 20), [Slot(1), Slot(2)], systems={"timing": {}}, hz=4)
            tower = w.spawn(1, "tower", (6, 10))
            first = w.spawn(2, "militia", (10.5, 10.5), hp=1)
            w.spawn(2, "militia", (11.5, 9.5))
            w.step({1: [Order(tower, "attack", w.contact_id(1, first))]})
            for _ in range(20):
                if first not in w.units:
                    break
                w.step()
            self.assertNotIn(first, w.units)
            return SimpleNamespace(world=w), tower

        def step(b):
            b.world.step()
            self.assertNotIn("building_guard", b.world.systems.modules)
            return dict(tick=b.world.tick, world=b.world.checksum())

        game, actor = make()
        start = game.world.tick
        control = [step(game) for _ in range(20)]
        plan = combat.plan
        with patch.object(window, "_frame", step):
            old = window._defense(make()[0], actor, control, recover=False)
            new = window._defense(make()[0], actor, control, recover=True)
        self.assertIs(combat.plan, plan)
        self.assertEqual((old["after_loss"], old["volleys"], old["hits"], old["guard_resumed"]),
                         ("idle", 0, 0, 0))
        self.assertGreater(old["eligible_frames"], 0)
        self.assertIsNone(old["first_world_change"])
        self.assertEqual((new["after_loss"], new["first_world_change"], new["guard_resumed"]),
                         ("guard", start + 1, 1))
        self.assertIsNone(new["first_retask"])
        self.assertGreater(new["first_fire"], start + 1)
        self.assertGreater(new["hits"], 0)
        self.assertGreater(new["damage"], 0)

    def test_overlapping_or_invalid_defenses_do_not_load_inputs(self):
        for selection in (["59", "2", "1"], ["1", "1", "1"], ["10740", "1", "1"], ["170", "3", "1"],
                          ["180", "1", "0"], ["180", "1", str(2**32)]):
            with self.subTest(selection=selection), redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                window.main(["--at", "60", "--rule", "1", "--guard", *selection])

    def test_invalid_windows_do_not_load_inputs(self):
        for argv in (["--at", "0", "59"], ["--at", "10800"], ["--at", "-1"], ["--at", "0", "--ticks", "0"]):
            with self.subTest(argv=argv), redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                window.main(["--rule", "1", *argv])
