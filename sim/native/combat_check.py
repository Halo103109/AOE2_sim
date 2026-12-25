"""Compare native combat settlement with Python on short public scenes, tick by tick.

    python -m sim.native.combat_check /absolute/path/to/library --output combat.json
    python -m sim.native.combat_check /absolute/path/to/library --repeats 5

Scenes use the bundled reference rules plus openly synthetic numbers. They check the
arithmetic, not the real game. Only pass a library that you built yourself.
"""
from __future__ import annotations

import argparse
from contextlib import nullcontext
from dataclasses import dataclass
from functools import partial
from hashlib import sha256
import json
from pathlib import Path
from platform import machine, python_version, system
from statistics import median
import sys
from time import perf_counter
from typing import Callable

from .. import combat, combat_load, scenario
from ..map import Grid
from ..model import Order, Slot
from ..rules import Rules
from ..session import Session
from ..world import World
from .combat import current, use_combat

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
SCHEMA = "sim.native-combat-check.v1"


def rules(types=None, techs=None):
    """The reference rules with some synthetic fields replaced."""
    data = Rules.load().export()
    for table, changes in (("types", types or {}), ("techs", techs or {})):
        for name, row in changes.items():
            data[table][name].update(row)
    return Rules.from_dict(data)


def place(w, owner, kind, *points, **options):
    return [w.spawn(owner, kind, p, **options) for p in points]


def assault(w, owner, units, point):
    receipts = w.issue({owner: [Order(u, "assault", point=point) for u in units]})
    assert not any(reason for _, _, reason in receipts), receipts


def attack(w, owner, units, target):
    receipts = w.issue({owner: [Order(u, "attack", w.contact_id(owner, target)) for u in units]})
    assert not any(reason for _, _, reason in receipts), receipts


def rows(w, kind):
    return [e for e in w.events if e["event"] == kind]


def alive(w, owner, *, mobile=True):
    return [u for u in w.units.values() if u.owner == owner and bool(w.spec(u).speed) == mobile]


# ----- scenes ----------------------------------------------------------------------
def ram_world(paired, seed):
    """A ram deals 2 plus 125 to buildings, as group bonus or as paired classes."""
    kinds = dict(ram=dict(windup=0, reload=1)) if not paired else dict(
        ram=dict(windup=0, reload=1, attacks=[[4, 2], [11, 125]]),
        house=dict(armors=[[4, 0], [3, 7], [11, 0]]),
        tower=dict(armors=[[4, 1], [3, 6], [11, 3]]),
        militia=dict(armors=[[4, 0], [3, 1]]))
    w = World(Grid.plain(24, 16), [Slot(1, age=3), Slot(2, age=3)], rules=rules(kinds), hz=5, seed=seed)
    house, tower = w.spawn(2, "house", (12, 5)), w.spawn(2, "tower", (12, 11), garrison=2)
    a, b, c = place(w, 1, "ram", (10.3, 4.5), (10.3, 5.5), (10.2, 11))
    w.spawn(2, "militia", (9.5, 11))
    attack(w, 1, [a, b], house)
    attack(w, 1, [c], tower)
    return w


def ram_proof(w):
    blows = [e["damage"] for e in rows(w, "damage") if e["weapon"] == "ram"]
    return {"2+125 blows": blows.count(127), "houses razed": w.losses[2, "house"],
            "minimum damage": sum(e["damage"] + e["overkill"] == 1 for e in rows(w, "damage"))}


def spear_world(paired, seed):
    """Spearmen against cavalry. The paired variant has fractional classes on both sides."""
    kinds = {} if not paired else dict(
        spearman=dict(attacks=[[4, 3.3], [8, 15.1], [29, .7]], armors=[[4, .1], [3, .2]]),
        knight=dict(attacks=[[4, 10], [30, 6]], armors=[[4, 2], [3, 2], [8, .4], [29, .3]]),
        archer=dict(attacks=[[3, 4.2], [27, 3]], armors=[[4, 0], [3, .1], [15, 0]]),
        skirmisher=dict(attacks=[[3, 2], [15, 3.4]], armors=[[4, 0], [3, 3.3]]))
    w = World(Grid.plain(26, 18), [Slot(1, age=3), Slot(2, age=3)], rules=rules(kinds), hz=5, seed=seed)
    left = place(w, 1, "spearman", *((8, 5 + i) for i in range(5)))
    left += place(w, 1, "archer", *((6, 5 + i) for i in range(4)))
    right = place(w, 2, "knight", *((14, 5.5 + i) for i in range(4)))
    right += place(w, 2, "skirmisher", *((16, 6 + i) for i in range(3)))
    assault(w, 1, left, (16, 7))
    assault(w, 2, right, (7, 7))
    return w


def spear_proof(w):
    hits = [e for e in rows(w, "damage") if e["weapon"] == "spearman"]
    return {"spear hits": len(hits), "anticavalry hits": sum(e["damage"] > 15 for e in hits),
            "accuracy misses": len(rows(w, "miss")), "deaths": len(rows(w, "death"))}


HILLS = tuple(tuple((x // 5 + y // 7) % 4 for x in range(28)) for y in range(20))


def area_world(flying, seed):
    """Friendly fire, self damage and bursts on empty ground, over uneven terrain."""
    field = dict(
        archer=dict(radius=1.7, inner_radius=.3, falloff="linear", scale=1.1, edge_scale=.2,
                    friendly_fire="all", friendly_scale=.35, self_damage=True, on_miss="splash",
                    miss_scale=.6, min_damage=.5),
        skirmisher=dict(radius=2.2, falloff="quadratic", edge_scale=.1, friendly_fire="own",
                        on_miss="splash", target_groups=["infantry", "structures"], distance="center"),
        tower=dict(radius=1.2, falloff="flat", scale=.5))
    systems = dict(battlefield=dict(weapons=field, elevation=dict(high_multiplier=1.25, low_multiplier=.75)))
    if flying:
        systems.update(timing={}, projectiles=dict(
            default=None, weapons=dict(archer=dict(mode="ground", spread=.45, radius=.05),
                                       skirmisher=dict(mode="line", spread=.5, incidental=.5, extension=1))))
    book = rules(dict(archer=dict(accuracy=.35, projectile=4), skirmisher=dict(accuracy=.5, projectile=4)))
    w = World(Grid(["." * 28] * 20, HILLS), [Slot(1, team=1, age=3), Slot(2, age=3), Slot(3, team=1, age=3)],
              rules=book, hz=5, seed=seed, systems=systems)
    w.spawn(2, "tower", (17, 9), garrison=4)
    w.spawn(2, "house", (18, 13))
    first = place(w, 1, "archer", *((8 + i % 2, 5 + i) for i in range(6)))
    first += place(w, 1, "skirmisher", *((7, 6 + i) for i in range(4)))
    ally = place(w, 3, "militia", *((10.5, 6 + i) for i in range(5)))
    foes = place(w, 2, "militia", *((14, 5 + i) for i in range(7)))
    foes += place(w, 2, "archer", *((15.5, 6 + i) for i in range(4)))
    assault(w, 1, first, (17, 9))
    assault(w, 3, ally, (17, 9))
    assault(w, 2, foes, (8, 8))
    return w


def area_orders(w):
    """Runners keep changing direction, so many shots land where nobody is left."""
    if w.tick % 4:
        return {}
    turn = w.tick // 4
    return {2: [Order(u.id, "move", point=(12 + (turn + i) % 4, 4 + (3 * turn + i) % 11))
                for i, u in enumerate(alive(w, 2)) if u.kind == "militia"]}


def area_proof(w):
    side = {u: k for k, p in w.players.items() for u in (1, 2, 3) if p.slot.side == w.players[u].slot.side}
    hits = rows(w, "damage")
    out = {"splash hits": sum(e["splash"] for e in hits), "misses": len(rows(w, "miss")),
           "friendly hits": sum(side[e["actor"] >> 32] == side[e["target"] >> 32] for e in hits),
           "deaths": len(rows(w, "death"))}
    if w.systems.projectiles:
        blasts = rows(w, "impact")
        out.update({"scattered launches": sum(not e["accurate"] for e in rows(w, "launch")),
                    "empty landings": sum(e["result"] == "miss" for e in blasts),
                    "bursts on the ground": sum(e["target"] is None and bool(e["splash"]) for e in blasts),
                    "intercepted": sum(e["target"] is not None and e["target"] != e["intended"] for e in blasts)})
    return out


def tech_world(seed):
    """Research finishes and an aura source walks in and out while missiles are in flight."""
    systems = dict(
        timing={}, volley=dict(weapons=dict(archer=dict(base=2, every=1, max_extra=0))),
        projectiles=dict(default=dict(spread=.4, incidental=.5, lead_tech="fletching", accuracy_tech="scale")),
        auras=dict(effects=[
            dict(name="drill", source="scout", targets=["archer", "militia"], radius=4.0, attack=1.5, reload=.8),
            dict(name="dread", source="knight", targets=["archer"], radius=3.0, relation="enemy", attack=-1)]))
    quick = {k: dict(seconds=s) for k, s in (("forging", 1), ("fletching", 2), ("scale", 3))}
    kinds = dict(villager=dict(hp=400), house=dict(hp=900), archer=dict(projectile=3, accuracy=.6))
    w = World(Grid.plain(30, 18), [Slot(1, age=3, stock=(2000,) * 4), Slot(2, age=3)],
              rules=rules(kinds, quick), hz=5, seed=seed, systems=systems)
    w.spawn(1, "smith", (4.5, 4.5))
    w.spawn(2, "house", (16, 11))
    archers = place(w, 1, "archer", *((9, 6 + i) for i in range(4)))
    militia = place(w, 1, "militia", (14.3, 10.5), (14.3, 11.5))
    w.spawn(1, "scout", (4, 9))
    victims = place(w, 2, "villager", *((12.5, 6 + i) for i in range(4)))
    place(w, 2, "knight", (16, 5))
    attack(w, 1, archers[:2], victims[0])
    attack(w, 1, archers[2:], victims[3])
    attack(w, 1, militia, next(u.id for u in w.units.values() if u.kind == "house"))
    return w


def tech_orders(w):
    out = {}
    smith = next(u.id for u in w.units.values() if u.kind == "smith")
    if w.tick in (2, 12, 26):
        out[1] = [Order(smith, "research", item={2: "forging", 12: "fletching", 26: "scale"}[w.tick])]
    if w.tick % 15 == 5:
        riders = [u.id for u in alive(w, 1) if u.kind == "scout"]
        point = (8, 8) if w.tick % 30 == 5 else (3, 16)
        out.setdefault(1, []).extend(Order(u, "move", point=point) for u in riders)
        out[2] = [Order(u.id, "move", point=(13, 7) if w.tick % 30 == 5 else (18, 4))
                  for u in alive(w, 2) if u.kind == "knight"]
    return out


def tech_proof(w):
    hits = rows(w, "damage")
    return {"techs": len(w.players[1].techs), "distinct archer damage": len(
                {e["damage"] for e in hits if e["weapon"] == "archer"}),
            "distinct militia damage": len({e["damage"] for e in hits if e["weapon"] == "militia"})}


def melee_world(seed):
    """Many blows on one target in one tick, overkill, and two last units killing each other."""
    kinds = dict(knight=dict(hp=20, windup=0, attack=25), militia=dict(windup=0, hp=30, attack=9),
                 villager=dict(hp=20))
    w = World(Grid.plain(20, 14), [Slot(1), Slot(2)], rules=rules(kinds), hz=4, seed=seed, victory="last_standing")
    crowd = place(w, 1, "militia", (6.5, 5), (7.5, 5), (7, 4.5), (7, 5.5))
    victim = w.spawn(2, "villager", (7, 5))
    a, b = w.spawn(1, "knight", (12, 9)), w.spawn(2, "knight", (12.9, 9))
    w.issue({1: [*(Order(u, "attack", w.contact_id(1, victim)) for u in crowd),
                 Order(a, "attack", w.contact_id(1, b))],
             2: [Order(b, "attack", w.contact_id(2, a))]})
    return w


def melee_proof(w):
    first = [e for e in rows(w, "damage") if e["tick"] == 1]
    targets = [e["target"] for e in first]
    return {"blows on one target": max(targets.count(t) for t in targets),
            "blows after death": sum(e["damage"] == 0 and e["hp"] == 0 for e in first),
            "deaths in one tick": sum(e["tick"] == 1 for e in rows(w, "death"))}


def example_world(name, seed):
    return scenario.reset(EXAMPLES / name, seed=seed)


def flight_proof(w):
    return {"impacts": len(rows(w, "impact")), "flights ended": len(rows(w, "flight_end")),
            "splash hits": sum(e.get("splash", False) for e in rows(w, "damage"))}


def burst_world(flying, seed):
    """Timed segments, as instant shots or as missiles. Damage is given per segment."""
    data = json.loads((EXAMPLES / "bursts.json").read_text(encoding="utf-8"))
    if flying:
        data["systems"].update(projectiles={"default": {"spread": .5, "incidental": .5}},
                               battlefield={"weapons": {"archer": {"radius": 1, "on_miss": "splash"}}})
    return scenario.reset(data, seed=seed)


def burst_proof(w):
    hits = [e for e in rows(w, "damage") if "burst" in e]
    return {"segment hits": len(hits), "distinct segments": len({e["segment"] for e in hits})}


def load_world(seed):
    w = combat_load.build_world(4, seed, 12, 90, hz=10)
    w.trace = True
    return w


@dataclass(frozen=True)
class Scene:
    build: Callable     # seed -> World with its first orders
    ticks: int
    proof: Callable     # world -> evidence that must not be zero
    orders: Callable = lambda w: {}


SCENES = {
    "ram_groups": Scene(partial(ram_world, False), 60, ram_proof),
    "ram_paired": Scene(partial(ram_world, True), 60, ram_proof),
    "spear_groups": Scene(partial(spear_world, False), 90, spear_proof),
    "spear_paired": Scene(partial(spear_world, True), 90, spear_proof),
    "area_instant": Scene(partial(area_world, False), 80, area_proof, area_orders),
    "area_missiles": Scene(partial(area_world, True), 80, area_proof, area_orders),
    "tech_auras": Scene(tech_world, 90, tech_proof, tech_orders),
    "same_tick": Scene(melee_world, 12, melee_proof),
    "crossfire": Scene(partial(example_world, "crossfire.json"), 100, flight_proof),
    "bursts_instant": Scene(partial(burst_world, False), 80, burst_proof),
    "bursts_missiles": Scene(partial(burst_world, True), 80, burst_proof),
    "mixed_load": Scene(load_world, 80, lambda w: {"impacts": len(rows(w, "impact")),
                                                   "auras": len(rows(w, "regen"))}),
}


# ----- strict comparison --------------------------------------------------------------
def frame(w, cursor, *, full=False):
    """Everything compared after a tick. ``repr`` also separates 6 from 6.0 and 0.0 from -0.0.

    The fields of ``World.checksum`` are compared directly, which is as strict and much
    cheaper. ``full`` adds the checksum itself.
    """
    seats = [(p.stock, p.age, p.techs, p.next_id, p.pop, p.housing, p.reserved, p.defeated, p.totals,
              p.handles, p.memory, p.resources, p.work_seen, sorted(p.visible), w.routes[k].revision)
             for k, p in w.players.items()]
    out = dict(units=repr(w.units), shots=repr(w.shots), events=repr(w.events[cursor:]),
               views=repr([w.observe(k) for k in w.players]), seats=repr(seats), nodes=repr(w.nodes),
               world=repr((w.tick, w.outcome, w.counts, w.losses, w.produced, w.constructed, w.renewed,
                           w.ages, w.peak_pop, w.grid.revision)),
               random={k: v.getstate() for k, v in w.streams.items()},
               systems=repr(w.systems and w.systems.state()))
    if full:
        out["checksum"] = w.checksum()
    return out


def agree(tick, a, b, what="native"):
    different = [k for k in a if a[k] != b[k]]
    if different:
        x, y = repr(a[different[0]]), repr(b[different[0]])
        at = next((i for i, (p, q) in enumerate(zip(x, y)) if p != q), min(len(x), len(y)))
        cut = slice(max(0, at - 80), at + 80)
        raise AssertionError(f"{what} tick {tick} differs in {different}: {x[cut]} vs {y[cut]}")


def advance(w, orders):
    """Receipts and what an observer of ``Battlefield.arrivals`` saw during the step."""
    receipts = w.issue(orders) if orders else ()
    if not w.battlefield:
        w.step()
        return receipts, []
    seen = w.battlefield.arrivals = []
    try:
        w.step()
    finally:
        del w.battlefield.arrivals
    return receipts, seen


def march(kernel, python, native, scene, until, trace=None, what="native"):
    """Step both worlds together and compare receipts, state, events and views each tick."""
    while python.tick < until and python.outcome is None:
        orders, cursors = scene.orders(python), (len(python.events), len(native.events))
        expected = advance(python, orders)
        with use_combat(kernel, fallback=kernel.fallback):
            got = advance(native, orders)
        full = python.tick % 10 == 0 or python.tick >= until or python.outcome is not None
        a, b = frame(python, cursors[0], full=full), frame(native, cursors[1], full=full)
        for row, (receipts, arrivals) in ((a, expected), (b, got)):
            row.update(receipts=repr(receipts), arrivals=repr(arrivals))
        agree(python.tick, a, b, what)
        if trace is not None:
            for key, part in a.items():
                if key != "random":     # covered by the checksum
                    trace.update(part.encode("utf-8"))


def compare(kernel, name, seed=7):
    """One scene, with forks at half time that swap engines and then change orders."""
    scene, trace = SCENES[name], sha256()
    before, reused = kernel.calls, kernel.work
    python, native = scene.build(seed), scene.build(seed)
    march(kernel, python, native, scene, scene.ticks // 2, trace)
    crossed = native.fork(), python.fork()      # native history goes on in Python, and vice versa
    changed = python.fork(), native.fork()
    march(kernel, python, native, scene, scene.ticks, trace)
    march(kernel, *crossed, scene, scene.ticks, what="crossed fork")
    agree(python.tick, frame(python, 0, full=True), frame(crossed[0], 0, full=True), "resumed fork")
    if changed[0].outcome is None:
        away = {k: [Order(u.id, "assault", point=(2, 2)) for u in alive(changed[0], k)]
                for k in changed[0].players}
        march(kernel, *changed, Scene(scene.build, 0, scene.proof, lambda w: away if w.tick == start else {}),
              (start := changed[0].tick) + 12, what="changed fork")
    proof = scene.proof(python)
    if not all(proof.values()):
        raise AssertionError(f"{name} did not exercise what it claims: {proof}")
    calls = {k: n - before[k] for k, n in kernel.calls.items()}
    if not calls["damage"] + kernel.work["reused"] - reused["reused"] or not calls["settle"]:
        raise AssertionError(f"{name} did not run the native kernel: {calls}")
    return dict(ticks=python.tick, seed=seed, trace=trace.hexdigest(), final=python.checksum(),
                calls=calls, proof=proof)


def resume(kernel, name="crossfire.json", seed=7):
    """A session saved by either engine reopens in the other with the same bytes."""
    config = json.loads((EXAMPLES / name).read_text(encoding="utf-8"))

    def run(session, n):
        for _ in range(n):
            if session.done:
                break
            session.step({k: () for k in session.required}, ticks=3)
        return session

    native = partial(use_combat, kernel, fallback=kernel.fallback)
    first = run(Session.scenario(config, seed=seed), 10)
    with native():
        second = Session.loads(first.dumps())
        if second.dumps() != first.dumps():
            raise AssertionError("a Python session changed when it was reopened natively")
        fork = run(second.fork(), 12)
        run(second, 12)
        wire = second.dumps()
        if fork.dumps() != wire:
            raise AssertionError("a native fork diverged from its original")
    third = Session.loads(wire)
    run(first, 12)
    if not first.dumps() == wire == third.dumps():
        raise AssertionError("a session changed after changing engine")
    return dict(ticks=third.tick, checksum=third.checksum)


# ----- timing ----------------------------------------------------------------------
def clocked(kernel, scene, seed):
    """(seconds in the whole run, seconds in release and resolve, final state)."""
    w, spent = scene.build(seed), 0.0
    w.trace = False
    release, resolve = combat.release, combat.resolve

    def timed(fn):
        def call(*args):
            nonlocal spent
            start = perf_counter()
            fn(*args)
            spent += perf_counter() - start
        return call

    combat.release, combat.resolve = timed(release), timed(resolve)
    try:
        with use_combat(kernel, fallback=kernel.fallback) if kernel else nullcontext():
            start = perf_counter()
            while w.tick < scene.ticks and w.outcome is None:
                orders = scene.orders(w)
                advance(w, orders)
            total = perf_counter() - start
    finally:
        combat.release, combat.resolve = release, resolve
    return total, spent, w.checksum()


def benchmark(kernel, name, repeats, seed=7):
    """Alternate both engines after one warm-up each. Loading and comparing are excluded.

    ``settlement`` includes packing, the native call and the Python commit. A ratio below 1
    means that the native engine was slower on this machine and scene.
    """
    scene = SCENES[name]
    samples = {mode: dict(total=[], settlement=[]) for mode in ("python", "native")}
    calls, final = {}, set()
    for i in range(repeats + 1):
        for mode in (("python", "native") if i % 2 else ("native", "python")):
            before = kernel.calls
            total, spent, state = clocked(kernel if mode == "native" else None, scene, seed)
            final.add(state)
            if mode == "native":
                calls = {k: n - before[k] for k, n in kernel.calls.items()}
            elif kernel.calls != before:
                raise AssertionError("the Python baseline called the native kernel")
            if i:
                samples[mode]["total"].append(total)
                samples[mode]["settlement"].append(spent)
    if len(final) != 1:
        raise AssertionError("timed runs reached different states")
    ratio = {part: round(median(samples["python"][part]) / median(samples["native"][part]), 4)
             for part in ("total", "settlement")}
    return dict(calls=calls, seconds=samples, python_over_native=ratio)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m sim.native.combat_check", description=__doc__.split("\n")[0])
    parser.add_argument("library", type=Path, help="absolute path to your own release build")
    parser.add_argument("--scene", action="append", choices=SCENES, help="repeat to select several")
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--repeats", type=int, default=0, help="timed pairs per scene, after validation")
    parser.add_argument("--output", type=Path, help="write a new JSON report")
    args = parser.parse_args(argv)
    if not args.library.is_absolute() or not args.library.is_file():
        parser.error("library must be an absolute path to a local file")
    if args.repeats < 0 or args.seed < 0:
        parser.error("invalid repetition count or seed")
    if args.output and (args.output.exists() or args.output.is_symlink()):
        parser.error("output already exists")
    if current() is not None:
        parser.error("run outside a native combat context to get a Python baseline")
    with use_combat(args.library) as kernel:
        pass
    scenes = {}
    for name in args.scene or SCENES:
        print(f"Checking {name}", file=sys.stderr, flush=True)
        scenes[name] = compare(kernel, name, args.seed)
        if args.repeats:
            scenes[name]["timing"] = benchmark(kernel, name, args.repeats, args.seed)
    result = dict(schema=SCHEMA, platform=system(), machine=machine(), python=python_version(),
                  library_sha256=sha256(args.library.read_bytes()).hexdigest(), seed=args.seed,
                  repeats=args.repeats, scenes=scenes, session=resume(kernel, seed=args.seed),
                  calls=kernel.calls, work=kernel.work, fallbacks=kernel.fallbacks)
    data = json.dumps(result, allow_nan=False, indent=2, sort_keys=True)
    if args.output:
        with args.output.open("x", encoding="utf-8", newline="\n") as out:
            out.write(data + "\n")
    else:
        print(data)


if __name__ == "__main__":
    main()
