"""Compare the Rust economy kernels with Python tick by tick on short public scenes.

Only pass a trusted, local library. Every scene runs in Python, in Rust, and across
engines from a mid-scene fork. Times describe these small scenes, not whole matches.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import nullcontext
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
from platform import machine, python_version, system
from statistics import median
import sys
from time import perf_counter

from .economy import audit
from .harvest import default_config
from .map import Grid
from .model import Order, Slot, Tribute
from .native.economy import current, use_economy
from .rules import Rules, digest
from .world import World

STANDARD = Path(__file__).with_name("standard.json")


def _world(slots, systems=None, *, size=32):
    return World(Grid.plain(size, size), slots, seed=58, rules=Rules.load(STANDARD), systems=systems)


def _gather(w, unit, node):
    owner = w.units[unit].owner
    return Order(unit, "gather", w.resource_handle(owner, node))


def harvest():
    """Four resources, three workers on the last units, a full load, a drop, and a lost load."""
    w = _world([Slot(1, stock=(0, 0, 0, 0)), Slot(2, team=2)])
    w.spawn(1, "town_center", (10, 10))
    nodes = [w.resource(kind, pos, amount) for kind, pos, amount in (
        ("food", (14.5, 9.5), 11), ("wood", (6.5, 6.5), 60), ("gold", (13.5, 13.5), 60),
        ("stone", (6.5, 13.5), 60))]
    crew = [w.spawn(1, "villager", (15.5, 8.5 + i)) for i in range(3)]
    crew += [w.spawn(1, "villager", pos) for pos in ((7.5, 6.5), (13.5, 12.5), (7.5, 13.5))]
    sites = nodes[:1] * 3 + nodes[1:]

    def script(w):
        if w.tick == 0:
            return {1: [_gather(w, u, n) for u, n in zip(crew, sites)]}
        if w.tick == 60:
            return {1: [Order(crew[3], "drop"), _gather(w, crew[4], nodes[3])]}
        if w.tick == 122:
            return {1: [Order(crew[5], "retire")]}
        return {}
    return w, script, 240


def fields():
    """Build a farm, work it out, reseed it, and compete with production for the stock."""
    w = _world([Slot(1, stock=(200, 240, 20, 0))])
    center, mill = w.spawn(1, "town_center", (10, 10)), w.spawn(1, "mill", (15, 10))
    barracks = w.spawn(1, "barracks", (20.5, 10.5))
    farmer, idle = (w.spawn(1, "villager", (14.5 + i, 13.5)) for i in range(2))

    def script(w):
        food = next(iter(w.nodes.values()), None)
        if w.tick == 0:
            # The house takes the last wood. A second militia at tick 12 needs a refund first.
            return {1: [Order(farmer, "build", point=(15, 15), item="farm"),
                        Order(center, "train", item="villager"),
                        Order(barracks, "train", item="militia"),
                        Order(idle, "build", point=(20, 15), item="house")]}
        if w.tick == 4:
            return {1: [Order(center, "train", item="villager")]}
        if w.tick == 8:
            return {1: [Order(center, "cancel")]}
        if w.tick == 12:
            return {1: [Order(center, "cancel"), Order(barracks, "train", item="militia")]}
        if food is not None and food.amount > 12:
            food.amount = 12    # Skip most of the harvest, not the end of it.
            w._dirty = True
        elif food is not None and not food.amount and w.tick % 8 == 0:
            return {1: [Order(farmer, "renew", food.farm)]}
        return {}
    return w, script, 600


def building():
    """Several builders, a partial refund, repairs that run dry, and a later recovery."""
    w = _world([Slot(1, stock=(0, 300, 0, 2))], {"construction": {"cancel_refund_ratio": .75}})
    center = w.spawn(1, "town_center", (10, 10), hp=2300)
    house = w.spawn(1, "house", (16, 10), hp=170.37)
    crew = [w.spawn(1, "villager", (12.5 + i, 13.5)) for i in range(4)]
    wood = w.resource("wood", (8.5, 14.5), 40)

    def script(w):
        site = next((u.id for u in w.units.values() if u.builders_needed), None)
        if w.tick == 0:
            return {1: [Order(crew[0], "build", point=(15, 16), item="house")]}
        if w.tick == 1:
            return {1: [Order(u, "finish", site) for u in crew[1:]]}
        if w.tick == 80:
            return {1: [Order(crew[0], "build", point=(12, 17), item="mill")]}
        if w.tick == 81:
            return {1: [Order(u, "finish", site) for u in crew[1:3]]}
        if w.tick == 110 and site:
            return {1: [Order(site, "cancel_build")]}
        if w.tick == 112:
            return {1: [Order(u, "repair", house) for u in crew[:3]]}
        if w.tick == 200:
            return {1: [Order(u, "repair", center) for u in crew[:3]] + [_gather(w, crew[3], wood)]}
        return {}
    return w, script, 420


def trade():
    """Market bounds, both tribute forms, refusals, and a cart that finishes round trips."""
    prices = {"food": 9998, "wood": 100, "stone": 21}
    w = _world([Slot(1, 1, (900, 400, 30000, 250), age=2), Slot(2, 1, (0, 0, 0, 0), age=2)],
               {"exchange": {"prices": prices}, "relations": {"shared_vision": True},
                "aid": {"rates": {}}}, size=40)
    home, far = w.spawn(1, "market", (6, 6)), w.spawn(2, "market", (24, 6))
    cart = w.spawn(1, "trade_cart", (9.5, 6.5))

    def script(w):
        if w.tick == 0:
            handle = w.contact_id(1, far)
            return {1: [Order(cart, "trade", handle)]}
        deals = {2: Order(home, "buy", item="food"), 3: Order(home, "buy", item="food"),
                 4: Order(home, "sell", item="stone"), 5: Order(home, "sell", item="stone"),
                 6: Order(home, "sell", item="stone"), 7: Order(home, "tribute", 2, item="wood"),
                 8: Tribute(home, "tribute", 2, item="food", amount=333),
                 9: Tribute(home, "tribute", 2, item="wood", amount=999),
                 10: Tribute(home, "tribute", 2, item="wood", amount=1)}
        return {1: [deals[w.tick]]} if w.tick in deals else {}
    return w, script, 320


def extremes():
    """Stocks beyond 64 bits stay exact in Python. Every such step is a counted fallback."""
    w = _world([Slot(1, stock=((1 << 63) - 30, 1 << 70, 0, 0)), Slot(2, stock=(50, 0, 0, 0))])
    centers = [w.spawn(k, "town_center", (10 * k, 10)) for k in (1, 2)]

    def script(w):
        if w.tick in (0, 5):
            return {k: [Order(c, "train", item="villager")] for k, c in zip((1, 2), centers)}
        if w.tick == 9:
            return {k: [Order(c, "cancel")] for k, c in zip((1, 2), centers)}
        if w.tick == 20:
            return {2: [Order(centers[1], "train", item="villager")]}
        if w.tick == 30:
            return {2: [Order(centers[1], "retire")]}
        return {}
    return w, script, 130


def sources():
    """Preparation, decay and a full load on tracked nodes, plus the unsupported yield ratio."""
    config = default_config()
    config["sources"]["berry"]["yield_ratios"] = {
        "villager": {"consumed": 2, "carried": 3, "labor": "consumed"}}
    w = _world([Slot(1)], {"harvest": config})
    w.spawn(1, "town_center", (10, 10))
    hunt = w.resource("food", (14.5, 9.5), 40, source="hunt")
    berry = w.resource("food", (6.5, 13.5), 15, source="berry")
    crew = [w.spawn(1, "villager", pos) for pos in ((15.5, 9.5), (14.5, 8.5), (6.5, 14.5))]

    def script(w):
        if w.tick == 0:
            return {1: [_gather(w, u, n) for u, n in zip(crew, (hunt, hunt, berry))]}
        return {}
    return w, script, 320


SCENES = {f.__name__: f for f in (harvest, fields, building, trade, extremes, sources)}


def drive(w, script, until):
    """One row per tick: full state, new events, receipts and every seat's observation."""
    cursor = len(w.events)
    while w.tick < until:
        intents = script(w)
        row = {"receipts": w.issue(intents) if intents else ()}
        w.step()
        audit(w)
        row.update(tick=w.tick, state=w.checksum(), events=digest(w.events[cursor:]),
                   views=digest([asdict(w.observe(k)) for k in w.players]),
                   ledger={k: (list(p.stock), {n: list(v) for n, v in p.totals.items()})
                           for k, p in w.players.items()})
        cursor = len(w.events)
        yield row


def _match(name, expected, actual):
    if len(expected) != len(actual):
        raise AssertionError(f"{name}: {len(actual)} ticks instead of {len(expected)}")
    for old, new in zip(expected, actual):
        wrong = [k for k in old if old[k] != new[k]]
        if wrong:
            raise AssertionError(f"{name} tick {old['tick']} differs in {wrong}: "
                                 f"{old['ledger']} vs {new['ledger']}")


def compare(path, name):
    """Prove one scene equal in both engines, and across a change of engine at half time."""
    w, script, ticks = SCENES[name]()
    expected = list(drive(w, script, ticks))
    half = ticks // 2
    w, script, _ = SCENES[name]()
    first = list(drive(w, script, half))
    saved = w.snapshot()
    with use_economy(path, timed=True) as api:
        native, native_script, _ = SCENES[name]()
        actual = list(drive(native, native_script, half))
        branch = native.fork()
        actual += drive(native, native_script, ticks)
        calls, fallbacks, nanos = api.calls, api.fallbacks, api.nanoseconds
        resumed = first + list(drive(w, script, ticks))
    _match(name, expected, actual)
    _match(f"{name}, Python then Rust", expected, resumed)
    _match(f"{name}, Rust then Python", expected[half:], list(drive(branch, native_script, ticks)))
    _match(f"{name}, Python snapshot", expected[half:], list(drive(saved, script, ticks)))
    return dict(ticks=ticks, final=expected[-1]["state"], ledger=expected[-1]["ledger"],
                events=dict(native.counts), calls={k: v for k, v in calls.items() if v},
                fallbacks=fallbacks,
                ns_per_call={k: {part: round(total / v) for part, total in nanos[k].items()}
                             for k, v in calls.items() if v})


def _spend(name):
    """Seconds spent in World.issue and World.step of one untraced scene."""
    w, script, ticks = SCENES[name]()
    w.trace = False
    total = 0.
    while w.tick < ticks:
        intents = script(w)
        start = perf_counter()
        w.step(intents)
        total += perf_counter() - start
    return total


def _parts(path, name):
    """Microseconds per tick of one run with clocks: the whole tick, and the adapter's parts."""
    with use_economy(path, timed=True) as api:
        whole = _spend(name)
    ticks = SCENES[name]()[2]
    parts = {part: sum(row[part] for row in api.nanoseconds.values()) / 1000
             for part in ("pack", "call", "apply", "declined")}
    return {k: round(v / ticks, 3) for k, v in dict(tick=whole * 1e6, **parts).items()}


def benchmark(path, name, repeats):
    """Alternate the engines after one warm-up pair. A ratio below 1 means Rust was slower.

    ``tick_us`` comes from one more run with clocks. The rest of a tick is the simulator's own
    Python, which no change to these kernels can shorten.
    """
    samples = {"python": [], "native": []}
    for i in range(repeats + 1):
        for mode in ("python", "native") if i % 2 else ("native", "python"):
            with use_economy(path) if mode == "native" else nullcontext():
                elapsed = _spend(name)
            if i:
                samples[mode].append(round(elapsed, 6))
    return dict(seconds=samples,
                median_ratio=round(median(samples["python"]) / median(samples["native"]), 4),
                tick_us=_parts(path, name))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("library", type=Path, help="absolute path to your own release build")
    parser.add_argument("--scene", action="append", choices=SCENES, help="repeat to select several")
    parser.add_argument("--repeats", type=int, default=0, help="timed pairs in addition to validation")
    parser.add_argument("--output", type=Path, help="write a new JSON report")
    args = parser.parse_args(argv)
    if not args.library.is_absolute() or not args.library.is_file():
        parser.error("library must be an absolute path to a local file")
    if args.repeats < 0:
        parser.error("invalid repetition count")
    if args.output and (args.output.exists() or args.output.is_symlink()):
        parser.error("output already exists")
    if current() is not None:
        parser.error("run outside a native context to get a Python baseline")
    rows, calls = {}, Counter()
    for name in args.scene or SCENES:
        print(f"Checking {name}", file=sys.stderr, flush=True)
        rows[name] = compare(args.library, name)
        calls.update(rows[name]["calls"])
        if args.repeats:
            rows[name]["timing"] = benchmark(args.library, name, args.repeats)
    if not calls:
        raise AssertionError("no scene called a native economy kernel")
    data = json.dumps(dict(
        schema="sim.native-economy-check.v2", platform=system(), machine=machine(),
        python=python_version(), library_sha256=sha256(args.library.read_bytes()).hexdigest(),
        calls=dict(calls), scenes=rows), allow_nan=False, indent=2, sort_keys=True)
    if args.output:
        with args.output.open("x", encoding="utf-8", newline="\n") as out:
            out.write(data + "\n")
    else:
        print(data)


if __name__ == "__main__":
    main()
