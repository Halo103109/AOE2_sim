"""Compare the native research kernels with Python on short public fixtures.

    python -E -S -B -m sim.native.research_check /absolute/path/to/library

Every case runs twice from the same input, plain and with ``use_research``. State,
rule tables, events, receipts and observations must match at every tick, including
``int`` against ``float``. The report counts real native calls and names every
fallback. It says nothing about speed.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager, nullcontext
from copy import deepcopy
from dataclasses import asdict
import json
from pathlib import Path
from random import Random
import sys

from ..economy import audit
from ..map import Grid
from ..match import Match, openings, setup
from ..model import Order, Slot
from ..progression import reachable_items
from ..rules import Rules
from ..session import Session
from ..world import World
from . import use_native
from .research import _CURRENT, ATTRIBUTES, use_research

STOCK = (4000, 4000, 4000, 4000)
STANDARD = Path(__file__).parents[1] / "standard.json"
COMBINED = Path(__file__).parents[1] / "combined.json"


def rules():
    """The bundled public rules plus made-up upgrades, triggers and paired classes."""
    raw = Rules.load(STANDARD).export()
    raw["label"] = "research-fixture"
    for tech in raw["techs"].values():
        tech["seconds"] = min(tech["seconds"], 4)
    types, techs = raw["types"], raw["techs"]
    for spec in types.values():
        if not spec["footprint"]:
            spec["seconds"] = min(spec["seconds"], 5)
    # Two ranks of one line, like the catalog objects 1258 and 35.
    types["ram"].update(age=2, seconds=3)
    types["battering_ram"] = dict(types["ram"], age=3, attack=19, hp=types["ram"]["hp"] + 25, pop=2)
    types["arbalest"] = dict(types["crossbowman"], age=4, hp=types["crossbowman"]["hp"] + 5)
    types["knight"].update(attacks=[[4, 10], [11, 0]], armors=[[4, 2], [3, 2.5], [8, 0]])
    types["archer"].update(attacks=[[3, 4], [27, 3]], armors=[[4, 0], [3, 0]])
    techs["capped_ram"] = dict(producer="workshop", age=3, seconds=2, cost=[300, 0, 0, 0],
                               conversions=[["ram", "battering_ram"]])
    techs["arbalests"] = dict(producer="range", age=4, seconds=2, cost=[350, 0, 300, 0],
                              requires=["crossbows"], conversions=[["crossbowman", "arbalest"]])
    raw["civilizations"].update(
        no_line=dict(disabled=["crossbowman", "battering_ram", "scale"], rates={"gold": 1.15}),
        triggered=dict(free_housing=True, starting_supplies={"farm": 300},
                       replacements={"militia": "spearman"},
                       effects=[dict(targets=["group:archer"], add={"reach": 1}, multiply={"hp": 1.1})],
                       on_research={
                           "forging": [dict(targets=["group:cavalry", "knight"], add={"hp": 7})],
                           "crossbows": [dict(targets=["arbalests", "scale"], multiply={"seconds": .5},
                                              cost={"food": 0, "gold": .33}),
                                         dict(targets=["villager"], multiply={"work_multiplier": 1.1})]}))
    return Rules.from_dict(raw)


def world(profile, slots, *, seed=5):
    return World(Grid.plain(40, 30), slots, seed=seed, hz=4, trace=True, rules=profile)


def _base(w, seat, x):
    """A town with every research building. Returns ids by type name."""
    out, rows = {}, ("town_center", "smith", "barracks", "range", "stable", "workshop", "mill",
                     "lumber_camp", "university", "house", "house", "house")
    for i, kind in enumerate(rows):
        spec = w.rules.types[kind]
        half = .5 if spec.footprint % 2 else 0
        out[kind] = w.spawn(seat, kind, (x + 5 * (i % 3) + half, 3 + 6 * (i // 3) + half))
    return out


def contention(profile):
    """Same-tick rivals for one technology and one stock, then stale and repeated orders."""
    w = world(profile, [Slot(1, age=2, stock=(330, 0, 60, 0)), Slot(2, age=2, stock=STOCK)])
    a, b = _base(w, 1, 4), _base(w, 2, 24)
    smith = w.spawn(1, "smith", (18.5, 24.5))
    site = w.spawn(1, "smith", (4.5, 27.5), foundation=True)
    order = lambda actor, item: Order(actor, "research", item=item)
    yield w, {1: [order(a["smith"], "forging"), order(smith, "forging"), order(smith, "fletching"),
                  order(a["smith"], "scale"), order(site, "scale"), order(a["town_center"], "feudal"),
                  order(a["smith"], "nothing"), order(a["smith"], "knight"), order(a["mill"], "scale")],
              2: [order(b["smith"], n) for n in ("scale", "forging", "fletching")]
              + [order(b["town_center"], "castle_age"), order(b["town_center"], "castle_age")]
              + [Order(b["barracks"], "train", item="militia") for _ in range(6)]
              + [order(b["barracks"], "pikes")]}
    yield 1, {1: [Order(smith, "cancel"), Order(a["smith"], "cancel"), order(smith, "forging")]}
    yield 4, {2: [order(b["smith"], "scale"), order(b["town_center"], "wheelbarrow")]}
    w.kill(w.units[smith], None, "fixture")     # a site lost during its research
    yield 6, {1: [order(a["smith"], "forging"), order(a["smith"], "forging")]}
    yield 24, {1: [order(a["smith"], "forging")], 2: [order(b["town_center"], "castle_age")]}
    yield 26, {}


def civilizations(profile):
    """Disabled items and triggers belong to one seat and never reach its ally."""
    w = world(profile, [Slot(1, team=1, age=3, stock=STOCK, civ="no_line"),
                        Slot(2, team=1, age=3, stock=STOCK, civ="triggered"),
                        Slot(3, team=2, age=3, stock=STOCK, techs=("loom",))])
    sites = {1: _base(w, 1, 4), 2: _base(w, 2, 24)}
    w.spawn(3, "town_center", (36, 26))
    for seat in (1, 2):
        for i, kind in enumerate(("archer", "knight", "ram", "villager", "militia", "crossbowman")):
            if kind not in w.players[seat].disabled:
                w.spawn(seat, kind, (4 + 20 * (seat - 1) + i, 28.5))
    names = dict(smith=("scale", "forging", "fletching"), range=("crossbows",), workshop=("capped_ram",),
                 town_center=("loom", "wheelbarrow", "hand_cart"), stable=("bloodlines",))
    yield w, {seat: [Order(at[kind], "research", item=n) for kind, items in names.items() for n in items]
              for seat, at in sites.items()}
    yield 5, {seat: [Order(at["town_center"], "research", item="hand_cart")] for seat, at in sites.items()}
    yield 20, {2: [Order(sites[2]["smith"], "research", item="scale")]}
    yield 24, {}


def upgrades(profile):
    """Wounded, moving, queued and unfinished objects through three conversions."""
    w = world(profile, [Slot(1, age=3, stock=STOCK), Slot(2, age=4, stock=STOCK, civ="triggered")])
    for seat, x in ((1, 4), (2, 24)):
        at = _base(w, seat, x)
        units = [w.spawn(seat, kind, (x + i, 28.25), hp=hp) for i, (kind, hp) in enumerate(
            (("archer", 7), ("archer", .5), ("crossbowman", 13.25), ("ram", 101), ("ram", None),
             ("battering_ram", 60), ("spearman", 11), ("skirmisher", 29)))]
        w.spawn(seat, "range", (x + 12.5, 27.5), foundation=True)
        orders = [Order(units[0], "move", point=(x + 8.0, 15.0))]
        orders += [Order(at["range"], "research", item="crossbows"),
                   Order(at["workshop"], "research", item="capped_ram"),
                   Order(at["barracks"], "research", item="pikes")]
        orders += [Order(at[site], "train", item=kind) for site, kind in
                   (("range", "archer"), ("range", "skirmisher"), ("workshop", "ram"), ("barracks", "spearman"))]
        yield (w if seat == 1 else 0), {seat: orders}
    sites = {u.owner: u.id for u in w.units.values() if u.kind == "range" and not u.builders_needed}
    yield 5, {2: [Order(sites[2], "research", item="elite_skirm"),
                  Order(sites[2], "research", item="arbalests")]}
    yield 30, {}


CASES = dict(contention=contention, civilizations=civilizations, upgrades=upgrades)
# Receipts, events and final units that prove a case still happens.
EXPECTED = dict(
    contention={"accepted", "queue_unavailable", "unknown_or_outdated_tech", "duplicate_tech", "locked",
                "resources", "researched", "cancelled", "interrupted"},
    civilizations={"accepted", "locked", "duplicate_tech", "researched", "crossbowman", "archer", "ram",
                   "battering_ram"},
    upgrades={"accepted", "researched", "trained", "arbalest", "battering_ram", "pikeman",
              "elite_skirmisher"})


def tables(p):
    """Everything research changes for a seat. ``repr`` keeps 6 and 6.0 apart, and the order."""
    return repr((p.types, p.definitions, p.rates, p.supplies, p.aliases, sorted(p.disabled),
                 p.extra_housing, p.age, p.techs, p.pop, p.housing, p.reserved, p.stock))


def frame(w, cursor):
    return dict(state=w.checksum(), events=repr(w.events[cursor:]),
                units=repr([asdict(u) for u in w.units.values()]),
                rules={k: tables(p) for k, p in w.players.items()},
                views={k: repr(w.observe(k)) for k in w.players})


def batches(orders):
    """The engine takes one order per actor in a batch. Later ones follow in the same tick."""
    out = []
    for seat, items in orders.items():
        used = Counter()
        for order in items:
            if used[order.actor] == len(out):
                out.append({})
            out[used[order.actor]].setdefault(seat, []).append(order)
            used[order.actor] += 1
    return out


def play(case, profile, seen):
    """Yield one comparable frame per tick, and the receipts of every batch."""
    script = case(profile)
    w, orders = next(script)
    while True:
        for batch in batches(orders):
            receipts = w.issue(batch)
            seen.update(row[2] or "accepted" for row in receipts)
            yield {"receipts": repr(receipts)}
        try:
            until, orders = next(script)
        except StopIteration:
            seen.update(e["event"] for e in w.events)
            seen.update(u.kind for u in w.units.values())
            return
        while w.time < until:
            cursor = len(w.events)
            w.step()
            yield frame(w, cursor)
        audit(w)


def same(left, right, where):
    if left != right:
        fields = [k for k in left if left[k] != right.get(k)] if isinstance(left, dict) else []
        raise AssertionError(f"Python and native research differ in {where} {fields}")


def lockstep(case, profile, kernel):
    """``kernel()`` is entered only around the native side of each step."""
    seen, count = Counter(), 0
    plain, native = play(case, profile, seen), play(case, profile, Counter())
    while True:
        left = next(plain, None)
        with kernel():
            right = next(native, None)
        same(left, right, f"{case.__name__} frame {count}")
        if left is None:
            if missing := EXPECTED[case.__name__] - seen.keys():
                raise AssertionError(f"{case.__name__} no longer covers {sorted(missing)}")
            return count
        count += 1


def outcome(call):
    try:
        return repr(call())
    except (ValueError, KeyError, OverflowError) as exc:
        return f"{type(exc).__name__}: {exc}"


def random_rules(rng):
    """Random but valid modifiers on public definitions. Some break the rules on research."""
    raw = rules().export()
    raw["label"] = "random-research"
    number = lambda: rng.choice((rng.randint(-3, 9), round(rng.uniform(-2, 9), 3)))
    stats = [a for a in ATTRIBUTES if a not in ("work_multiplier", "accuracy", "shots", "seconds")]

    def effect():
        targets = rng.sample(("group:archer", "archer", "knight", "group:cavalry", "ram", "scale"), 2)
        if "scale" in targets:
            return dict(targets=targets, cost={rng.choice(("food", "gold")): round(rng.uniform(0, 2), 2)})
        return dict(targets=targets, add={rng.choice(stats): number()},
                    multiply={rng.choice(stats): round(rng.uniform(.6, 1.7), 3)})

    for name in ("forging", "scale", "bloodlines", "loom"):
        if rng.random() < .7:
            raw["techs"][name]["effects"] = [effect() for _ in range(rng.randint(1, 3))]
    raw["civilizations"]["random"] = dict(effects=[effect()], on_research={"fletching": [effect()]},
                                          rates={"wood": round(rng.uniform(.5, 2), 3)})
    return Rules.from_dict(raw)


def sweep(kernel, *, seed=59, documents=40, orders=6):
    """Profiles and reachable items over random research orders. Errors must match too."""
    rng, count = Random(seed), Counter()
    book = [Rules.load(), Rules.load(STANDARD), rules()]
    while len(book) < documents:
        try:
            book.append(random_rules(rng))
        except (ValueError, OverflowError):     # refused by Rules itself, before any research
            count["rejected_documents"] += 1
    for profile in book:
        civs = ("", *profile.civilizations)
        for civ in civs:
            for _ in range(orders):
                techs = tuple(rng.sample(sorted(profile.techs), rng.randint(0, len(profile.techs))))
                if rng.random() < .1 and techs:
                    techs += techs[:1]
                left = outcome(lambda: profile.profile(civ, techs))
                with kernel():
                    right = outcome(lambda: profile.profile(civ, techs))
                same(left, right, f"profile {civ!r} {techs}")
                count["profiles"] += 1
                count["profile_errors"] += left.split(":")[0] in ("ValueError", "KeyError")
        for civ in civs:
            for age in (None, 1, 2, 3, 4):
                for water in (True, False):
                    args = dict(max_age=age, allow_water=water, start=("dock",) if water else ())
                    left = reachable_items(profile, civ, **args)
                    with kernel():
                        right = reachable_items(profile, civ, **args)
                    same(left, right, f"reach {civ!r} {args}")
                    count["reachable_sets"] += 1
    return dict(count)


def match(kernel, seconds):
    """A normal two-seat match with the built-in controllers."""
    options = dict(rules=Rules.load(STANDARD), book=openings(COMBINED))
    game = Match(strategies=("rush", "balanced"), limit_s=seconds, hz=2)
    sides = [setup(game, seed=17, reverse=False, trace=True, **options) for _ in range(2)]
    contexts, frames = (nullcontext, kernel), 0
    period = sides[0][0].ticks(game.interval)
    while sides[0][0].tick < sides[0][0].ticks(seconds) and sides[0][0].outcome is None:
        rows = []
        for (w, policies), context in zip(sides, contexts):
            with context():
                cursor, orders = len(w.events), {}
                if w.tick % period == 0:
                    orders = {k: tuple(fn(w.observe(k))) for k, fn in sorted(policies.items())}
                receipts = w.issue(orders) if orders else ()
                w.step()
            rows.append(dict(state=w.checksum(), events=repr(w.events[cursor:]), orders=repr(orders),
                             receipts=repr(receipts), rules={k: tables(p) for k, p in w.players.items()}))
        same(*rows, f"match tick {sides[0][0].tick}")
        frames += 1
    return frames


SCENARIO = dict(
    schema="sim.scenario.v1", map=dict(width=30, height=20), limit_s=60, hz=4,
    slots=[dict(id=1, age=3, stock=list(STOCK), civ="triggered"), dict(id=2, age=3, stock=list(STOCK))],
    units=[dict(label="range", owner=1, kind="range", pos=[5.5, 5.5]),
           dict(label="house", owner=1, kind="house", pos=[10, 10]),
           dict(label="home", owner=1, kind="town_center", pos=[15, 5]),
           dict(label="bow", owner=1, kind="archer", pos=[5.5, 9.5], hp=9),
           dict(label="other", owner=2, kind="town_center", pos=[25, 15])])


def sessions(profile, kernel):
    """Save during research, load and fork on the other backend, finish, and compare."""
    def start():
        return Session.scenario(deepcopy(SCENARIO), rules=profile, manual=(1, 2))

    def order(session, *items):
        """One order per tick, as the building accepts them."""
        site = next(u.id for u in session.observe(1).own if u.kind == "range")
        for verb, item in items:
            session.step({1: [Order(site, verb, item=item)], 2: []}, ticks=1)

    def finish(session):
        while session.time < 14:
            session.step({1: [], 2: []}, ticks=8)
        return session

    first = (("research", "crossbows"), ("train", "archer"), ("research", "crossbows"))
    ends, blobs = [], []
    for here, there in ((nullcontext, nullcontext), (kernel, nullcontext), (nullcontext, kernel),
                        (kernel, kernel)):
        with here():
            session = start()
            order(session, *first)
            blob = session.dumps()
        with there():
            loaded = Session.loads(blob)
            fork = loaded.fork()
            order(fork, ("cancel", ""), ("cancel", ""))
            ends.append((finish(loaded).checksum, finish(fork).checksum))
        blobs.append(blob)
    if len(set(ends)) != 1 or len(set(blobs)) != 1:
        raise AssertionError("saved sessions differ between Python and native research")
    kinds = Counter(u.kind for u in loaded.observe(1).own)
    if kinds["crossbowman"] != 2 or ends[0][0] == ends[0][1]:
        raise AssertionError(f"the session fixture did not finish its upgrade: {dict(kinds)}")
    return len(ends)


def check(library, *, seconds=240, documents=40):
    """Run every fixture. Raises on the first difference."""
    profile = rules()
    with use_native(library) as api:
        with use_research(api) as research:
            pass    # one handle collects the counters of every short block below

    @contextmanager
    def kernel():
        token = _CURRENT.set(research)
        try:
            yield research
        finally:
            _CURRENT.reset(token)

    result = dict(ticks={name: lockstep(case, profile, kernel) for name, case in CASES.items()})
    result["sweep"] = sweep(kernel, documents=documents)
    result["sessions"] = sessions(profile, kernel)
    result["match_ticks"] = match(kernel, seconds) if seconds else 0
    result["research"] = research.report()
    if set(research.fallbacks) - {"profile/invalid"}:
        raise AssertionError(f"unexpected fallbacks: {research.fallbacks}")
    if not all(research.completed.values()):
        raise AssertionError(f"a kernel never ran: {research.completed}")
    return dict(ok=True, **result)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    cli.add_argument("library", help="trusted absolute path of a library built from sim/native")
    cli.add_argument("--seconds", type=int, default=240, help="simulated length of the match, 0 to skip it")
    cli.add_argument("--documents", type=int, default=40, help="rule documents in the random sweep")
    args = cli.parse_args(argv)
    print(json.dumps(check(args.library, seconds=args.seconds, documents=args.documents), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
