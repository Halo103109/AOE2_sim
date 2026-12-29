"""Measure local path invalidation and worker access in four offline variants."""
from __future__ import annotations

from argparse import ArgumentParser
import json
from math import dist
from pathlib import Path

from sim import Grid, Order, Slot, World, converted
from sim.economy import audit
from sim.rules import RESOURCES, digest
from sim.settlement import Governor

from .behavior_profile import VARIANTS, _opening


def _march(rules, book, houses):
    barrier = "." * 20 + "#" + "." * 19
    w = World(Grid([barrier] * 30 + ["." * 40] * 10), [Slot(1, 1), Slot(2, 2)],
              seed=1, hz=4, limit_s=900, rules=rules, systems=book["systems"])
    ids = [w.spawn(1, "knight", (4.5 + i % 4 * 1.5, 4.5 + i // 4 * 1.5)) for i in range(12)]
    # Count only the knights' planning layer. Never replace Grid.route globally.
    layer = w.routes[1]
    route, calls = layer.route, 0

    def counted(*args, **kw):
        nonlocal calls
        calls += 1
        return route(*args, **kw)

    layer.route = counted
    receipts = w.issue({1: [Order(k, "move", point=(34.5, 6.5)) for k in ids]})
    if len(receipts) != len(ids) or any(error for _, _, error in receipts):
        raise ValueError("the knight move commands were not accepted")
    track = []
    for tick in range(160):
        if houses and tick in (8, 12, 16):
            w.spawn(1, "house", (tick - 5., 37.))
        w.step()
        track.append([w.units[k].pos for k in ids])
    audit(w)
    return dict(calls=calls, track=digest(track), state=w.checksum()), track


def _knights(rules, book):
    quiet, a = _march(rules, book, False)
    built, b = _march(rules, book, True)
    gaps = [max(map(dist, x, y)) for x, y in zip(a, b)]
    return dict(quiet=quiet, built=built, first_difference=next(
        (tick for tick, gap in enumerate(gaps, 1) if gap), None), maximum_gap=max(gaps))


def _wood(rules, book, obstacle):
    rows = [list("." * 48) for _ in range(30)]
    if obstacle in ("closed", "gap"):
        for y in range(4, 11):
            for x in range(16, 23):
                if obstacle == "gap" and (x, y) == (22, 7):
                    continue
                if x in (16, 22) or y in (4, 10):
                    rows[y][x] = "#"
    rows = ["".join(row) for row in rows]
    # This fixture uses the legacy tie break (facing=0) for the first seat.
    seats = [Slot(1, cap=60), Slot(2, cap=60, facing=-1)]
    w = World(Grid(rows), seats, rules=rules, systems=book["systems"], trace=True, hz=2, limit_s=2000)
    home, foe = (10, 15), (45, 28)
    w.spawn(1, "town_center", home)
    house = w.spawn(2, "house", foe)
    near = w.resource("wood", (19.5, 7.5), 400)
    far = w.resource("wood", (30.5, 22.5), 400)
    crew = [w.spawn(1, "villager", (14.5, 13.5 + i)) for i in range(3)]
    # Both sites are visible to the policy, including the inaccessible one.
    for pos in ((19.5, 8.7), (32.5, 22.5)):
        w.spawn(1, "scout", pos)
    observer = w.spawn(1, "scout", (43.5, 26.5)) if obstacle == "known" else None
    w.step()
    if observer:
        # Reveal the distant house before the workers leave. Then remove the observer.
        w.observe(1)
        w.kill(w.units[observer], 0)
    bot = Governor(rows, rules, book, "balanced", home, [foe], 60, 1)
    track, seen = [], 1 if observer and house in w.players[1].visible else None
    for step in range(600):
        if step % 6 == 0:
            w.issue({1: bot(w.observe(1))})
        w.step()
        if seen is None and house in w.players[1].visible:
            seen = w.tick
        track.append([w.units[k].pos for k in crew])
    audit(w)
    index = RESOURCES.index("wood")
    ledger = w.players[1].totals
    deliveries = [(e["tick"], e["actor"], e["amount"]) for e in w.events
                  if e["event"] == "delivery" and e["actor"] in crew and e["resource"] == "wood"]
    delivered = ledger.get("delivered", (0,) * 4)[index]
    if delivered != sum(row[2] for row in deliveries):
        raise ValueError("the worker deliveries differ from the wood ledger")
    result = dict(deliveries=len(deliveries), delivered=delivered, delivery_ticks=[d[0] for d in deliveries],
                  chronology=digest(deliveries), collected=ledger.get("collected", (0,) * 4)[index],
                  held=sum(u.cargo for u in w.units.values() if u.owner == 1 and u.cargo_kind == "wood"),
                  near=w.nodes[near].amount, far=w.nodes[far].amount, blocked=[w.units[k].blocked for k in crew],
                  track=digest(track), house_seen=seen, cutoff=w.tick)
    if result["collected"] != 800 - result["near"] - result["far"]:
        raise ValueError("the wood nodes and the collection ledger disagree")
    # Keep the one-second follow-up separate from the fixed 300 s sample.
    length = len(w.events)
    w.issue({1: bot(w.observe(1))})
    for _ in range(w.hz):
        w.step()
    audit(w)
    result["delivered_after_1s"] = w.players[1].totals.get("delivered", (0,) * 4)[index]
    result["follow_up_ticks"] = [e["tick"] for e in w.events[length:]
                                 if e["event"] == "delivery" and e["actor"] in crew and e["resource"] == "wood"]
    return result, track


def _checks(cases):
    original = cases["baseline"]
    quiet = original["knights"]["quiet"]["track"]
    for name, case in cases.items():
        knights, woods = case["knights"], case["woods"]
        local = name in ("navigation", "combined")
        access = name in ("gather_access", "combined")
        yield name + ".control", knights["quiet"]["track"] == quiet and knights["quiet"]["calls"] == 12
        yield name + ".construction", (knights["built"]["calls"] == (12 if local else 48)
                                        and knights["first_difference"] == (None if local else 9)
                                        and (knights["built"]["track"] == quiet) == local)
        closed = woods["closed"]
        if access:
            success = (closed["deliveries"] >= 10 and closed["delivered"] > 0 and closed["far"] < 400
                       and not any(closed["blocked"]))
        else:
            success = closed["delivered"] == 0 and closed["far"] == 400 and all(closed["blocked"])
        yield name + ".closed", closed["near"] == 400 and success
        for path in ("open", "gap", "known"):
            yield name + "." + path, woods[path]["delivered"] > 0 and woods[path]["far"] == 400
        yield name + ".scouted", (woods["known"]["house_seen"] == 1
                                   and woods["known"]["chronology"] == original["woods"]["known"]["chronology"])
        if access:
            # Compare gather_access at fixed navigation. The navigation switch
            # itself can affect delivery timing, reported separately below.
            control = cases["navigation" if local else "baseline"]
            for path in ("open", "gap", "known"):
                yield name + "." + path + ".unchanged", woods[path] == control["woods"][path]


def compare(pair):
    """Reproduce the legacy behavior as well as testing its two independent fixes."""
    cases, control_tracks, changes = {}, {}, {}
    for name in VARIANTS:
        book, identity = _opening(pair, name)
        woods = {}
        for path in ("closed", "gap", "open", "known"):
            row, track = _wood(pair.rules, book, path)
            woods[path] = row
            if name == "baseline":
                control_tracks[path] = track
            elif row != cases["baseline"]["woods"][path]:
                baseline = cases["baseline"]["woods"][path]
                first = next((t for t, (a, b) in enumerate(zip(control_tracks[path], track, strict=True), 2)
                              if a != b), None)
                changes[name + "." + path] = dict(first_position_difference=first,
                                                 deliveries=row["deliveries"] - baseline["deliveries"],
                                                 delivered=row["delivered"] - baseline["delivered"],
                                                 held=row["held"] - baseline["held"])
        cases[name] = dict(identity=identity, knights=_knights(pair.rules, book), woods=woods)
    checks = dict(_checks(cases))
    return dict(schema="sim.research.behavior.matrix.v1", training_eligible=False, calibrated=False,
                cases=cases, checks=checks, wood_changes=changes, ok=all(checks.values()))


def main(argv=None):
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--profiles", type=Path, help="directory containing live-v1")
    parser.add_argument("--output", type=Path, help="new JSON file, default stdout")
    opts = parser.parse_args(argv)
    try:
        result = compare(converted.load("match", opts.profiles))
        data = json.dumps(result, sort_keys=True, indent=2, allow_nan=False)
        if opts.output is None:
            print(data)
        else:
            with opts.output.open("x", encoding="utf8") as file:
                file.write(data + "\n")
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
