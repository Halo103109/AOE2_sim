"""Compare plain Python with every native module, alone and together, tick by tick.

    python -m sim.native.unified_check /absolute/path/to/library --output unified.json

Every scene is short, public and synthetic. Each run is compared with the Python run after
every tick: units, shots, events, receipts, observations, ledgers, random streams, what an
observer sees, and the checksum. At half time both runs are copied, and each copy goes on in
the other engine. Equal results are not enough: each run must have done the native work it is
there for (``NEEDS``), and with every scene and all modules together, each function of each
module must have been entered (``unused``). Equality here says nothing about speed or about
whole matches.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from contextlib import nullcontext
from hashlib import sha256
import json
from multiprocessing import get_context
from pathlib import Path
import sys
from types import SimpleNamespace

from .. import native_economy_check
from ..economy import audit
from ..map import Grid
from ..match import Match, openings, setup
from ..model import Order, Slot
from ..per.host_controller import for_match
from ..progression import reachable_items
from ..rules import Rules
from ..studio.battle import Battle
from ..studio.branch import freeze, restore
from ..world import World
from .ai_check import program
from .combat_check import advance, frame
from .unified import MODULES, provenance, use_modules

SCHEMA = "sim.native-unified-check.v1"
ENGINES = {**{name: (name,) for name in MODULES}, "all": MODULES}


def _digest(value):
    return sha256(value.encode() if isinstance(value, str) else repr(value).encode()).hexdigest()


# ----- a scene in progress ---------------------------------------------------------------
class Field:
    """A world with written orders."""

    def __init__(self, world, orders):
        self.world, self.orders = world, orders

    def step(self):
        w, start = self.world, len(self.world.events)
        receipts, arrivals = advance(w, self.orders(w))
        audit(w)
        row = dict(frame(w, start, full=True), receipts=repr(receipts), arrivals=repr(arrivals))
        if w.tick == 1:
            # A question about the rules that tools ask. No step of a match asks it.
            row["reachable"] = repr(sorted(reachable_items(w.rules, max_age=4)))
        return row

    def fork(self, build):
        return Field(self.world.fork(), self.orders)


class Live:
    """A Studio battle: real controllers, the page's observer, frames and restore points."""

    def __init__(self, battle):
        self.battle = battle

    @property
    def world(self):
        return self.battle.world

    def step(self):
        w, start = self.world, len(self.world.events)
        self.battle.advance(1)
        w = self.world
        audit(w)
        row = frame(w, start, full=True)
        row.update(error=self.battle.error, latest=repr(self.battle.latest),
                   page=repr([self.battle.snapshot(seat) for seat in (None, *w.players)]))
        if w.tick % 8 == 0:
            row["point"] = freeze(self.battle).state    # worlds, controllers, scripts, counters
        return row

    def fork(self, build):
        return Live(restore(freeze(self.battle), build().battle))


# ----- scenes ----------------------------------------------------------------------------
def _deadline(seconds):
    """Seats 1 and 3 hold the same paid jobs. Rams raze the buildings of seat 1 only."""
    data = Rules.load().export()
    data["techs"]["crossbows"]["seconds"] = data["types"]["militia"]["seconds"] = seconds
    data["types"]["ram"].update(windup=.5, reload=1)
    hills = Grid(["." * 44] * 30, heights=[[y // 7 % 3] * 44 for y in range(30)])
    w = World(hills, [Slot(k, team=1 if k != 2 else 2, age=3, stock=(900, 900, 900, 900))
                                   for k in (1, 2, 3)],
              rules=Rules.from_dict(data), hz=4, seed=72, systems=dict(
        battlefield=dict(weapons=dict(archer=dict(radius=1.2, falloff="linear", on_miss="splash"),
                                      militia=dict(radius=.8, falloff="flat")),
                         elevation=dict(high_multiplier=1.25, low_multiplier=.75)),
        projectiles=dict(default={}, weapons=dict(archer=dict(mode="ground", radius=.1, spread=.6))),
        construction={}))
    batch, sites = {1: [], 2: [], 3: []}, {}
    for k, y in ((1, 5), (3, 20)):
        w.spawn(k, "house", (5, y))
        w.spawn(k, "house", (5, y + 2))
        lab, camp, line = (w.spawn(k, kind, (x, y + .5)) for kind, x in
                           (("range", 10.5), ("barracks", 16.5), ("range", 22.5)))
        w.units[lab].hp = w.units[camp].hp = 100
        sites[k] = lab, camp, line
        archers = [w.spawn(k, "archer", (9.5 + 1.5 * i, y + 4.5), hp=17 + i) for i in range(4)]
        batch[k] = [Order(lab, "research", item="crossbows"), Order(camp, "train", item="militia"),
                    Order(line, "train", item="archer"),
                    *(Order(u, "guard") for u in archers)]
    foes = [w.spawn(2, "archer", (10 + 1.5 * i, 13.5)) for i in range(6)]
    foes += [w.spawn(2, "militia", (11 + 1.5 * i, 25.3)) for i in range(2)]
    rams = [w.spawn(2, "ram", (x, 7.65)) for x in (10.5, 16.5)]
    w._refresh()
    for ram, site in zip(rams, sites[1]):
        batch[2].append(Order(ram, "attack", w.contact_id(2, site)))
    batch[2] += [Order(u, "assault", point=(12, 22)) for u in foes]
    return w, batch, sites


def _razed():
    """The tick on which both buildings of seat 1 fall, from a run whose jobs never finish."""
    if not _RAZED:
        w, batch, sites = _deadline(400)
        w.issue(batch)
        while not {sites[1][0], sites[1][1]}.isdisjoint(w.units):
            w.step()
            if w.tick > 200:
                raise AssertionError("the rams never razed the buildings")
        _RAZED.append(w.tick)
    return _RAZED[0]


_RAZED = []


def deadline():
    """Buildings die, and paid jobs of dead and living buildings expire, all on one tick."""
    w, batch, sites = _deadline(_razed() / 4)
    # A second archer per seat, one tick later: one unit takes one order a tick.
    later = {k: [Order(sites[k][2], "train", item="archer")] for k in (1, 3)}
    return Field(w, lambda w: {0: batch, 1: later}.get(w.tick, {}))


def deadline_proof(play):
    w, at = play.world, _razed()
    rows = [e for e in w.events if e["tick"] == at]
    _, _, sites = _deadline(1)

    def count(kind, **fields):
        return sum(e["event"] == kind and all(e.get(k) == v for k, v in fields.items()) for e in rows)

    waiting = [(j.item, tuple(j.spent)) for j in w.units[sites[3][2]].queue]
    lost = w.players[1].totals["interrupted"]
    return {
        "both producers of seat 1 died": all(count("death", actor=uid) for uid in sites[1][:2]),
        "their paid jobs were lost": count("interrupted") == 2 and lost == [235, 0, 120, 0],
        "seat 1 learned nothing": not w.players[1].techs and w.produced.get((1, "militia"), 0) == 0,
        "seat 3 learned it on the same tick": count("researched", owner=3) == 1,
        "seat 3 trained on the same tick": count("trained", owner=3) == 1,
        "damage fell on the same tick": count("damage") > 0,
        "queued archers became crossbowmen at the old price":
            waiting == [("crossbowman", (0, 25, 45, 0))] * 2,
        "their clock went on": w.units[sites[3][2]].queue[0].ticks == 35 * 4 - w.tick,
        "living archers were converted": any(u.kind == "crossbowman" for u in w.units.values() if u.owner == 3),
    }


def mixed():
    """A PER+XS script against the built-in policy, both with an army, driven by Studio."""
    book = openings()
    army = [[k, 5 + i, j] for i, k in enumerate(("archer", "militia", "archer")) for j in (-2, 0, 2)]
    book.update(start=[*book["start"], ["range", -6.5, -6.5], *army], systems=dict(
        battlefield=dict(weapons=dict(archer=dict(radius=.9, falloff="linear", on_miss="splash"))),
        projectiles=dict(default={}, weapons=dict(archer=dict(mode="ground", radius=.1, spread=.5))),
        construction={}))
    config = Match(spacing=26, strategies=("balanced", "rush"), ages=(3, 3), stock=(900, 900, 900, 400),
                   limit_s=600)
    world, bots = setup(config, seed=72, book=book, trace=True)
    bots[1] = for_match(program(40), config, 1, seed=72, book=book, auto_gather=True)
    return Live(Battle(SimpleNamespace(
        world=world, controllers=bots, periods=dict.fromkeys(bots, world.ticks(config.interval)),
        scripts={1: {}}, source={}, mode="match")))


def mixed_proof(play):
    b, seen = play.battle, play.world.counts
    return {"no controller failed": not b.error, "script gave orders": b.orders[1] > 0,
            "built-in gave orders": b.orders[2] > 0, "army fought": seen["damage"] > 0,
            "areas exploded": seen["impact"] > 0, "something was queued": seen["queued"] > 0}


def herd():
    """An animal walks from a remembered spot to one that its former watchers cannot see."""
    w = World(Grid.plain(32, 16), [Slot(1, team=1), Slot(2, team=2), Slot(3, team=1)], hz=2, systems=dict(
        harvest={}, livestock=dict(capture_radius=3, speed=1),
        relations=dict(locked_teams=True, shared_vision=True)))
    for owner, pos in ((3, (11.75 - w.rules.types["villager"].sight, 7.5)), (1, (2.5, 14.5)), (2, (10.5, 7.5))):
        w.spawn(owner, "villager", pos)
    w.resource("food", (9.5, 7.5), 100, source="herd")
    return Field(w, lambda w: {2: [Order(-1, "move", point=(20., 7.5))]} if w.tick == 1 else {})


def herd_proof(play):
    rows = [play.world.observe(seat).resources[0] for seat in (1, 3)]
    return {"the old spot was seen empty": all(row[2:4] == ((11.5, 7.5), 0) for row in rows),
            "the animal went on elsewhere": play.world.nodes[-1].pos[0] > 12}


def ledger(name):
    """A scene of the economy check, with its orders."""
    def build():
        w, script, _ = native_economy_check.SCENES[name]()
        return Field(w, script)
    return build


def _happened(*kinds):
    return lambda play: {kind: play.world.counts[kind] > 0 for kind in kinds}


# name: build, ticks, proof that the scene shows what it is for (checked on the Python run)
SCENES = {
    "deadline": (deadline, None, deadline_proof),
    "mixed": (mixed, 72, mixed_proof),
    "herd": (herd, 14, herd_proof),
    "harvest": (ledger("harvest"), 130, _happened("depleted", "delivery")),
    "building": (ledger("building"), 220, _happened("build_cancelled", "repaired")),
    "trade": (ledger("trade"), 160, _happened("tribute")),
}

# Native functions that must have been entered, by scene and module. A module that a scene
# does not list has nothing to do there: the command module leaves every order of "trade" to
# Python by its own rules, and says so in its fallback counts.
NEEDS = {
    "deadline": {"core": ("visible",), "command": ("schedule", "execute"), "combat": ("damage", "settle", "elevate"),
                 "research": ("profile", "admit", "convert", "reach"), "economy": ("post", "clocks", "balanced")},
    "mixed": {"core": ("visible", "route", "advance"), "command": ("schedule", "execute"),
              "combat": ("damage", "settle"), "research": ("profile",),
              "economy": ("post", "labor", "gather", "clocks", "balanced"),
              "ai": ("scan", "quotas", "sites", "targets")},
    "herd": {"core": ("visible",)},
    "harvest": {"economy": ("labor", "gather", "post"), "command": ("schedule", "execute")},
    "building": {"economy": ("raise", "assist", "refund", "repair"), "command": ("schedule", "execute")},
    "trade": {"economy": ("market", "tribute", "route_value")},
}


def uncovered(scene, modules, report):
    """Required native work that did not happen, and modules that never entered the library."""
    out = []
    for name in modules:
        needed, row = NEEDS[scene].get(name), report[name]
        if name == "research" and "admit" in (needed or ()) and _admitted(report):
            needed = tuple(fn for fn in needed if fn != "admit")
        if needed is None:
            continue
        out += [f"{name}.{fn}" for fn in needed if not row["calls"].get(fn)]
        if not any(row["completed"].values()):
            out.append(f"{name}: nothing completed")
    return out


def _admitted(report):
    """The command kernel admits the research orders of its batches itself, by the same rules.

    With both modules on, ``research.admit`` is left with the orders that command hands back.
    """
    return bool(report["command"]["completed"].get("research"))


def unused(runs):
    """Functions that no run of all modules together entered."""
    calls, admitted = {}, False
    for run in runs:
        if run["engine"] == "all":
            admitted = admitted or _admitted(run["kernels"])
            for name, row in run["kernels"].items():
                for fn, count in row["calls"].items():
                    calls[name, fn] = calls.get((name, fn), 0) + count
    return [f"{name}.{fn}" for (name, fn), count in sorted(calls.items())
            if not count and not (admitted and (name, fn) == ("research", "admit"))]


# ----- running ---------------------------------------------------------------------------
def _length(scene):
    return SCENES[scene][1] or _razed() + 24


def _march(play, until, context):
    """Step up to a tick inside a context. A scene given as a function is also built there."""
    rows = []
    with context as kit:
        play = play() if callable(play) else play
        while play.world.tick < until and play.world.outcome is None:
            rows.append((play.world.tick + 1, {k: _digest(v) for k, v in play.step().items()}))
        return play, rows, kit.report() if kit is not None else None


def reference(scene):
    """The whole scene in Python, and what its proof says."""
    build, _, proof = SCENES[scene]
    play, rows, _ = _march(build, _length(scene), nullcontext())
    facts = proof(play)
    if not all(facts.values()):
        raise AssertionError(f"{scene} did not show what it is for: {[k for k, v in facts.items() if not v]}")
    return rows, facts, play.world.checksum()


def first_difference(expected, rows):
    """None, or the tick and the parts that differ."""
    for (tick, want), (at, got) in zip(expected, rows):
        parts = [k for k in want if want[k] != got.get(k)] if tick == at else ["tick"]
        if parts or want.keys() != got.keys():
            return dict(tick=tick, parts=parts or sorted(want.keys() ^ got.keys()))
    return None if len(expected) == len(rows) else dict(tick=min(len(expected), len(rows)) + 1, parts=["length"])


def compare(path, scene, engine, expected):
    """One scene on one engine, then both ways across engines from half time."""
    modules, build = ENGINES[engine], SCENES[scene][0]
    end = _length(scene)
    half = end // 2

    def native():
        return use_modules(path, modules)

    play, first, before = _march(build, half, native())
    to_python = play.fork(build)
    _, second, after = _march(play, end, native())
    origin, _, _ = _march(build, half, nullcontext())
    to_native = origin.fork(build)
    split = next((i for i, (tick, _) in enumerate(expected) if tick > half), len(expected))
    checks = {
        "native": first_difference(expected, first + second),
        "native, then Python": first_difference(expected[split:], _march(to_python, end, nullcontext())[1]),
        "Python, then native": first_difference(expected[split:], _march(to_native, end, native())[1]),
    }
    merged = {name: _merge(before[name], after[name]) for name in before}
    missing = uncovered(scene, modules, merged)
    differences = {k: v for k, v in checks.items() if v}
    return dict(scene=scene, engine=engine, ticks=len(expected), ok=not differences and not missing,
                differences=differences, uncovered=missing,
                kernels={k: v for k, v in merged.items() if v["enabled"]})


def _merge(a, b):
    out = dict(a, backend="rust" if "rust" in (a["backend"], b["backend"]) else "python")
    for key in ("calls", "completed", "fallback"):
        out[key] = {k: a[key].get(k, 0) + b[key].get(k, 0) for k in sorted({*a[key], *b[key]})}
    return out


def pairs(scenes=None, engines=None):
    """The runs that have something to show: a single module only where it is needed."""
    return [(s, e) for s in scenes or SCENES for e in engines or ENGINES
            if e == "all" or any(name in NEEDS[s] for name in ENGINES[e])]


def check(path, *, scenes=None, engines=None, jobs=1):
    scenes, chosen = tuple(scenes or SCENES), pairs(scenes, engines)
    # Fresh processes: no engine, cache or library is shared between runs.
    with ProcessPoolExecutor(jobs, mp_context=get_context("spawn")) as pool:
        base = dict(zip(scenes, pool.map(reference, scenes)))
        tasks = [pool.submit(compare, str(path), s, e, base[s][0]) for s, e in chosen]
        runs = [task.result() for task in tasks]
    # Only the full set of scenes is meant to reach every function.
    idle = unused(runs) if set(scenes) == set(SCENES) and "all" in (engines or ENGINES) else None
    source = provenance(path)
    ok = bool(runs) and all(r["ok"] for r in runs) and not idle and not source["library"]["problems"]
    return dict(schema=SCHEMA, ok=ok, unused=idle, provenance=source,
                scenes={s: dict(ticks=len(rows), final=final, proof=sorted(facts))
                        for s, (rows, facts, final) in base.items()}, runs=runs)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument("library", type=Path, help="absolute path of a library you built from sim/native")
    cli.add_argument("--scene", action="append", choices=SCENES)
    cli.add_argument("--engine", action="append", choices=ENGINES)
    cli.add_argument("--jobs", type=int, default=2, help="processes at once")
    cli.add_argument("--output", type=Path, help="new JSON file")
    args = cli.parse_args(argv)
    if not args.library.is_absolute() or not args.library.is_file():
        cli.error("library must be an absolute path to a local file")
    if args.jobs < 1:
        cli.error("expected at least one process")
    body = check(args.library, scenes=args.scene, engines=args.engine, jobs=args.jobs)
    text = json.dumps(body, indent=2, sort_keys=True, ensure_ascii=False)
    if args.output:
        with args.output.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(text + "\n")
    for run in body["runs"]:
        print("ok  " if run["ok"] else "FAIL", run["scene"], run["engine"], f"{run['ticks']} ticks",
              *(f"{k}: tick {v['tick']} {v['parts']}" for k, v in run["differences"].items()),
              *(f"uncovered {name}" for name in run["uncovered"]))
    for text in body["provenance"]["library"]["problems"]:
        print("FAIL", text)
    for name in body["unused"] or ():
        print("FAIL never entered:", name)
    if not args.output:
        print(text)
    return 0 if body["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
