"""Matched post-release motion probes for single, direct-fire weapons."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from math import ceil
from pathlib import Path

from . import Grid, Order, Rules, Slot, World, output
from .combat import can_fire
from .rules import integer, number


def _command(world, seat, command):
    (_, _, error), = world.issue({seat: [command]})
    if error:
        raise ValueError(f"probe command failed: {error}")


def _release(rules, kind, target, gap, hz, seed, settings):
    """Place by edge-to-edge gap. No pursuit, techs or pre-release displacement."""
    attacker, victim = rules.types[kind], rules.types[target]
    if (victim.speed <= 0 or attacker.footprint or victim.footprint
            or attacker.medium != victim.medium or not attacker.projectile
            or attacker.shots != 1 or attacker.needs_crew):
        raise ValueError("need a single-shot unit and a mobile target on the same terrain")
    distance = attacker.radius + victim.radius + number(gap, .000001)
    width = 24 + ceil(distance)
    grid = Grid.plain(width, 24, water_y=0 if victim.medium == "water" else None)
    w = World(grid, [Slot(1), Slot(2)], rules=rules, hz=hz, seed=seed, systems=settings)
    a = w.spawn(1, kind, (10, 12))
    b = w.spawn(2, target, (10 + distance, 12))
    if not can_fire(w.units[a], w.units[b], w.spec(w.units[a]), w.spec(w.units[b])):
        raise ValueError(f"{kind} cannot fire on {target} at gap {gap}")
    _command(w, 1, Order(a, "attack", w.contact_id(1, b)))
    for _ in range(2 + w.ticks(attacker.windup)):
        w.step()
        if w.shots:
            break
    if len(w.shots) != 1 or w.shots[0].source != a:
        raise ValueError("could not isolate one release")
    _command(w, 1, Order(a, "idle"))
    return w, a, b


def _branches(w, a, b):
    shot, = w.shots
    x, y = w.units[b].pos
    paths = {"still": None, "toward": (2, y), "away": (w.grid.width - 2, y),
             "cross_a": (x, 2), "cross_b": (x, w.grid.height - 2)}
    if w.spec(w.units[b]).speed * (shot.due - w.tick) / w.hz >= 10:
        raise ValueError("flight too long for straight paths on this probe map")
    hits = {}
    for name, point in paths.items():
        branch = w.fork()
        if point:
            _command(branch, 2, Order(b, "move", point=point))
        while branch.shots and branch.tick < shot.due and branch.outcome is None:
            branch.step()
        if branch.shots or branch.counts["fire"] != 1:
            raise ValueError("another volley or interrupted flight contaminated the branch")
        hits[name] = any(e["event"] == "damage" and e["actor"] == a and e["target"] == b
                         and e["damage"] > 0 for e in branch.events)
    return hits


def compare(rules, kind, target, gap, hz, *, seed=0, count=32, spread=.75):
    """Use the same shot RNG in both engines. Each shot has five dependent branches."""
    integer(seed)
    integer(hz, 1)
    integer(count, 1)
    number(spread, .000001)
    systems = {"timing": {}, "projectiles": {"default": {"spread": spread}}}
    rows = {}
    common = []
    for name, options in (("legacy", None), ("swept", systems)):
        totals, different, rolls = Counter(), 0, []
        for trial in range(seed, seed + count):
            w, a, b = _release(rules, kind, target, gap, hz, trial, options)
            if options:
                launch, = (e for e in w.events if e["event"] == "launch")
                rolls.append(launch["accurate"])
            else:
                rolls.append(w.shots[0].damage > 0)
            hits = _branches(w, a, b)
            totals.update({k: int(v) for k, v in hits.items()})
            different += len({v for k, v in hits.items() if k != "still"}) > 1
        if common and rolls != common:
            raise ValueError("legacy and swept releases used different accuracy draws")
        common = rolls
        rows[name] = {"damage_branches": dict(totals), "motion_disagreements": different}
    return {"shooter": kind, "target": target, "gap": gap, "hz": hz, "first_seed": seed,
            "releases_per_mode": count, "accurate": sum(common), "spread": spread, **rows}


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--rules", type=Path)
    cli.add_argument("--shooters", nargs="+", default=["archer"])
    cli.add_argument("--target", default="knight")
    cli.add_argument("--gap", type=float, nargs="+", default=[3.5])
    cli.add_argument("--hz", type=int, nargs="+", default=[10])
    cli.add_argument("--seed", type=int, default=0)
    cli.add_argument("--count", type=int, default=32)
    cli.add_argument("--spread", type=float, default=.75, help="synthetic miss disk radius in tiles")
    output.options(cli)
    args = cli.parse_args(argv)
    try:
        if args.output and args.output.exists():
            raise FileExistsError(args.output)
        rules = Rules.load(args.rules)
        results = [compare(rules, shooter, args.target, gap, hz, seed=args.seed,
                           count=args.count, spread=args.spread)
                   for shooter in args.shooters for gap in args.gap for hz in args.hz]
        report = dict(schema="sim.motion.v1", calibrated=False, rules=rules.fingerprint,
                      directions_share_launch=True, rows=results)
        output.emit(args, "motion", json.dumps(report, indent=2, allow_nan=False))
    except (KeyError, OSError, ValueError, TypeError) as exc:
        cli.error(str(exc))


if __name__ == "__main__":
    main()
