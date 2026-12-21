"""Optional fractional-tick attack cadence: exact reload/windup accumulation.

``AttackClock.fired(w, u, spec)`` is called once by the caller right after each
shot. It writes absolute ``u.ready`` and ``u.windup`` (earliest next ticks)
from an ideal timeline kept in exact ``Fraction`` ticks, so the long-run rate
follows ``max(reload, windup)`` instead of drifting from per-shot rounding.
A shot later than its expected tick restarts the timeline at the actual tick
(no catch-up volleys). Every effective interval is at least one tick. Nothing
else on the unit or world is read or changed; no randomness is used.
"""
from __future__ import annotations

from collections.abc import Mapping
from fractions import Fraction
from math import ceil


def _seconds(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float, Fraction)):
        raise TypeError(f"{name} must be a number, got {type(value).__name__}")
    try:
        exact = Fraction(str(value))
    except ValueError:
        raise ValueError(f"{name} must be finite, got {value!r}") from None
    if exact < 0:
        raise ValueError(f"{name} must be non-negative, got {value!r}")
    return exact


class AttackClock:
    """Per-unit ideal firing timeline; state is plain data and deep-copyable."""

    def __init__(self, settings):
        if not isinstance(settings, Mapping):
            raise TypeError("attack clock settings must be a mapping")
        if settings:
            raise ValueError(f"unknown attack clock settings: {sorted(map(str, settings))}")
        # uid -> [anchor ticks (Fraction), period ticks (Fraction), next tick, hz]
        self._units = {}

    def fired(self, w, u, spec):
        hz, tick = w.hz, w.tick
        if isinstance(hz, bool) or not isinstance(hz, int) or hz < 1:
            raise ValueError(f"hz must be a positive integer, got {hz!r}")
        if isinstance(tick, bool) or not isinstance(tick, int) or tick < 0:
            raise ValueError(f"tick must be a non-negative integer, got {tick!r}")
        reload = _seconds(spec.reload, "reload") * hz
        windup = _seconds(spec.windup, "windup") * hz
        anchor = Fraction(tick)
        prior = self._units.get(u.id)
        if prior is not None and prior[3] == hz and prior[2] == tick:
            ideal = prior[0] + prior[1]
            # Keep the fractional remainder only when this tick realises the
            # ideal moment; a one-shot-per-tick clamp restarts at the tick.
            if ceil(ideal) == tick:
                anchor = ideal
        ready = max(ceil(anchor + reload), tick + 1)
        aimed = ceil(anchor + windup)
        self._units[u.id] = [anchor, max(reload, windup), max(ready, aimed), hz]
        u.ready, u.windup = ready, aimed

    def remove(self, uid):
        self._units.pop(uid, None)

    def state(self):
        rows = sorted(self._units.items(), key=lambda kv: (type(kv[0]).__name__, kv[0]))
        return [[uid, str(a), str(p), nxt, hz] for uid, (a, p, nxt, hz) in rows]
