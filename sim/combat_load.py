"""Deterministic multi-seat combat microbenchmark (timing, projectiles, auras, volley)."""
from __future__ import annotations

import argparse
import json
from math import ceil, cos, sin, sqrt, tau
from random import Random
from time import perf_counter
import tracemalloc

from .map import Grid
from .model import Order, Slot
from .world import World

MIN_SEATS = 2
MAX_SEATS = 8
_MOBILE_KINDS = ("archer", "knight", "skirmisher")


def combat_systems() -> dict:
    """Synthetic settings enabling timing, projectiles, auras, and volley together."""
    return {
        "timing": {},
        "projectiles": {
            "default": {"mode": "line", "spread": 0.35, "lead": True, "incidental": 0.5},
            "weapons": {
                "archer": {"mode": "line", "spread": 0.35, "lead": True, "incidental": 0.5},
                "skirmisher": {"mode": "pierce", "spread": 0.4, "extension": 1.5, "incidental": 0.5},
                "tower": {"mode": "ground", "spread": 0.3, "radius": 0.2},
            },
        },
        "auras": {"effects": [
            {"name": "banner", "source": "knight", "targets": ["archer", "skirmisher", "knight"],
             "radius": 5.0, "relation": "own", "stack": "add", "max_sources": 2,
             "speed": 1.05, "reload": 0.92, "attack": 1.0, "regen": 0.5},
            {"name": "watch", "source": "tower", "targets": ["archer", "skirmisher"],
             "radius": 7.0, "relation": "own", "reload": 0.95},
        ]},
        "volley": {"weapons": {"tower": {"base": 2, "every": 2, "max_extra": 2},
                               "archer": {"base": 2, "every": 1, "max_extra": 0}}},
    }


def _check_int(value, name: str, minimum: int, maximum: int | None = None) -> int:
    if type(value) is not int or value < minimum or (maximum is not None and value > maximum):
        bound = f"[{minimum}, {maximum}]" if maximum is not None else f">= {minimum}"
        raise ValueError(f"{name} must be an int {bound}, got {value!r}")
    return value


def _validate(seats: int, seed: int, units_per_seat: int, ticks: int, hz: int,
              measure_memory: bool) -> None:
    _check_int(seats, "seats", MIN_SEATS, MAX_SEATS)
    for name, val, lo in (("seed", seed, 0), ("units_per_seat", units_per_seat, 1),
                          ("ticks", ticks, 0), ("hz", hz, 1)):
        _check_int(val, name, lo)
    if type(measure_memory) is not bool:
        raise ValueError(f"measure_memory must be a bool, got {measure_memory!r}")


def build_world(seats: int = 4, seed: int = 0, units_per_seat: int = 12, ticks: int = 40, *,
                hz: int = 4) -> World:
    """Create a deterministic synthetic multi-seat combat world with all 4 modules active."""
    _validate(seats, seed, units_per_seat, ticks, hz, False)
    ring = max(6.0, 3.0 + ceil(sqrt(units_per_seat)) * 1.4)
    half = ceil(ring) + 5
    size, center = half * 2, (float(half), float(half))
    slots = [Slot(i, age=3, cap=max(200, units_per_seat + 10)) for i in range(1, seats + 1)]
    world = World(Grid.plain(size, size), slots, seed=seed, hz=hz, victory="sandbox",
                  limit_s=max(1.0, (ticks + 2) / hz), trace=False, systems=combat_systems())
    rng = Random(f"combat_load:{seed}:{seats}:{units_per_seat}")
    phase, has_tower = rng.uniform(0.0, tau), units_per_seat >= 3
    if has_tower:
        for seat in range(1, seats + 1):
            ang = phase + tau * (seat - 1) / seats
            world.spawn(seat, "tower", (float(round(half + ring * cos(ang))),
                                        float(round(half + ring * sin(ang)))), garrison=4)
    mobile = units_per_seat - int(has_tower)
    cols = max(1, ceil(sqrt(mobile)))
    intents: dict[int, list[Order]] = {}
    for seat in range(1, seats + 1):
        ang = phase + tau * (seat - 1) / seats
        dx, dy = cos(ang), sin(ang)
        orders: list[Order] = []
        for idx in range(mobile):
            row, col = divmod(idx, cols)
            rad = max(1.5, ring - 2.2 - row * 0.85)
            lat = (col - (cols - 1) / 2.0) * 0.85
            x = min(size - 1.5, max(1.5, half + rad * dx - lat * dy + rng.uniform(-0.15, 0.15)))
            y = min(size - 1.5, max(1.5, half + rad * dy + lat * dx + rng.uniform(-0.15, 0.15)))
            pos = (x, y) if world.grid.allows((x, y), "land") else world.grid.around((x, y), 4, "land")[0]
            orders.append(Order(world.spawn(seat, _MOBILE_KINDS[idx % 3], pos), "assault", point=center))
        intents[seat] = orders
    world.issue(intents)
    return world


def run_load(seats: int = 4, seed: int = 0, units_per_seat: int = 12, ticks: int = 40, *,
             hz: int = 4, measure_memory: bool = False) -> dict:
    """Run the synthetic combat benchmark and return a pure JSON-ready metrics dict."""
    _validate(seats, seed, units_per_seat, ticks, hz, measure_memory)
    started_mem = measure_memory and not tracemalloc.is_tracing()
    peak_memory_bytes: int | None = None
    if started_mem:
        tracemalloc.start()
    try:
        world = build_world(seats=seats, seed=seed, units_per_seat=units_per_seat, ticks=ticks, hz=hz)
        peak_units, peak_shots = len(world.units), len(world.shots)
        start = perf_counter()
        for _ in range(ticks):
            world.step()
            peak_shots = max(peak_shots, len(world.shots))
            peak_units = max(peak_units, len(world.units))
        elapsed_s = perf_counter() - start
        if measure_memory:
            _, peak_memory_bytes = tracemalloc.get_traced_memory()
    finally:
        if started_mem:
            tracemalloc.stop()
    ticks_run = world.tick
    return {
        "seats": seats, "seed": seed, "units_per_seat": units_per_seat, "ticks": ticks, "hz": hz,
        "ticks_run": ticks_run, "checksum": world.checksum(), "peak_shots": peak_shots,
        "peak_units": peak_units, "final_shots": len(world.shots), "final_units": len(world.units),
        "shots_launched": int(world.counts["launch"]), "impact_events": int(world.counts["impact"]),
        "damage_events": int(world.counts["damage"]),  # includes melee, area damage and volleys
        "memory_scope": ("run" if started_mem else "process") if measure_memory else None,
        "elapsed_s": elapsed_s, "peak_memory_bytes": peak_memory_bytes,
        "ticks_per_s": (ticks_run / elapsed_s) if (ticks_run > 0 and elapsed_s > 0.0) else 0.0,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m sim.combat_load",
                                     description="Deterministic multi-seat combat microbenchmark.")
    parser.add_argument("--seats", type=int, default=4, help="Seats (2-8).")
    parser.add_argument("--seed", type=int, default=0, help="Non-negative RNG seed.")
    parser.add_argument("--units-per-seat", type=int, default=12, help="Initial units per seat (>= 1).")
    parser.add_argument("--ticks", type=int, default=40, help="Ticks to execute (>= 0).")
    parser.add_argument("--hz", type=int, default=4, help="Ticks per second (>= 1).")
    parser.add_argument("--memory", action="store_true", help="Measure peak memory with tracemalloc.")
    args = parser.parse_args(argv)
    try:
        report = run_load(args.seats, args.seed, args.units_per_seat, args.ticks,
                          hz=args.hz, measure_memory=args.memory)
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
