"""Offline fire-cadence assessment and rational fire-deadline schedules.

Pure standard-library utility with no game or simulator imports. Recorded
``nominal_impacts`` are scheduled projectile expiry ticks from ``fire`` events,
never confirmed hits.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from fractions import Fraction
from math import ceil, isfinite


def _int(value, name: str, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum:
        raise ValueError(f"{name} must be an int >= {minimum}, got {value!r}")
    return value


def _positive_rational(value, name: str) -> Fraction:
    if isinstance(value, Fraction):
        frac = value
    elif type(value) is int:
        frac = Fraction(value)
    elif type(value) is float and isfinite(value):
        frac = Fraction(str(value))
    else:
        raise ValueError(f"{name} must be a finite positive number, got {value!r}")
    if frac <= 0:
        raise ValueError(f"{name} must be positive, got {value!r}")
    return frac


def deadlines(first_tick: int, reload_s: float, hz: int, count: int) -> tuple[int, ...]:
    """Ideal continuous-fire schedule using exact rationals, at most once per tick."""
    start, rate, total = _int(first_tick, "first_tick"), _int(hz, "hz", 1), _int(count, "count")
    step = max(Fraction(1), _positive_rational(reload_s, "reload_s") * rate)
    return tuple(start + ceil(i * step) for i in range(total))


def _flight_and_impact(ev: Mapping, tick: int) -> tuple[int, int]:
    raw_impact, raw_flight = ev.get("impact"), ev.get("flight_ticks")
    impact = None if raw_impact is None else _int(raw_impact, "impact")
    flight = None if raw_flight is None else _int(raw_flight, "flight_ticks")
    if impact is not None and impact < tick:
        raise ValueError(f"impact {impact} precedes fire tick {tick}")
    if impact is not None and flight is not None:
        if impact != tick + flight:
            raise ValueError(f"contradictory fire timing: tick={tick}, flight_ticks={flight}, impact={impact}")
        return flight, impact
    if impact is not None:
        return impact - tick, impact
    if flight is not None:
        return flight, tick + flight
    return 0, tick


def _shooter_id(actor):
    if actor is None or actor == "" or isinstance(actor, (bool, float)):
        raise ValueError(f"invalid shooter id {actor!r}")
    try:
        hash(actor)
    except TypeError as exc:
        raise ValueError(f"invalid shooter id {actor!r}") from exc
    return actor


def assess(events: Iterable[Mapping], hz: int) -> dict:
    """Measure per-shooter fire cadence and flight distributions from an event stream."""
    rate = _int(hz, "hz", 1)
    if isinstance(events, (str, bytes, Mapping)) or not isinstance(events, Iterable):
        raise ValueError("events must be an iterable of event mappings")

    last_tick: int | None = None
    total_fires = total_shots = 0
    all_flights: Counter[int] = Counter()
    buckets: dict = {}

    for ev in events:
        if not isinstance(ev, Mapping):
            raise ValueError(f"event must be a mapping, got {type(ev).__name__}")
        is_fire = ev.get("event") == "fire"
        raw_tick = ev.get("tick")
        if is_fire or raw_tick is not None:
            tick = _int(raw_tick, "tick")
            if last_tick is not None and tick < last_tick:
                raise ValueError(f"out-of-order event tick {tick} after {last_tick}")
            last_tick = tick
        if not is_fire:
            continue

        actor = _shooter_id(ev.get("actor"))
        shots = _int(ev["shots"], "shots", 1) if "shots" in ev else 1
        flight, impact = _flight_and_impact(ev, tick)
        bucket = buckets.setdefault(actor, {"ticks": [], "impacts": [], "flights": Counter(), "shots": 0})
        bucket["ticks"].append(tick)
        bucket["impacts"].append(impact)
        bucket["flights"][flight] += shots
        bucket["shots"] += shots
        all_flights[flight] += shots
        total_fires += 1
        total_shots += shots

    shooters = {}
    for actor, data in buckets.items():
        ticks = tuple(data["ticks"])
        intervals = tuple(b - a for a, b in zip(ticks, ticks[1:]))
        shooters[actor] = {
            "fires": len(ticks), "shots": data["shots"], "first_tick": ticks[0],
            "first_s": ticks[0] / rate, "fire_ticks": ticks, "intervals": intervals,
            "intervals_s": tuple(gap / rate for gap in intervals),
            "flight_ticks": dict(sorted(data["flights"].items())),
            "nominal_impacts": tuple(data["impacts"]),
        }
    return {"hz": rate, "fires": total_fires, "shots": total_shots,
            "flight_ticks": dict(sorted(all_flights.items())), "shooters": shooters}
