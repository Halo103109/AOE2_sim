"""Optional Rust arithmetic for the resource economy (``aoes_economy_*``, version 1).

Off by default and separate from ``use_native``: callers opt in with
``with use_economy(path) as api:``. The host modules keep every rule, order of events
and piece of state. This adapter only packs one calculation, calls Rust and writes the
result back. ``None`` or ``False`` from a method means that nothing was changed and the
caller must run its own Python path. ``api.fallbacks`` counts each such case by reason.
"""
from __future__ import annotations

from array import array
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
import ctypes
from fractions import Fraction
from functools import wraps
from time import perf_counter_ns

from . import _validate_path

__all__ = ("ECONOMY_VERSION", "EconomyAPI", "current", "use_economy")

ECONOMY_VERSION = 1
UNSUPPORTED = -3
PAY, CREDIT, RECORD, DEBIT = range(4)
EXACT = 1 << 53     # larger integers may lose digits as doubles

_I64 = ctypes.POINTER(ctypes.c_int64)
_F64 = ctypes.POINTER(ctypes.c_double)
_Z, _D, _Q, _U = ctypes.c_size_t, ctypes.c_double, ctypes.c_int64, ctypes.c_uint32
_ROW = (_I64, _Z, _I64, _Z)

_SIGNATURES = {
    "post": (_U, *_ROW),
    "labor": (_D, _D, _I64, _Z),
    "gather": _ROW,
    "clocks": _ROW,
    "raise": (_D, _D, _Q, _F64, _Z),
    "assist": _ROW,
    "refund": _ROW,
    "repair": (*_ROW, _F64, _Z),
    "market": (_U, *_ROW),
    "tribute": (_U, *_ROW),
    "route_value": (_D, _D, _D, _D, _Q, _Q, _I64, _Z),
    "balanced": (_I64, _Z),
}

# What each function may answer. Anything else is a broken library, never a result.
_ONE = frozenset((1,))
_STATUS = dict.fromkeys(_SIGNATURES, _ONE) | {
    "raise": frozenset((1, 2)), "assist": frozenset((0, 1)), "balanced": frozenset((0, 1))}
_PAYMENT = frozenset((0, 1))                    # post: only a payment can be refused
_ALWAYS_FITS = frozenset(("clocks", "balanced"))     # these never leave the exact range

_CURRENT: ContextVar[EconomyAPI | None] = ContextVar("sim_native_economy", default=None)


def current() -> EconomyAPI | None:
    """The economy kernels of this context, or None for the Python engine."""
    return _CURRENT.get()


def _pointer(row):
    return ctypes.pointer(ctypes.c_int64.from_buffer(row))


class EconomyAPI:
    """Bound kernels with call and fallback counters. Holds no world state."""

    __slots__ = ("path", "_fns", "_calls", "_completed", "_fallbacks")

    def __init__(self, path, fns):
        self.path = path
        self._fns = fns
        self._calls = dict.fromkeys(_SIGNATURES, 0)
        self._completed = dict.fromkeys(_SIGNATURES, 0)
        self._fallbacks = Counter()

    @property
    def calls(self) -> dict[str, int]:
        """Rust functions actually entered, by kernel."""
        return dict(self._calls)

    @property
    def completed(self) -> dict[str, int]:
        """Calls that returned an answer, by kernel. The others were left to Python."""
        return dict(self._completed)

    @property
    def fallbacks(self) -> dict[str, int]:
        """Calculations left to Python, by ``kernel:reason``."""
        return dict(self._fallbacks)

    def skip(self, name, reason):
        """Record a branch that has no kernel."""
        self._fallbacks[f"{name}:{reason}"] += 1

    def _call(self, name, *args, accept=None):
        """Status of one foreign call, or None when Rust declined the numeric range.

        ``accept`` narrows or widens the statuses that count as an answer for this call.
        """
        self._calls[name] += 1
        status = self._fns[name](*args)
        if type(status) is int:
            if status in (accept or _STATUS[name]):
                self._completed[name] += 1
                return status
            if status == UNSUPPORTED and name not in _ALWAYS_FITS:
                self.skip(name, "range")
                return None
        raise RuntimeError(f"aoes_economy_{name} failed (status {status!r})")

    def _row(self, name, values):
        """Pack integers without truncation. Larger or other values stay in Python."""
        try:
            return array("q", values)
        except OverflowError:
            self.skip(name, "range")
        except TypeError:
            self.skip(name, "type")
        return None

    def _solve(self, name, values, size, *leading, accept=None):
        """Run an integer kernel. Return (status, outputs), or None to fall back."""
        row = self._row(name, values)
        if row is None:
            return None
        out = array("q", bytes(8 * size))
        status = self._call(name, *leading, _pointer(row), len(row), _pointer(out), size,
                            accept=accept)
        return None if status is None else (status, out)

    # ----- stock and ledger -------------------------------------------------------

    def post(self, p, mode, reason, amount):
        """Move ``amount`` and book it as ``reason``. False: not affordable. None: fall back."""
        line = p.totals.get(reason) or (0, 0, 0, 0)
        if len(amount) != 4 or min(amount) < 0:
            self.skip("post", "amount")
            return None
        solved = self._solve("post", (*p.stock, *line, *amount), 8, mode,
                             accept=_PAYMENT if mode == PAY else _ONE)
        if solved is None:
            return None
        status, out = solved
        if not status:
            return False
        if mode != RECORD:
            p.stock[:] = out[:4]
        p.totals.setdefault(reason, [0, 0, 0, 0])[:] = out[4:]
        return True

    def balanced(self, rows):
        """Double-entry check of one seat, or None to fall back."""
        row = self._row("balanced", rows)
        if row is None:
            return None
        status = self._call("balanced", _pointer(row), len(row))
        return None if status is None else bool(status)

    # ----- harvesting and production ----------------------------------------------

    def labor(self, rate, multiplier):
        """``round(rate * multiplier * 1000000)``, or None to fall back."""
        out = array("q", (0,))
        return None if self._call("labor", rate, multiplier, _pointer(out), 1) is None else out[0]

    def gather(self, p, u, node, index, added, hz, capacity):
        """Accrue ``added`` work and load whole units. False: nothing changed, fall back."""
        line = p.totals.get("collected") or (0, 0, 0, 0)
        solved = self._solve("gather", (added, u.work, hz, capacity, u.cargo, node.amount,
                                        line[index]), 5)
        if solved is None:
            return False
        units, u.work, cargo, amount, collected = solved[1]
        if units:
            u.cargo_kind = node.kind
            u.cargo = cargo
            node.amount = amount
            p.totals.setdefault("collected", [0, 0, 0, 0])[index] = collected
        return True

    def clocks(self, jobs):
        """Count every queue head down by one tick. False: nothing changed, fall back."""
        if not jobs:
            return True
        solved = self._solve("clocks", [job.ticks for job in jobs], len(jobs))
        if solved is None:
            return False
        for job, ticks in zip(jobs, solved[1]):
            job.ticks = ticks
        return True

    # ----- construction and repair ------------------------------------------------

    def raise_hp(self, hp, maximum, ticks):
        """Hit points after one tick of construction, or None to fall back."""
        if maximum > EXACT or ticks > EXACT:
            self.skip("raise", "range")
            return None
        out = ctypes.c_double()
        status = self._call("raise", hp, maximum, ticks, ctypes.byref(out), 1)
        # The host keeps the maximum itself, including its int or float type.
        return None if status is None else maximum if status == 2 else out.value

    def assist(self, remainder, share):
        """(new remainder, whole ticks) for an extra builder, or None to fall back."""
        solved = self._solve("assist", (remainder.numerator, remainder.denominator,
                                        share.numerator, share.denominator), 2)
        return None if solved is None else (Fraction(*solved[1]), solved[0])

    def refund(self, paid, remaining, total, ratio):
        """Whole resources returned for an unfinished site, or None to fall back."""
        solved = self._solve("refund", (*paid, remaining, total, ratio.numerator,
                                        ratio.denominator), 4)
        return None if solved is None else tuple(solved[1])

    def repair(self, ledger, maximum, step, ratio, cost):
        """(finished, exact hp, shown hp, accrued costs, due) of one repair tick, or None."""
        fractions = (ledger.hp_exact, maximum, step, ratio, *ledger.acc)
        row = self._row("repair", [part for f in fractions for part in (f.numerator, f.denominator)]
                        + [*ledger.paid, *cost])
        if row is None:
            return None
        out, shown = array("q", bytes(8 * 15)), ctypes.c_double()
        if self._call("repair", _pointer(row), len(row), _pointer(out), 15,
                      ctypes.byref(shown), 1) is None:
            return None
        return (bool(out[0]), Fraction(out[1], out[2]), shown.value,
                [Fraction(out[i], out[i + 1]) for i in range(3, 11, 2)], tuple(out[11:]))

    # ----- trade ------------------------------------------------------------------

    def market(self, sell, price, step, low, high, fee):
        """(gold, next price) of one deal, or None to fall back."""
        solved = self._solve("market", (price, step, low, high, fee), 2, int(sell))
        return None if solved is None else tuple(solved[1])

    def tribute(self, net_request, amount, stock, rate):
        """(delivered, tax), or None to fall back."""
        solved = self._solve("tribute", (amount, stock, rate), 2, int(net_request))
        return None if solved is None else tuple(solved[1])

    def route_value(self, distance, linear, quadratic, minimum, percent, cap):
        """Gold for one round trip, or None to fall back."""
        limits = self._row("route_value", (percent, cap))
        if limits is None:
            return None
        out = array("q", (0,))
        status = self._call("route_value", distance, linear, quadratic, minimum, *limits,
                            _pointer(out), 1)
        return None if status is None else out[0]


class TimedEconomyAPI(EconomyAPI):
    """The same kernels with a clock around each part of a calculation.

    ``nanoseconds[kernel]`` holds ``pack`` (Python before the foreign call), ``call`` (the
    call itself, with ctypes), ``apply`` (Python after it) and ``declined`` (calculations that
    never reached the library). The clock itself costs time, so compare the parts with each
    other and take whole ticks from an untimed run.
    """

    __slots__ = ("nanoseconds", "_span")

    def __init__(self, path, fns):
        super().__init__(path, {name: self._clocked(fn) for name, fn in fns.items()})
        self.nanoseconds = {name: dict(pack=0, call=0, apply=0, declined=0) for name in _SIGNATURES}
        self._span = None

    def _clocked(self, fn):
        def run(*args):
            start = perf_counter_ns()
            status = fn(*args)
            self._span = start, perf_counter_ns()
            return status
        return run


def _measured(name, method):
    @wraps(method)
    def run(self, *args):
        self._span, start = None, perf_counter_ns()
        try:
            return method(self, *args)
        finally:
            end, row = perf_counter_ns(), self.nanoseconds[name]
            if self._span is None:
                row["declined"] += end - start
            else:
                entered, left = self._span
                row["pack"] += entered - start
                row["call"] += left - entered
                row["apply"] += end - left
    return run


for _name in _SIGNATURES:
    _method = "raise_hp" if _name == "raise" else _name
    setattr(TimedEconomyAPI, _method, _measured(_name, getattr(EconomyAPI, _method)))


def _load(path, timed):
    path = _validate_path(path)
    lib = ctypes.CDLL(path)
    try:
        version_fn = lib.aoes_economy_version
        fns = {name: getattr(lib, f"aoes_economy_{name}") for name in _SIGNATURES}
    except AttributeError as exc:
        raise RuntimeError("this native library has no economy kernels; rebuild sim/native") from exc
    version_fn.argtypes, version_fn.restype = (), ctypes.c_uint32
    version = version_fn()
    if type(version) is not int or version != ECONOMY_VERSION:
        raise RuntimeError(f"unsupported economy kernels: expected {ECONOMY_VERSION}, got {version!r}")
    for name, fn in fns.items():
        fn.argtypes, fn.restype = _SIGNATURES[name], ctypes.c_int32
    return (TimedEconomyAPI if timed else EconomyAPI)(path, fns)


@contextmanager
def use_economy(path, *, timed=False):
    """Use the economy kernels of a trusted local library, given by absolute path.

    ``timed=True`` opens a slower ``TimedEconomyAPI`` for measurements.
    """
    if type(timed) is not bool:
        raise TypeError("timed must be a boolean")
    api = _load(path, timed)
    token = _CURRENT.set(api)
    try:
        yield api
    finally:
        _CURRENT.reset(token)
