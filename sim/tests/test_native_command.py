"""Rust command execution: opt-in loading, code lists, fallbacks and parity.

Parity needs a real library: set SIM_NATIVE_LIBRARY to the absolute path of your own
build. The variable is read here only. The package itself never looks it up.
"""
from array import array
import ctypes
import os
from pathlib import Path
import re
from types import SimpleNamespace
import unittest
from unittest import mock

from sim import Order, World
from sim import command_check
from sim.native import command
from sim.native.command import CommandAPI, current, use_commands

LIBRARY = os.environ.get("SIM_NATIVE_LIBRARY", "")
SOURCE = Path(command.__file__).with_name("src") / "command.rs"


class Function:
    def __init__(self, result):
        self.result = result

    def __call__(self, *args):
        return self.result(*args) if callable(self.result) else self.result


def library(crate=1, commands=1, **functions):
    out = SimpleNamespace(aoes_version=Function(crate), aoes_command_schedule=Function(-1),
                          aoes_command_execute=Function(-1))
    if commands is not None:
        out.aoes_command_version = Function(commands)
    for name, fn in functions.items():
        setattr(out, "aoes_command_" + name, Function(fn))
    return out


def loaded(lib):
    return mock.patch.object(ctypes, "CDLL", return_value=lib)


class LoadingTests(unittest.TestCase):
    def test_python_is_the_default(self):
        self.assertIsNone(current())
        w, n = command_check.legal_world()
        with mock.patch.object(CommandAPI, "issue", side_effect=AssertionError):
            self.assertEqual(w.issue({1: [Order(n["v1"], "guard")]}), ((1, n["v1"], ""),))

    def test_context_restores_the_previous_engine_after_an_error(self):
        with loaded(library()):
            with self.assertRaisesRegex(KeyError, "stop"), use_commands("/lib.so") as api:
                self.assertIs(current(), api)
                raise KeyError("stop")
        self.assertIsNone(current())

    def test_library_without_commands_or_with_another_version_is_refused(self):
        for lib, message in ((library(commands=None), "no aoes_command_version"),
                             (library(commands=2), "unsupported"), (library(crate=2), "unsupported")):
            with self.subTest(message=message), loaded(lib):
                with self.assertRaisesRegex(RuntimeError, message), use_commands("/lib.so"):
                    self.fail("loaded")
                self.assertIsNone(current())

    def test_only_explicit_local_absolute_paths_are_accepted(self):
        for path, error in (("lib.so", ValueError), ("//host/lib.so", ValueError), ("", ValueError),
                            (b"/lib.so", TypeError), (None, TypeError)):
            with self.subTest(path=path), self.assertRaises(error), use_commands(path):
                self.fail("loaded")

    def test_code_lists_match_the_rust_source(self):
        text = SOURCE.read_text(encoding="utf-8")
        for name in ("VERBS", "REASONS", "ACTIONS"):
            body = re.search(rf"pub const {name}: \[&str; \d+\] = \[(.*?)\];", text, re.S).group(1)
            self.assertEqual(tuple(re.findall(r'"([^"]*)"', body)), getattr(command, name), name)
        for prefix in ("FACT", "UNIT"):
            rows = re.findall(rf"^const {prefix}_(\w+): i64 = (?:1 << )?(\d+);", text, re.M)
            for i, (name, shift) in enumerate(rows):
                self.assertEqual(getattr(command, name), 1 << i, name)
                self.assertEqual(int(shift), i or 1, name)
            self.assertEqual(len(rows), {"FACT": 16, "UNIT": 9}[prefix])


class FailureTests(unittest.TestCase):
    def setUp(self):
        self.world, self.names = command_check.legal_world()
        self.batch = {1: [Order(self.names["tc"], "train", item="villager")]}

    def test_a_rust_error_raises_and_changes_nothing(self):
        def schedule(requests, nq, seats, ns, handles, nh, settings, out, no):
            for i in range(no):
                out[i] = 0
            return 1

        before, events = self.world.checksum(), len(self.world.events)
        for functions, name in (({}, "schedule"), ({"schedule": schedule}, "execute")):
            with self.subTest(name), loaded(library(**functions)), use_commands("/lib.so") as api:
                with self.assertRaisesRegex(RuntimeError, f"aoes_command_{name} failed"):
                    self.world.issue(self.batch)
                self.assertEqual(api.calls[name], 1)
                self.assertEqual(api.report()["python"], {})
                self.assertEqual((self.world.checksum(), len(self.world.events)), (before, events))

    def test_a_subclass_with_its_own_command_path_keeps_it(self):
        class Custom(World):
            def _install(self, owner, order):
                return "custom"

        self.world.__class__ = Custom
        with loaded(library()), use_commands("/lib.so") as api:
            self.assertEqual(self.world.issue(self.batch)[0][2], "custom")
        self.assertEqual(api.calls, {"schedule": 0, "execute": 0})
        self.assertEqual(api.report()["python"], {"override": {"train": {"custom": 1}}})

    def test_integers_outside_the_exact_range_are_refused_before_packing(self):
        self.assertEqual(command._integers([command.LIMIT, -command.LIMIT]),
                         array("q", [command.LIMIT, -command.LIMIT]))
        for value, cause in ((command.LIMIT + 1, "range"), (1 << 70, "range"), (1.5, "type")):
            with self.subTest(value), self.assertRaisesRegex(command._Unsupported, cause):
                command._integers([value])

    def test_the_parity_check_notices_a_different_receipt_and_a_different_state(self):
        def make():
            return command_check.legal_world()

        def batches(w, n):
            yield {1: [Order(n["v1"], "guard"), Order(n["tc"], "train", item="villager")]}

        class Wrong:
            def __init__(self, change):
                self.change = change

            def issue(self, w, batch):
                return self.change(w, w._issue(batch))

        def poorer(w, receipts):
            w.players[1].stock[0] -= 1
            return receipts

        command_check.lockstep(Wrong(lambda w, r: r), make, batches)
        with self.assertRaisesRegex(AssertionError, "receipts differ"):
            command_check.lockstep(Wrong(lambda w, r: r[::-1]), make, batches)
        with self.assertRaisesRegex(AssertionError, "state differs"):
            command_check.lockstep(Wrong(poorer), make, batches)

    def test_directed_orders_have_their_documented_reasons_in_python(self):
        for name, (systems, origins) in command_check.VARIANTS.items():
            w, n = command_check.legal_world(systems, origins)
            for i, (batch, expected) in enumerate(command_check.directed(w, n)):
                with self.subTest(variant=name, batch=i):
                    receipts = w.issue(batch)
                    if expected is not None:
                        self.assertEqual([r[2] for r in receipts], expected)
                w.step()
                w.step()


@unittest.skipUnless(LIBRARY, "SIM_NATIVE_LIBRARY is not set")
class ParityTests(unittest.TestCase):
    def test_fixture_worlds(self):
        for name in command_check.VARIANTS:
            with self.subTest(name):
                report = command_check.check(LIBRARY, groups=[name], seeds=1, count=12)["coverage"]
                self.assertGreater(report["calls"]["execute"], 0)

    def test_modules_and_unsupported_input_are_reported_as_python_orders(self):
        python = command_check.check(LIBRARY, groups=["modules"], seeds=1, count=12)["coverage"]["python"]
        self.assertLessEqual({"module", "unload", "point", "range", "type"}, set(python))

    def test_scripts_and_resumed_sessions(self):
        report = command_check.check(LIBRARY, groups=["scripts"], seconds=10)["coverage"]
        self.assertGreater(report["native"]["train"]["accepted"], 0)

    def test_both_native_engines_can_be_active_together(self):
        from sim.native import use_native
        plain, n = command_check.legal_world()
        both, _ = command_check.legal_world()
        batch = {1: [Order(n["v1"], "move", point=(12.5, 6.5)), Order(n["tc"], "train", item="villager")]}
        plain.advance(batch, until=5)
        with use_native(LIBRARY) as kernels, use_commands(LIBRARY) as api:
            both.advance(batch, until=5)
        self.assertEqual(plain.checksum(), both.checksum())
        self.assertEqual(plain.events, both.events)
        self.assertGreater(kernels.calls["visible"], 0)
        self.assertEqual(api.calls, {"schedule": 1, "execute": 1})


if __name__ == "__main__":
    unittest.main()
