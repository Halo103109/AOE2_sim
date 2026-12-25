"""Rust economy kernels: opt-in, traceable fallback, and exact agreement with Python.

The adapter tests need no toolchain. Tests of the real kernels need a library built from
``sim/native`` and run only when ``SIM_NATIVE_LIBRARY`` holds its absolute path.
"""
from __future__ import annotations

from array import array
from collections import Counter
from fractions import Fraction
from math import ceil, floor
import os
from pathlib import Path
from random import Random
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from sim import native
from sim.aid import quote
from sim.economy import _credit, _pay, accelerator
from sim.model import Player, Slot
from sim.native import economy as kernels
from sim.native.economy import EconomyAPI, current, use_economy
from sim.native_economy_check import SCENES, compare
from sim.session import Session

LIBRARY = os.environ.get("AOES_TEST_LIBRARY") or os.environ.get("SIM_NATIVE_LIBRARY", "")
FAKE = os.path.abspath("libaoes_test.so")


def _player(stock=(100, 100, 100, 100)):
    return Player(Slot(1, stock=stock), list(stock), {}, 1)


class AdapterTests(unittest.TestCase):
    def test_python_is_the_default_and_the_sight_and_motion_scope_does_not_change_it(self):
        self.assertIsNone(accelerator())
        with patch.object(native.ctypes, "CDLL", return_value=MagicMock(
                aoes_version=MagicMock(return_value=1))):
            with native.use_native(FAKE) as api:
                self.assertIsNone(accelerator())
                self.assertEqual(set(api.calls), {"visible", "straight", "route", "advance"})

    def test_a_distribution_without_the_native_package_still_loads(self):
        code = ("import sys; sys.modules['sim.native'] = None\n"
                "import sim.exchange, sim.construction, sim.economy as e\n"
                "assert e.accelerator() is None and e.kernels is None")
        subprocess.run([sys.executable, "-c", code], check=True, timeout=60)

    def test_only_a_matching_library_is_accepted(self):
        old = SimpleNamespace(aoes_version=lambda: 1)
        other = MagicMock(aoes_economy_version=MagicMock(return_value=2))
        for library, message in ((old, "no economy kernels"), (other, "expected 1, got 2")):
            with patch.object(kernels.ctypes, "CDLL", return_value=library):
                with self.assertRaisesRegex(RuntimeError, message):
                    with use_economy(FAKE):
                        self.fail("the scope must not open")
            self.assertIsNone(current())
        for path in ("lib.so", "", "//host/lib.so"):
            with self.assertRaises(ValueError):
                with use_economy(path):
                    self.fail("the scope must not open")

    def test_a_declined_range_runs_python_and_is_counted(self):
        api = EconomyAPI(FAKE, {"post": lambda *_: kernels.UNSUPPORTED})
        token = kernels._CURRENT.set(api)
        try:
            p = _player()
            self.assertTrue(_pay(p, (60, 0, 0, 0)))
            self.assertFalse(_pay(p, (60, 0, 0, 0)))
            _credit(p, (1 << 80, 0, 0, 0), "refund")
        finally:
            kernels._CURRENT.reset(token)
        self.assertEqual(p.stock, [40 + (1 << 80), 100, 100, 100])
        self.assertEqual(p.totals, {"spent": [60, 0, 0, 0], "refund": [1 << 80, 0, 0, 0]})
        # The last amount does not fit the buffer, so Rust was never entered for it.
        self.assertEqual((api.calls["post"], api.fallbacks), (2, {"post:range": 3}))

    def test_an_error_status_is_never_hidden(self):
        for status in (-1, 3, None, True):
            api = EconomyAPI(FAKE, {"post": lambda *_, status=status: status})
            p = _player()
            with self.assertRaisesRegex(RuntimeError, "aoes_economy_post failed"):
                api.post(p, kernels.PAY, "spent", (1, 0, 0, 0))
            self.assertEqual((p.stock, p.totals), ([100] * 4, {}))

    def test_clocks_split_each_calculation_and_change_no_answer(self):
        times = iter(range(0, 1000, 10))
        with patch.object(kernels, "perf_counter_ns", lambda: next(times)):
            api = kernels.TimedEconomyAPI(FAKE, {"post": lambda *_: 1, "clocks": lambda *_: 1})
            jobs = [SimpleNamespace(ticks=3)]
            self.assertTrue(api.clocks(jobs))
            self.assertIsNone(api.post(_player(), kernels.PAY, "spent", (1 << 80, 0, 0, 0)))
        self.assertEqual(jobs[0].ticks, 0)     # the stand-in wrote nothing into the output
        self.assertEqual(api.nanoseconds["clocks"], dict(pack=10, call=10, apply=10, declined=0))
        self.assertEqual(api.nanoseconds["post"], dict(pack=0, call=0, apply=0, declined=10))
        self.assertEqual((api.calls["post"], api.calls["clocks"]), (0, 1))
        self.assertFalse(hasattr(EconomyAPI(FAKE, {}), "nanoseconds"))

    def test_each_function_accepts_only_its_own_statuses(self):
        """Stand-ins with a status that belongs to another function. No real build sent one."""
        def bound(**status):
            return EconomyAPI(FAKE, {k: lambda *_, v=v: v for k, v in status.items()})

        self.assertFalse(bound(post=0).post(_player(), kernels.PAY, "spent", (1, 0, 0, 0)))
        unit, node = SimpleNamespace(work=0, cargo=0), SimpleNamespace(amount=5, kind="food")
        site = SimpleNamespace(acc=[Fraction(0)] * 4, paid=[0] * 4, hp_exact=Fraction(1))
        half = Fraction(1, 2)
        for name, statuses, call in (
                ("post", (0, 2), lambda a: a.post(_player(), kernels.CREDIT, "refund", (1, 0, 0, 0))),
                ("post", (0, 2), lambda a: a.post(_player(), kernels.RECORD, "lost", (1, 0, 0, 0))),
                ("post", (2,), lambda a: a.post(_player(), kernels.PAY, "spent", (1, 0, 0, 0))),
                ("labor", (0, 2), lambda a: a.labor(1., 1.)),
                ("gather", (0, 2), lambda a: a.gather(_player(), unit, node, 0, 1, 4, 10)),
                ("clocks", (0, 2, -3), lambda a: a.clocks([SimpleNamespace(ticks=3)])),
                ("raise", (0, 3), lambda a: a.raise_hp(1., 9, 4)),
                ("assist", (2, 3), lambda a: a.assist(half, half)),
                ("refund", (0, 2), lambda a: a.refund((1,) * 4, 1, 2, half)),
                ("repair", (0, 2), lambda a: a.repair(site, Fraction(9), half, half, (1,) * 4)),
                ("market", (0, 2), lambda a: a.market(True, 100, 3, 20, 999, 30)),
                ("tribute", (0, 2), lambda a: a.tribute(True, 5, 5, 30)),
                ("route_value", (0, 2), lambda a: a.route_value(9., 1., 1., 1., 100, 500)),
                ("balanced", (2, -3), lambda a: a.balanced([0] * 44))):
            for status in statuses:
                api = bound(**{name: status})
                with self.subTest(name=name, status=status):
                    with self.assertRaisesRegex(RuntimeError, f"aoes_economy_{name} failed"):
                        call(api)
                    self.assertEqual((api.calls[name], api.completed[name], api.fallbacks), (1, 0, {}))
        self.assertEqual((unit.work, unit.cargo, node.amount), (0, 0, 5))


@unittest.skipUnless(LIBRARY, "set SIM_NATIVE_LIBRARY to a library built from sim/native")
class KernelTests(unittest.TestCase):
    def test_scenes_match_python_and_reach_every_kernel(self):
        calls, events, fallbacks, reasons = Counter(), Counter(), Counter(), set()
        for name in SCENES:
            with self.subTest(scene=name):
                row = compare(LIBRARY, name)
                calls.update(row["calls"])
                events.update(row["events"])
                fallbacks.update(row["fallbacks"])
                for ledger in row["ledger"].values():
                    reasons.update(ledger[1])
        self.assertEqual(set(calls), set(kernels._SIGNATURES))
        self.assertEqual(set(fallbacks), {"gather:yield_conversion", "post:range", "balanced:range"})
        self.assertLessEqual({"build_cancelled", "repair_halted", "repaired", "renewed", "cancelled",
                              "trained", "interrupted", "trade_delivered", "tribute", "depleted"},
                             set(events))
        self.assertLessEqual({"collected", "delivered", "lost", "spent", "refund", "interrupted",
                              "trade_in", "trade_out"}, reasons)

    def test_a_session_changes_engine_and_branches_without_a_trace(self):
        config = dict(terrain="open", limit_s=120)
        plain = Session.match(config, seed=58)
        for _ in range(8):
            plain.step()
        with use_economy(LIBRARY) as api:
            moved = Session.loads(plain.dumps())
            branch = moved.fork()
            for _ in range(8):
                moved.step()
                branch.step()
        for _ in range(8):
            plain.step()
        self.assertGreater(api.calls["gather"], 0)
        self.assertEqual(moved.dumps(), plain.dumps())
        self.assertEqual(branch.dumps(), plain.dumps())
        self.assertEqual(Session.loads(moved.dumps()).checksum, plain.checksum)

    def test_rounding_and_fractions_match_python(self):
        rng = Random(58)
        with use_economy(LIBRARY) as api:
            for _ in range(4000):
                rate = rng.choice((rng.uniform(.001, 3), rng.randrange(1, 64) / 128 / 10 ** 6))
                boost = rng.choice((1., 1.1, rng.uniform(.1, 4)))
                self.assertEqual(api.labor(rate, boost), round(rate * boost * 1000000))

                hp, top, ticks = rng.uniform(.01, 500), rng.randrange(1, 5000), rng.randrange(1, 900)
                got = api.raise_hp(hp, top, ticks)
                want = min(top, hp + (top - 1) / ticks)
                self.assertEqual((got, type(got)), (want, type(want)))

                left, share = (Fraction(rng.randrange(97), 97), Fraction(rng.randrange(1, 64), 64))
                total = left + share
                self.assertEqual(api.assist(left, share), (total - (total >= 1), int(total >= 1)))

                paid = tuple(rng.randrange(1000) for _ in range(4))
                span = rng.randrange(1, 900)
                part, ratio = rng.randrange(1, span + 1), Fraction(rng.randrange(101), 100)
                self.assertEqual(api.refund(paid, part, span, ratio), tuple(
                    min(v, int(Fraction(v * part, span) * ratio)) for v in paid))

                distance, percent = rng.uniform(0, 200), rng.randrange(300)
                raw = .25 * distance + .01 * distance * distance
                self.assertEqual(api.route_value(distance, .25, .01, 10., percent, 500),
                                 0 if distance + 1e-9 < 10. else
                                 min(500, floor(raw * percent / 100 + 1e-9)))

                amount, stock, tax = rng.randrange(1, 2000), rng.randrange(2000), rng.randrange(100)
                self.assertEqual(api.tribute(True, amount, stock, tax), quote(amount, stock, tax))
        self.assertEqual(api.fallbacks, {})

    def test_repairs_match_python_and_leave_large_fractions_to_it(self):
        rng = Random(59)
        with use_economy(LIBRARY) as api:
            for _ in range(300):
                top = Fraction(rng.randrange(20, 5000))
                cost = tuple(rng.randrange(400) for _ in range(4))
                step, ratio = Fraction(rng.randrange(1, 400), 32), Fraction(rng.randrange(1, 5), 4)
                ledger = SimpleNamespace(acc=[Fraction(0)] * 4, paid=[0] * 4,
                                         hp_exact=top * Fraction(rng.randrange(1, 128), 128))
                for _ in range(12):
                    missing = top - ledger.hp_exact
                    done = step >= missing
                    healed = min(step, missing)
                    acc = [a + c * ratio * healed / top for a, c in zip(ledger.acc, cost)]
                    due = tuple(max(0, ceil(a) - b) for a, b in zip(acc, ledger.paid))
                    after = ledger.hp_exact + healed
                    self.assertEqual(api.repair(ledger, top, step, ratio, cost),
                                     (done, after, round(float(after), 6), acc, due))
                    if done:
                        break
                    ledger.acc, ledger.hp_exact = acc, after
                    ledger.paid = [a + b for a, b in zip(ledger.paid, due)]
            self.assertEqual(api.fallbacks, {})
            ledger = SimpleNamespace(acc=[Fraction(1, 10 ** 17)] * 4, paid=[0] * 4, hp_exact=Fraction(1))
            self.assertIsNone(api.repair(ledger, Fraction(97), Fraction(1, 89), Fraction(1, 2), (7,) * 4))
            self.assertEqual(api.fallbacks, {"repair:range": 1})

    def test_a_wrong_output_length_is_an_error_even_for_an_unpaid_bill(self):
        """Issue 72: the real C function used to answer 0 before it looked at the length."""
        poor, rich = (array("q", (stock,) * 4 + (0,) * 4 + (6,) * 4) for stock in (5, 9))
        with use_economy(LIBRARY) as api:
            post = api._fns["post"]
            for row, right in ((poor, 0), (rich, 1)):
                for mode in range(4):
                    for size in (0, 7, 9):
                        out = array("q", (77,) * 9)
                        self.assertEqual(post(mode, kernels._pointer(row), 12, kernels._pointer(out), size), -1)
                        self.assertEqual(set(out), {77}, (mode, size))
                out = array("q", (77,) * 8)
                self.assertEqual(post(kernels.PAY, kernels._pointer(row), 12, kernels._pointer(out), 8), right)
                self.assertEqual(out[0], 3 if right else 77)

    def test_every_buffer_boundary_is_checked_before_anything_changes(self):
        with use_economy(Path(LIBRARY)) as api:
            for value, reason in ((1 << 63, "range"), (1.5, "type")):
                p = _player()
                p.stock[2] = value
                self.assertIsNone(api.post(p, kernels.CREDIT, "refund", (1, 0, 0, 0)))
                self.assertEqual((p.stock[0], p.totals), (100, {}))
                self.assertEqual(api.fallbacks[f"post:{reason}"], 1)
            self.assertIsNone(api.post(_player(), kernels.PAY, "spent", (-1, 0, 0, 0)))
            self.assertEqual(api.calls["post"], 0)


if __name__ == "__main__":
    unittest.main()
