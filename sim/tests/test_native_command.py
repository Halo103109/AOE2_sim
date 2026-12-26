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
from sim.native.command import CommandAPI, PartialBatch, current, use_commands

LIBRARY = os.environ.get("SIM_NATIVE_LIBRARY", "")
FAKE_LIBRARY = os.path.abspath("lib.so")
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
            with self.assertRaisesRegex(KeyError, "stop"), use_commands(FAKE_LIBRARY) as api:
                self.assertIs(current(), api)
                raise KeyError("stop")
        self.assertIsNone(current())

    def test_library_without_commands_or_with_another_version_is_refused(self):
        for lib, message in ((library(commands=None), "no aoes_command_version"),
                             (library(commands=2), "unsupported"), (library(crate=2), "unsupported")):
            with self.subTest(message=message), loaded(lib):
                with self.assertRaisesRegex(RuntimeError, message), use_commands(FAKE_LIBRARY):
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
            with self.subTest(name), loaded(library(**functions)), use_commands(FAKE_LIBRARY) as api:
                with self.assertRaisesRegex(RuntimeError, f"aoes_command_{name} failed"):
                    self.world.issue(self.batch)
                self.assertEqual(api.calls[name], 1)
                self.assertEqual(api.report()["python"], {})
                self.assertEqual((self.world.checksum(), len(self.world.events)), (before, events))

    def test_a_failure_after_a_settled_run_says_so_and_is_not_a_retry(self):
        """A stand-in library that fails on its second ``execute``. No real build did this:
        the test fixes what the adapter reports, not how Rust behaves."""
        order = self.world.players[1]
        fail = iter((False, True))

        def schedule(requests, nq, seats, ns, handles, nh, settings, out, no):
            n = no // 4
            for i in range(n):
                out[i], out[n + i], out[2 * n + i], out[3 * n + i] = i, requests[5 * i + 3], 0, i
            return 1

        def execute(*args):
            if next(fail):
                return -1
            out, ledger = args[-4], args[-2]
            out[0], out[1] = 0, command.ACTIONS.index("enqueue")
            rows = [v for p in self.world.players.values() for v in (p.reserved, *p.stock)]
            rows[0] += 1
            rows[1] -= 50
            for i, v in enumerate(rows):
                ledger[i] = v
            return 1

        train = Order(self.names["tc"], "train", item="villager")
        outside = Order(self.names["v1"], "unload", point=(8.5, 8.5))   # Python's, so it splits the runs
        guard = Order(self.names["v2"], "guard")
        stock, saved = order.stock[0], self.world.snapshot()
        with loaded(library(schedule=schedule, execute=execute)), use_commands(FAKE_LIBRARY) as api:
            with self.assertRaisesRegex(PartialBatch, "2 orders of this batch are already settled, 1 are not") as caught:
                self.world.issue({1: [train, outside, guard]})
        error = caught.exception
        self.assertIsInstance(error, RuntimeError)
        self.assertRegex(str(error.__cause__), "aoes_command_execute failed")
        self.assertEqual([row[:2] for row in error.settled], [(1, train), (1, outside)])
        self.assertEqual((error.settled[0][2], bool(error.settled[1][2])), ("", True))
        self.assertEqual(error.unsettled, ((1, guard),))
        self.assertEqual(api.calls, {"schedule": 1, "execute": 2})
        # The first run was really paid and queued: issuing the batch again would pay twice.
        self.assertEqual((order.stock[0], order.reserved), (stock - 50, 1))
        self.assertEqual(len(self.world.units[self.names["tc"]].queue), 1)
        # The snapshot taken before the batch is the way back, on either engine.
        receipts = saved.issue({1: [train, outside, guard]})
        self.assertEqual([bool(r[2]) for r in receipts], [False, True, False])
        self.assertEqual((saved.players[1].stock[0], saved.players[1].reserved), (stock - 50, 1))

    def test_a_malformed_answer_is_refused_before_the_first_write(self):
        """Stand-ins again: positions and verdicts that no real build returns."""
        def schedule(requests, nq, seats, ns, handles, nh, settings, out, no):
            for i in range(no):
                out[i] = 0
            return 1

        def missing(requests, nq, seats, ns, handles, nh, settings, out, no):
            out[0], out[3] = 7, 0
            return 1

        def verdict(*args):
            args[-4][0] = 99
            return 1

        before = self.world.checksum()
        for functions, message in (({"schedule": missing}, "incomplete order"),
                                   ({"schedule": schedule, "execute": verdict}, "unknown verdict")):
            with self.subTest(message), loaded(library(**functions)), use_commands(FAKE_LIBRARY):
                with self.assertRaisesRegex(RuntimeError, message) as caught:
                    self.world.issue(self.batch)
                self.assertNotIsInstance(caught.exception, PartialBatch)
                self.assertEqual(self.world.checksum(), before)

    def test_a_subclass_with_its_own_command_path_keeps_it(self):
        class Custom(World):
            def _install(self, owner, order):
                return "custom"

        self.world.__class__ = Custom
        with loaded(library()), use_commands(FAKE_LIBRARY) as api:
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

    def test_standing_orders_that_no_array_can_hold_are_left_to_python(self):
        """Issue 72: idle(item=[]) is legal and stays in the world. The next order must not fail."""
        for item in ([], {}, ["x"], None, 3):
            with self.subTest(item=item):
                (plain, n), (native, _) = command_check.legal_world(), command_check.legal_world()
                batches = [{1: [Order(n["v1"], "idle", item=item)]},
                           {1: [Order(n["v1"], "guard"), Order(n["tc"], "train", item="villager")]},
                           {1: [Order(n["v1"], "guard")]}]
                with use_commands(LIBRARY) as api:
                    for i, batch in enumerate(batches):
                        self.assertEqual(native.issue(batch), plain._issue(batch))
                        self.assertEqual(native.units[n["v1"]].order, plain.units[n["v1"]].order)
                        self.assertEqual((native.checksum(), native.events), (plain.checksum(), plain.events))
                        if i == 1:
                            # Only the guard is Python's. The training order still ran in Rust.
                            self.assertEqual(api.calls, {"schedule": 1, "execute": 1})
                report = api.report()
                self.assertEqual(report["python"], {"type": {"idle": {"accepted": 1}},
                                                    "order": {"guard": {"accepted": 1}}})
                self.assertEqual(report["native"], {"guard": {"accepted": 1}, "train": {"accepted": 1}})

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
