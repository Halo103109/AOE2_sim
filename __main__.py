"""CLI for standalone simulation. No game, notebooks or external Python libraries required."""
import argparse
from dataclasses import asdict
import json
from pathlib import Path

from .arena import Arena, Army, TACTICS, TERRAINS, play, series
from .rules import Rules
from .scenario import reset
from .run import run


def parser():
    cli = argparse.ArgumentParser(prog="python -m sim", description=__doc__)
    commands = cli.add_subparsers(dest="command", required=True)
    catalog = commands.add_parser("list", help="show the loaded unit types and research options")
    scenario = commands.add_parser("scenario", help="run a JSON scenario with explicit opening orders")
    scenario.add_argument("file", type=Path)
    scenario.add_argument("--seed", type=int)
    arena = commands.add_parser("arena", help="pit two formations against each other")
    for side in ("left", "right"):
        arena.add_argument("--"+side, required=True, help="e.g. knight:4,crossbowman:6")
        arena.add_argument("--"+side+"-ai", choices=TACTICS, default="charge")
        arena.add_argument("--"+side+"-tech", help="comma separated starting technologies")
    arena.add_argument("--terrain", choices=TERRAINS, default="auto")
    arena.add_argument("--distance", type=float, default=12, help="distance between front ranks, in tiles")
    arena.add_argument("--gap", type=int, default=3, help="choke width in tiles")
    arena.add_argument("--jitter", type=float, default=0, help="random formation offset in [0, 0.45]")
    arena.add_argument("--pairs", type=int, help="number of seeds, two physical orientations each")
    arena.add_argument("--seed", type=int, default=0)
    arena.add_argument("--seconds", type=int, default=180)
    arena.add_argument("--hz", type=int, default=4)
    arena.add_argument("--interval", type=float, default=1, help="controller interval, seconds")
    for cmd in (catalog, arena, scenario):
        cmd.add_argument("--rules", type=Path, help="custom sim.rules.v1 profile")
        cmd.add_argument("--output", type=Path, help="write JSON to a new file")
    for cmd in (arena, scenario):
        cmd.add_argument("--trace", action="store_true", help="include event log for one run")
    return cli


def _army(args, name):
    techs = getattr(args, name+"_tech")
    return Army(getattr(args, name), getattr(args, name+"_ai"),
                tuple(t.strip() for t in techs.split(",")) if techs else ())


def execute(args):
    rules = Rules.load(args.rules)
    if args.command == "list":
        return dict(profile=rules.label, fingerprint=rules.fingerprint,
                    units=[asdict(t) for t in rules.types.values() if not t.footprint],
                    buildings=[s.name for s in rules.types.values() if s.footprint],
                    techs=list(rules.techs))
    if args.command == "arena":
        config = Arena(_army(args, "left"), _army(args, "right"),
                       distance=args.distance, terrain=args.terrain, limit_s=args.seconds, hz=args.hz,
                       interval=args.interval, gap=args.gap, jitter=args.jitter)
        if args.pairs is not None:
            if args.trace:
                raise ValueError("use --trace for a single run")
            return series(config, seed=args.seed, repeats=args.pairs, rules=rules)
        return play(config, seed=args.seed, rules=rules, trace=args.trace)
    w = reset(args.file, seed=args.seed, rules=rules, trace=args.trace)
    result = run(w)
    result["mode"] = "scenario"
    if args.trace:
        result["trace"] = w.events
    return result


def main(argv=None):
    cli = parser()
    args = cli.parse_args(argv)
    try:
        if args.output and args.output.exists():
            raise FileExistsError(args.output)
        result = execute(args)
        out = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            with args.output.open("x", encoding="utf8", newline="\n") as handle:
                handle.write(out + "\n")
        else:
            print(out)
    except (ValueError, KeyError, TypeError, OSError) as error:
        cli.error(str(error))


if __name__ == "__main__":
    main()
