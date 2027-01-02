"""Short Feudal pressure controls. Only seat two runs the registered Standard AI.

An independent synthetic setup with no resource sites. No intervention after
setup. Keep these short observations separate from complete self-play matches.
"""
from argparse import ArgumentParser
from collections import Counter
from copy import deepcopy
from dataclasses import replace
from math import dist
import os

from sim import Grid, Order, Slot, World, accounting
from sim.economy import audit
from sim.match import Match
from sim.posture import PASSIVE
from sim.rules import digest
from sim.startup import ENGINE
from tools import standard_probe as sp
from tools.standard_combat import Evidence, emit, opportunities

# Distance between the barracks center and the line of passive scouts.
CASES = ((0, 7), (2, 7), (3, 7), (4, 7), (3, 4), (3, 2))
TICKS = 130
STOCK = (950, 800, 160, 150)  # food, wood, gold, stone


def setup(pair, package, arm, reverse, *, castle=False):
    sp.require(arm in ("before", "combat"), "unknown arm")
    ages = (3, 3) if castle else (2, 2)
    symbol = "castle-age-start" if castle else "feudal-age-start"
    cfg = Match(spacing=48, civs=("britons", "britons"), ages=ages, stock=STOCK, limit_s=5400)
    book = deepcopy(pair.options)
    book.pop("landscape", None)  # use exactly the same plain terrain for the public seat and World
    book["systems"]["posture"] = {}
    if castle:
        book["systems"]["building_guard"] = {}  # Isolate a visible exit from the older sight-loss fallback.
    if arm == "combat":
        book["systems"]["posture"]["return_fire"] = True
        book["systems"]["building_guard"] = {"castle_retarget": True}
    policy, period, _ = replace(package, approximate=True, gather=False).bind(
        cfg, 2, "standard", pair.rules, book=book, reverse=reverse, seed=771)
    sp.require(period == 2 and policy.shares_only and policy.allow_approximate, "schedule")
    sp.require({"difficulty-easy", symbol, "up-player-2", "briton-civ"} <= policy.script.defines,
               "Standard seat and age")
    return book, policy


def field(rules, book, n, spacing, reverse):
    sp.require((n, spacing) in CASES, "invalid layout")

    def pos(x, y):
        return (80 - x if reverse else x, y)

    face = -1 if reverse else 1
    slots = [Slot(k, age=2, civ="britons", cap=100, facing=face if k == 1 else -face, stock=STOCK)
             for k in (1, 2)]
    w = World(Grid.plain(80, 80), slots, hz=2, seed=771, limit_s=5400,
              rules=rules, systems=book["systems"], victory="conquest")
    w.spawn(1, "town_center", pos(16, 40))
    for i in range(5 - n):
        w.spawn(1, "villager", pos(14.5 + i, 43.5))
    scouts = [w.spawn(1, "scout", pos(55.5 - spacing, y)) for y in (39.5, 41.5, 40.5, 42.5)[:n]]
    w.spawn(2, "town_center", pos(64, 40))
    w.spawn(2, "barracks", pos(55.5, 40.5))
    w.spawn(2, "outpost", pos(49.5, 40.5))
    for y in (33, 47):
        for x in (68, 71, 74):
            w.spawn(2, "house", pos(x, y))
    for y in (36.5, 43.5):
        for i in range(8):
            w.spawn(2, "villager", pos(60.5 + i, y))
    rows = w.issue({1: [Order(uid, "stance", PASSIVE) for uid in scouts]})
    sp.require(len(rows) == n and not any(r[2] for r in rows), "passive control")
    return w, scouts, pos(64, 40)


def measure(rules, book, template, n, spacing, reverse):
    w, scouts, home = field(rules, book, n, spacing, reverse)
    ai = deepcopy(template)
    sp.require(ai.seat.home == home and ai.seat.grid.rows == w.grid.rows, "public map mismatch")
    view = w.observe(2)
    sp.require(view.pop == 16 and view.stock == STOCK and w.observe(1).pop == 5
               and sum(u.owner == 1 and u.kind == "scout" for u in view.visible) == n, "initial sight")
    data = Evidence(w)
    paid, ready, gaps = [], [], []
    rejected = Counter()
    first_count = first_hit = None
    for tick in range(TICKS):
        sp.require(w.outcome is None and w.tick == tick, "truncated sample")
        start = len(w.events)
        spent = {k: tuple(p.totals.get("spent", (0,) * 4)) for k, p in w.players.items()}
        opportunities(w, data.recruits, data.items)
        if tick % 2 == 0:
            orders = tuple(ai(w.observe(2)))
            if not tick:
                first_count = ai.strategic.get(214)
            rows = w.issue({2: orders})
            rejected.update(r[2] for r in rows if r[2])
            ai.acknowledge(tick, rows)
        w.step()
        audit(w)
        events = w.events[start:]
        data.settle(w, events, spent)
        for e in events:
            tag = e["event"]
            if tag == "queued" and e["item"] == "spearman":
                sp.require(tuple(e["cost"]) == (35, 25, 0, 0), "spear cost")
                paid.append(e["tick"])
            elif tag == "trained" and e["kind_name"] == "spearman":
                ready.append(e["tick"])
                u = w.units[e["target"]]
                live = [dist(u.pos, w.units[i].pos) for i in scouts if i in w.units]
                gaps.append(round(min(live), 3) if live else None)
            elif (tag == "damage" and e["actor"] in data.recruits and e["target"] in scouts
                  and e["damage"] > 0 and first_hit is None):
                first_hit = e["tick"]
    sp.require(accounting.summarize(w)["reconciliation"]["ok"], "accounting")
    return dict(scouts=n, spacing=spacing, reverse=reverse, sn214=first_count, paid=paid, trained=ready,
                distance=gaps, first_hit=first_hit, damage=data.items[2]["new/damage"],
                dead=sum(i not in w.units for i in scouts), rejected=rejected,
                range_ticks=data.items[2]["new/range_ticks"], trace=digest(w.events))


def main(argv=None):
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--arm", required=True, choices=("before", "combat"))
    parser.add_argument("--identify", action="store_true")
    args = parser.parse_args(argv)
    tag = dict(arm=args.arm, seed=771, difficulty="standard", approximate=True,
               training_eligible=False, calibrated=False, ticks=TICKS)
    try:
        pair, package, tree = sp.inputs()
        setups = [setup(pair, package, args.arm, reverse) for reverse in (False, True)]
        identity = digest([tag, CASES, STOCK, ENGINE, tree, pair.rules.fingerprint,
                           [(book, ai.script.digest, ai.catalog.digest) for book, ai in setups]])
        if args.identify:
            emit(**tag, identity=identity)
            return 0
        sp.pin(os.environ.get("EXPECTED_STANDARD_PRESSURE_ID"), identity, "unapproved setup")
        rows = [measure(pair.rules, book, ai, n, d, bool(k))
                for k, (book, ai) in enumerate(setups) for n, d in CASES]
        emit(**tag, identity=identity, rows=rows)
        return 0
    except Exception as exc:
        emit(**tag, error=str(exc) if isinstance(exc, sp.CheckFailed) else "input or execution")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
