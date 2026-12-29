"""Direct restore must reject a different opening before changing the destination."""
from unittest import TestCase
from unittest.mock import patch

from sim.per.sources import MappingSource
from sim.session import ReplayError
from sim.studio import branch
from sim.studio.battle import Battle
from sim.studio.packages import LocalAI
from sim.studio.scenes import build
from sim.tests import studio_standin as standin


def package(goal):
    data = f"(defrule (true) => (set-goal 1 {goal}) (disable-self))".encode()
    return LocalAI("test", MappingSource({"match.per": data}), "match.per", approximate=True, gather=True)


class PointInputs(TestCase):
    def setUp(self):
        self.enterContext(standin.pinned())
        self.profile = standin.profiles()["match"]

    def make(self, *, second=42, seats=None, **config):
        cfg = dict(mode="match", seed=771, seats=seats or [dict(ai="a"), dict(ai="b")], **config)
        return Battle(build(cfg, self.profile, scripts={"a": package(41), "b": package(second)}))

    def unchanged_on_error(self, point, dst, reason=None):
        before = branch.freeze(dst)
        original = dst.world, dst.s.world, dst.s.controllers, dst.s.controllers[2], dst.decisions, dst.flight
        with self.assertRaises(ReplayError) as error:
            branch.restore(point, dst)
        if reason:
            self.assertIn(reason, str(error.exception))
        for prev, now in zip(original, (dst.world, dst.s.world, dst.s.controllers, dst.s.controllers[2],
                                        dst.decisions, dst.flight)):
            self.assertIs(prev, now)
        self.assertEqual(branch.freeze(dst), before)

    def test_direct_restore_binds_each_period_in_both_directions(self):
        for seat in (1, 2):
            for reverse in (False, True):
                with self.subTest(seat=seat, reverse=reverse):
                    src, dst = self.make(), self.make()
                    (src if reverse else dst).s.periods[seat] *= 2
                    self.assertEqual(src._initial, dst._initial)
                    src.advance(6)
                    self.assertFalse(src.error)
                    self.unchanged_on_error(branch.freeze(src), dst, "周期")

    def test_direct_restore_also_checks_builtin_periods(self):
        seats = [dict(ai="builtin"), dict(ai="builtin")]
        src, dst = self.make(seats=seats), self.make(seats=seats)
        dst.s.periods[2] += 1
        self.unchanged_on_error(branch.freeze(src), dst, "周期")

    def test_opening_population_or_stock_cannot_be_overwritten(self):
        src = self.make()
        src.advance(6)
        point = branch.freeze(src)
        for change in (dict(cap=200), dict(stock=[201, 200, 100, 150])):
            with self.subTest(change=change):
                dst = self.make(**change)
                self.assertNotEqual(src._initial, dst._initial)
                self.unchanged_on_error(point, dst, "开局")

    def test_identical_world_cannot_rebind_the_second_seats_program(self):
        src, dst = self.make(), self.make(second=43)
        self.assertEqual(src._initial, dst._initial)
        self.assertNotEqual(branch.bindings(src)["scripts"]["2"], branch.bindings(dst)["scripts"]["2"])
        src.advance(6)
        self.unchanged_on_error(branch.freeze(src), dst)

    def test_clock_speed_and_map_order_do_not_change_the_simulation_period(self):
        src, dst = self.make(), self.make()
        src.advance(6)
        dst.s.periods = dict(reversed(list(dst.s.periods.items())))
        dst.set_speed(8)
        point = branch.freeze(src)
        self.assertIs(branch.restore(point, dst), dst)
        self.assertEqual(dst.speed, 8)
        self.assertEqual(branch.freeze(dst), point)
        for game in (src, dst):
            game.advance(10)
            self.assertFalse(game.error)
        self.assertEqual(branch.freeze(dst), branch.freeze(src))

    def test_failed_reencoding_leaves_the_target_untouched(self):
        src, dst = self.make(), self.make()
        src.advance(6)
        load = branch.graph.load

        def changed(*args, **kwargs):
            state = load(*args, **kwargs)
            state["decisions"][1] += 1
            return state

        with patch.object(branch.graph, "load", changed):
            self.unchanged_on_error(branch.freeze(src), dst, "还原")

    def test_a_changed_symbol_or_catalog_is_seen_on_the_next_capture(self):
        for name in ("symbols", "catalog"):
            with self.subTest(name=name):
                src, dst = self.make(), self.make()
                before = branch.freeze(src)
                controller = src.s.controllers[2]
                if name == "symbols":
                    controller.machine.resolved["changed-on-fork"] = "17"
                else:
                    controller.catalog.constants["changed-on-fork"] = 17
                after = branch.freeze(src)
                self.assertNotEqual(before.state, after.state)
                self.unchanged_on_error(after, dst)

    def test_worker_prefix_reuse_rejects_another_binding_and_corrupt_bytes(self):
        from os import environ
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from sim.tests.worker_boundary import at_prefix

        baseline = self.make()
        baseline.advance(4)
        self.assertFalse(baseline.error)
        expected = baseline.world.checksum()
        with TemporaryDirectory() as tmp, patch.dict(environ, AOE2_WORKER_POINTS=tmp):
            source = self.make()
            at_prefix(source, "C", 4, expected)
            fresh = self.make()
            with patch.object(fresh, "advance", side_effect=AssertionError("reran prefix")):
                at_prefix(fresh, "C", 4, expected)
            self.assertEqual(branch.freeze(fresh), branch.freeze(source))
            checkpoint = Path(tmp, "seed10-C-4.point")
            original = checkpoint.read_bytes()
            Path(tmp, "seed10-B-4.point").write_bytes(original)
            for dst, arm in ((self.make(second=43), "C"), (self.make(), "B")):
                before = branch.freeze(dst)
                with self.assertRaisesRegex(ReplayError, "binding"):
                    at_prefix(dst, arm, 4, expected)
                self.assertEqual(branch.freeze(dst), before)
            self.assertEqual(checkpoint.read_bytes(), original)
            checkpoint.write_bytes(original[:-1])
            dst = self.make()
            with self.assertRaisesRegex(ReplayError, "contents"):
                at_prefix(dst, "C", 4, expected)
            self.assertEqual(dst.world.tick, 0)
            self.assertEqual(checkpoint.read_bytes(), original[:-1])
