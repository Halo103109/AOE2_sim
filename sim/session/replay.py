"""Reconstruct game state and built-in controller memory from a checked command stream."""
from __future__ import annotations

from .codec import ReplayError, encode, keys, require, unwrap
from .orders import seat_list
from ..rules import integer


def _owners(raw, seats):
    require(type(raw) is list and list(seat_list(raw, seats)) == raw,
            "external seats must be sorted, unique and available")
    return tuple(raw)


def _compare(actual, expected, where):
    if encode(actual) == encode(expected):
        return
    if type(actual) is dict and type(expected) is dict and set(actual) == set(expected):
        for key in actual:
            _compare(actual[key], expected[key], f"{where}.{key}")
    raise ReplayError(f"replay mismatch at {where}")


def reconstruct(cls, envelope, limits, *, expected=None, at=None, policies=None,
                factories=None, capture=None):
    """Recompute native policy decisions. Never call external plugins while loading."""
    where = "header"
    try:
        body = unwrap(envelope, expected)
        log = body["frames"]
        require(type(log) is list and len(log) <= limits.frames, "too many or invalid frames")
        cursor = len(log) if at is None else integer(at)
        require(cursor <= len(log), "invalid replay cursor")
        live = cls._start(body["start"], factories, limits)
        _compare(live._initial, body["initial"], "initial")
        final = _owners(body["external"], live.seats)
        if capture is not None:
            seat, frames = capture
            frames.append(live.frame(seat))
        selected = None
        for index, row in enumerate(log):
            where = f"turn {index + 1}"
            keys(row, "ticks", "external", "orders", "receipts", "checkpoint")
            external = _owners(row["external"], live.seats)
            live.control(manual=external)
            if index == cursor:
                selected = live.fork()
            commands = row["orders"]
            require(type(commands) is dict and list(commands) == [str(k) for k in live.active],
                    "expected a command list for every active seat")
            require(all(type(x) is list for x in commands.values()), "invalid command list")
            manual = {k: commands[str(k)] for k in live.required}
            live.step(manual, ticks=integer(row["ticks"], 1))
            _compare(live._log[-1], row, where)
            if capture is not None:
                frames.append(live.frame(seat))
        live.control(manual=final)
        require(live.checksum == envelope["sha256"], "recording does not round-trip")
        result = selected if selected is not None else live
        if policies is not None:
            available = set(result.external)
            seat_list(policies, available)
            result.control(manual=available - set(policies), policies=policies)
        return result
    except (ValueError, TypeError, KeyError, IndexError, AttributeError,
            ArithmeticError, RecursionError, AssertionError) as exc:
        raise ReplayError(f"{where}: {exc}") from exc
