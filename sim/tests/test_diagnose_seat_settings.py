"""A matching final frame alone cannot verify an unexercised seat policy."""
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from sim.per import host_restart, host_snapshot
from sim.per.host_controller import SHARES
from sim.per.host_match import Package, Schedule, ScriptMatch
from sim.per.sources import MappingSource
from sim.session import ReplayError
from sim.studio import branch, diagnose as dx
from sim.studio.battle import Battle
from sim.studio.packages import LocalAI
from sim.studio.scenes import build, wildlife_book
from sim.tests import studio_standin as standin


FLAG = "script_board_after_arrival"
WORKERS = ("script_building_repair", "script_local_deposit")


def package(gather):
    code = b"(defrule (true) => (disable-self))"
    return LocalAI("test", MappingSource({"match.per": code}), "match.per", approximate=True, gather=gather)


class VerificationSeats(TestCase):
    def setUp(self):
        self.enterContext(standin.pinned())
        self.profile = standin.profiles()["match"]
        self.cfg = dict(mode="match", seed=771, seats=[dict(ai="a"), dict(ai="b")])

    def opening(self, first=True, second=False):
        scripts = {"a": package(first), "b": package(second)}
        battle = Battle(build(self.cfg, self.profile, scripts=scripts))
        book = wildlife_book(False, self.profile)
        return battle, scripts, book

    def test_headless_verifies_the_actual_policy_of_each_seat(self):
        for flags in ((True, True), (True, False), (False, True), (False, False)):
            with self.subTest(flags=flags):
                battle, scripts, book = self.opening(*flags)
                before = deepcopy(book)
                seen = []

                def inspect(match, ticks):
                    seen.append(tuple(match._policy(k).ai.support.book.get(FLAG, False) for k in (1, 2)))

                with patch.object(ScriptMatch, "run", inspect):
                    dx.headless(battle, 4, scripts, book)
                self.assertEqual(before, book)
                self.assertEqual(seen, [flags])

    def test_worker_settings_are_opt_in_and_the_headless_run_gets_the_exact_combination(self):
        for first in (False, True):
            for second in (False, True):
                scripts = {"a": replace(package(True), script_building_repair=first),
                           "b": replace(package(True), script_local_deposit=second)}
                battle = Battle(build(self.cfg, self.profile, scripts=scripts))
                keys = ("script_building_repair", "script_local_deposit")
                seen = []

                def inspect(match, ticks):
                    for k in (1, 2):
                        ai = match._policy(k).ai
                        identity = match._identity["scripts"][str(k)]
                        row = tuple(ai.support.book.get(name, False) for name in keys)
                        self.assertEqual(row, tuple(identity.get(name, False) for name in keys))
                        seen.append(row)

                with self.subTest(a=first, b=second), patch.object(ScriptMatch, "run", inspect):
                    dx.headless(battle, 4, scripts, self.profile.options)
                    self.assertEqual(seen, [(first, False), (False, second)])
                    self.assertTrue(all(k not in self.profile.options for k in keys))

    def test_studio_rejects_shared_worker_flags_on_strict_and_shares_seats(self):
        for flag in WORKERS:
            with self.subTest(flag=flag), patch.dict(standin.BOOK, {flag: True}), standin.pinned():
                for second in (package(False), replace(package(False), approximate=False)):
                    scripts = {"a": package(True), "b": second}
                    with self.assertRaisesRegex(ValueError, flag):
                        build(self.cfg, self.profile, scripts=scripts)
                battle, scripts, book = self.opening(True, True)
                self.assertTrue(all(row[flag] for row in battle.s.scripts.values()))
                dx.headless(battle, 2, scripts, book)

    def test_worker_book_path_and_explicit_false_have_the_same_precedence_as_a_dict(self):
        battle, _, book = self.opening()
        args = battle.s.configuration, 1, "standard", self.profile.rules
        with TemporaryDirectory() as folder:
            path = Path(folder) / "opening.json"
            for flag in WORKERS:
                with self.subTest(flag=flag):
                    path.write_text(json.dumps({**book, flag: True}), encoding="utf8")
                    with self.assertRaisesRegex(ValueError, flag):
                        package(False).bind(*args, book=path)
                    disabled = {**book, flag: False}
                    path.write_text(json.dumps(disabled), encoding="utf8")
                    enabled = replace(package(True), **{flag: True})
                    for source in (disabled, path):
                        ai, _, row = enabled.bind(*args, book=source)
                        self.assertIs(ai.support.book[flag], False)
                        self.assertNotIn(flag, row)
                    self.assertEqual(disabled, {**book, flag: False})

    def test_headless_rejects_a_shared_flag_before_running_a_mixed_pair(self):
        battle, scripts, book = self.opening()
        for flag in WORKERS:
            with self.subTest(flag=flag), patch.object(ScriptMatch, "run") as run:
                with self.assertRaisesRegex(ValueError, flag):
                    dx.headless(battle, 2, scripts, {**book, flag: True})
                run.assert_not_called()

    def test_studio_checks_the_decoded_worker_policy_before_replacing_the_target(self):
        unpack = branch.graph.load

        def invalid(*args, **kwargs):
            state = unpack(*args, **kwargs)
            state["controllers"][2].shares_only = True
            return state

        for flag in WORKERS:
            with self.subTest(flag=flag):
                scripts = {"a": package(False), "b": replace(package(True), **{flag: True})}
                battle = Battle(build(self.cfg, self.profile, scripts=scripts))
                point = branch.freeze(battle)
                with patch.object(branch.graph, "load", invalid), self.assertRaisesRegex(ReplayError, flag):
                    branch.restore(point, battle)
                self.assertEqual(branch.freeze(battle), point)

    def test_policy_drift_is_detected_before_the_first_headless_scan(self):
        battle, scripts, book = self.opening()
        battle.s.controllers[2].batch_misses = False
        with patch.object(ScriptMatch, "run") as run:
            with self.assertRaisesRegex(ValueError, "席位 2"):
                dx.headless(battle, 4, scripts, book)
            run.assert_not_called()

    def test_a_different_second_script_cannot_verify_the_same_idle_opening(self):
        battle, scripts, book = self.opening()
        source = MappingSource({"match.per": b"(defrule (false) => (disable-self))"})
        scripts["b"] = LocalAI("test", source, "match.per", approximate=True, gather=False)
        with patch.object(ScriptMatch, "run") as run:
            with self.assertRaisesRegex(ValueError, "席位 2"):
                dx.headless(battle, 4, scripts, book)
            run.assert_not_called()

    def test_explicit_opening_policy_is_kept_for_both_seats(self):
        for value in (True, False):
            with self.subTest(enabled=value), patch.dict(standin.BOOK, {FLAG: value}), standin.pinned():
                battle, scripts, book = self.opening()
                self.assertEqual([ai.support.book[FLAG] for ai in battle.s.controllers.values()], [value, value])
                dx.headless(battle, 4, scripts, book)
                self.assertIs(book[FLAG], value)

    def test_an_explicit_per_seat_opt_out_matches_the_legacy_default(self):
        battle, scripts, book = self.opening()
        battle.s.controllers[1].support.book[FLAG] = False
        self.assertNotIn(FLAG, book)
        dx.headless(battle, 4, scripts, book)

    def test_a_different_shared_book_cannot_silently_override_the_seats(self):
        battle, scripts, book = self.opening()
        with patch.object(ScriptMatch, "run") as run:
            with self.assertRaises(ValueError):
                dx.headless(battle, 4, scripts, {**book, FLAG: True})
            run.assert_not_called()


class HeadlessPolicy(TestCase):
    def setUp(self):
        self.enterContext(standin.pinned())
        self.profile = standin.profiles()["match"]
        script = package(True)
        battle = Battle(build(dict(mode="match", seed=771, seats=[dict(ai="a"), dict(ai="a")]),
                              self.profile, scripts={"a": script}))
        self.config = battle.s.configuration
        self.catalog = battle.s.controllers[1].catalog
        self.packages = {k: Package(script.source, script.entry) for k in (1, 2)}
        self.schedule = Schedule(allow_approximate=True, auto_gather=True)

    def make(self, **overrides):
        options = dict(catalog=self.catalog, book=self.profile.options, schedule=self.schedule)
        return ScriptMatch(self.config, self.packages, **{**options, **overrides})

    def test_default_identity_is_stable_and_each_changed_seat_is_bound(self):
        default = self.make()
        self.assertEqual(default._identity, self.make(board_after_arrival=())._identity)
        self.assertNotIn(FLAG, default._identity["scripts"]["1"])
        first, second = (self.make(board_after_arrival=(k,)) for k in (1, 2))
        self.assertEqual(len({m._input_digest for m in (default, first, second)}), 3)
        self.assertEqual(first._game.checksum, second._game.checksum)
        self.assertNotIn(FLAG, self.profile.options)
        first.run(4)
        for codec in (host_restart, host_snapshot):
            with self.subTest(codec=codec.__name__):
                data = codec.dumps(first)
                for target in (default, second):
                    with self.assertRaises(ReplayError):
                        codec.loads(target, data)
                restored = codec.loads(self.make(board_after_arrival=(1,)), data)
                self.assertEqual(first._game.checksum, restored._game.checksum)
                self.assertTrue(restored._policy(1).ai.support.book[FLAG])
                self.assertNotIn(FLAG, restored._policy(2).ai.support.book)

    def test_worker_flags_are_bound_and_mismatched_restores_leave_the_template_alone(self):
        for name in ("building_repair", "local_deposit"):
            with self.subTest(flag=name):
                source = self.make(**{name: (1,)})
                target = self.make(**{name: (2,)})
                unchanged = host_snapshot.dumps(target)
                self.assertNotEqual(source._input_digest, target._input_digest)
                source.run(4)
                for codec in (host_restart, host_snapshot):
                    data = codec.dumps(source)
                    with self.assertRaises(ReplayError):
                        codec.loads(target, data)
                    self.assertEqual(host_snapshot.dumps(target), unchanged)
                    same = codec.loads(self.make(**{name: (1,)}), data)
                    self.assertEqual(source._game.checksum, same._game.checksum)
                with self.assertRaises(ValueError):
                    self.make(schedule=Schedule(), **{name: (1,)})
                with self.assertRaises(ValueError):
                    self.make(book={**self.profile.options, "script_" + name: False}, **{name: (1,)})
                for value in (1, "false", None):
                    with self.assertRaises(ValueError):
                        replace(package(True), **{"script_" + name: value})
                with self.assertRaises(ValueError):
                    replace(package(False), **{"script_" + name: True})

    def test_shared_worker_flags_require_full_assistance_for_every_scripted_seat(self):
        for flag in WORKERS:
            name = flag.removeprefix("script_")
            book = {**self.profile.options, flag: True}
            for bad in (Schedule(), Schedule(auto_gather=True), Schedule(allow_approximate=True),
                        replace(self.schedule, auto_gather=SHARES)):
                with self.subTest(flag=flag, schedule=bad):
                    with self.assertRaisesRegex(ValueError, flag):
                        self.make(book=book, schedule=bad)
                    with self.assertRaisesRegex(ValueError, flag):
                        self.make(book=book, schedules={2: bad}, **{name: (2,)})
            with self.subTest(flag=flag):
                both = self.make(book=book)
                self.assertEqual(both._input_digest, self.make(book=book, **{name: (1,)})._input_digest)
                self.assertTrue(all(both._policy(i).ai.support.book[flag] for i in (1, 2)))
                mixed = self.make(schedules={1: Schedule()}, **{name: (2,)})
                self.assertNotIn(flag, mixed._policy(1).ai.support.book)
                self.assertIs(mixed._policy(2).ai.support.book[flag], True)
                off = self.make(book={**book, flag: False}, schedule=Schedule())
                self.assertIs(off._policy(2).ai.support.book[flag], False)
                for value in (1, None, "false"):
                    with self.assertRaisesRegex(ValueError, flag):
                        self.make(book={**book, flag: value})

    def test_worker_restart_and_snapshot_reject_drift_before_replay(self):
        for flag in WORKERS:
            match = self.make(**{flag.removeprefix("script_"): (2,)})
            policy = match._policy(2)
            saved = {codec: codec.dumps(match) for codec in (host_snapshot, host_restart)}
            for obj, key, bad in ((policy, "schedule", replace(self.schedule, auto_gather=SHARES)),
                                  (policy.ai, "shares_only", True), (policy.ai, "allow_approximate", False)):
                with self.subTest(flag=flag, field=key), patch.object(obj, key, bad):
                    for codec, raw in saved.items():
                        with self.assertRaisesRegex(ValueError, flag):
                            codec.dumps(match)
                        with patch.object(ScriptMatch, "fork") as fork, self.assertRaisesRegex(ReplayError, flag):
                            codec.loads(match, raw)
                        fork.assert_not_called()
            self.assertEqual(host_snapshot.dumps(match), saved[host_snapshot])

    def test_decoded_worker_flags_must_be_booleans_even_when_truthy(self):
        unpack = host_snapshot.graph.load

        def invalid(*args, **kwargs):
            state = unpack(*args, **kwargs)
            state["policies"][2].ai.support.book[flag] = 1
            return state

        for flag in WORKERS:
            with self.subTest(flag=flag):
                match = self.make(**{flag.removeprefix("script_"): (2,)})
                raw = host_snapshot.dumps(match)
                with patch.object(host_snapshot.graph, "load", invalid), self.assertRaisesRegex(ReplayError, flag):
                    host_snapshot.loads(match, raw)
                self.assertEqual(host_snapshot.dumps(match), raw)

    def test_rejects_invalid_seats_and_policy_conflicts(self):
        for changes in (dict(board_after_arrival=(3,)), dict(board_after_arrival=(1, 1)),
                        dict(board_after_arrival=(1,), schedule=Schedule()),
                        dict(board_after_arrival=(1,), schedule=replace(self.schedule, auto_gather="shares")),
                        dict(board_after_arrival=(2,), book={**self.profile.options, FLAG: False})):
            with self.subTest(changes=list(changes)):
                with self.assertRaises(ValueError):
                    self.make(**changes)
        enabled = {**self.profile.options, FLAG: True}
        self.assertEqual(self.make(book=enabled)._identity,
                         self.make(book=enabled, board_after_arrival=(1,))._identity)
