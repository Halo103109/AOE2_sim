"""CLI for standalone simulation. No game, notebooks or external Python libraries required."""
import argparse
from contextlib import nullcontext
from dataclasses import asdict
import json
from pathlib import Path

from . import output as cli_output
from . import system_options
from . import wildlife as wildlife_mod
from .arena import Arena, Army, TACTICS, TERRAINS, play, series
from . import match
from .native.runtime import MODULES, NativeScope, parse_modules
from .rules import Rules
from .scenario import reset
from .run import run


def parser():
    cli = argparse.ArgumentParser(prog="python -m sim", description=__doc__, allow_abbrev=False)
    commands = cli.add_subparsers(dest="command", required=True)
    catalog = commands.add_parser("list", help="show the loaded unit types and research options", allow_abbrev=False)
    scenario = commands.add_parser("scenario", help="run a JSON scenario with explicit opening orders", allow_abbrev=False)
    scenario.add_argument("file", type=Path)
    scenario.add_argument("--seed", type=int)
    arena = commands.add_parser("arena", help="pit two formations against each other", allow_abbrev=False)
    for side in ("left", "right"):
        arena.add_argument("--" + side, required=True, help="e.g. knight:4,crossbowman:6")
        arena.add_argument("--" + side + "-ai", choices=TACTICS, default="charge")
        arena.add_argument("--" + side + "-civ", default="", help="civilization key in profile")
        arena.add_argument("--" + side + "-age", default=4, type=int)
        arena.add_argument("--" + side + "-tech", help="comma separated starting technologies")
    arena.add_argument("--terrain", choices=TERRAINS, default="auto")
    arena.add_argument(
        "--distance", type=float, default=12, help="distance between front ranks, in tiles"
    )
    arena.add_argument("--gap", type=int, default=3, help="choke width in tiles")
    arena.add_argument("--jitter", type=float, default=0, help="random formation offset in [0, 0.45]")
    arena.add_argument("--pairs", type=int, help="number of seeds, two physical orientations each")
    arena.add_argument("--seed", type=int, default=0)
    arena.add_argument("--seconds", type=int, default=180)
    arena.add_argument("--hz", type=int, default=4)
    arena.add_argument("--interval", type=float, default=1, help="controller interval, seconds")
    game = commands.add_parser("match", help="economy, development and combat from an opening", allow_abbrev=False)
    game.add_argument("--teams", default="-,-", help="comma-separated teams, '-' for solo")
    game.add_argument("--civs", help="one civilization per seat, '-' for neutral")
    game.add_argument("--ages", help="starting ages, one per seat")
    game.add_argument("--strategies", help="one plan per seat, e.g. rush,boom,balanced")
    game.add_argument("--terrain", choices=match.TERRAINS, default="open")
    game.add_argument("--openings", type=Path, help="sim.openings.v1 plan file")
    game.add_argument("--stock", help="starting food,wood,gold,stone")
    game.add_argument("--seed", type=int, default=0)
    game.add_argument("--seconds", type=int, default=3000)
    game.add_argument("--hz", type=int, default=2)
    game.add_argument("--interval", type=float, default=3)
    game.add_argument("--cap", type=int, default=100)
    game.add_argument("--spacing", type=int, default=36)
    game.add_argument("--rotation", type=int, default=0, help="cyclically move seats along the map")
    game.add_argument("--reverse", action="store_true", help="mirror initial map and armies")
    game.add_argument("--wildlife", nargs="?", const=wildlife_mod.DEMO_FLAG, metavar="PROFILE",
                      help="replace generic animal sites by separate animals: omit value or use "
                           "'demo'/'illustrative' for bundled demo, 'converted' for a fully verified "
                           "versioned release + opening, 'release_only' for an explicit verified-release "
                           "unverified-opening research run, or pass a versioned release directory / sim.wildlife.v1 file")
    for cmd in (arena, game):
        cmd.add_argument("--systems", type=Path, help="JSON mapping of optional sim.systems modules")
    for cmd in (catalog, arena, scenario, game):
        cmd.add_argument("--rules", type=Path, help="custom sim.rules.v1 profile")
        cli_output.options(cmd)
    for cmd in (arena, scenario, game):
        cmd.add_argument("--trace", action="store_true", help="include event log for one run")
        cmd.add_argument("--native-library", help="trusted local absolute path to source-matched aoes_native library")
        cmd.add_argument(
            "--native-modules",
            help="comma-separated subset of core,command,combat,research,economy,ai, or 'all' (requires --native-library)",
        )
    return cli


def _army(args, name):
    techs = getattr(args, name + "_tech")
    return Army(
        getattr(args, name),
        getattr(args, name + "_ai"),
        tuple(t.strip() for t in techs.split(",")) if techs else (),
        getattr(args, name + "_civ"),
        getattr(args, name + "_age"),
    )


def _apply_wildlife(book, rules, spec, pair=None):
    if spec is None:
        return book
    if pair is not None:
        from . import converted
        if spec is wildlife_mod.DEMO_FLAG or (isinstance(spec, str) and spec in wildlife_mod.DEMO_NAMES):
            return converted.wildlife_opening(pair, mode="illustrative")
        if spec == "converted":
            return converted.wildlife_opening(pair, mode="converted")
        if spec == "release_only":
            return converted.wildlife_opening(pair, mode="release_only")
        return converted.wildlife_opening(pair, source=spec, mode="converted")
    return wildlife_mod.opening(match.openings(book), spec, rules=rules)


def execute(args, *, pair=None):
    rules = Rules.load(args.rules)
    if args.command == "match":
        teams = tuple(None if t.strip() == "-" else int(t) for t in args.teams.split(","))
        plans = tuple(t.strip() for t in args.strategies.split(",")) if args.strategies else ()
        stock = tuple(int(n) for n in args.stock.split(",")) if args.stock else None
        config = match.Match(
            teams,
            plans,
            terrain=args.terrain,
            spacing=args.spacing,
            limit_s=args.seconds,
            hz=args.hz,
            interval=args.interval,
            cap=args.cap,
            stock=stock,
            rotation=args.rotation,
            ages=tuple(int(t) for t in args.ages.split(",")) if args.ages else (),
            civs=tuple("" if t.strip() == "-" else t.strip() for t in args.civs.split(","))
            if args.civs else (),
        )
        book = system_options.merge_openings(
            args.openings, system_options.load(getattr(args, "systems", None))
        )
        book = _apply_wildlife(book, rules, args.wildlife, pair=pair)
        return match.play(
            config,
            seed=args.seed,
            rules=rules,
            book=book,
            reverse=args.reverse,
            trace=args.trace,
        )
    if args.command == "list":
        return dict(
            profile=rules.label,
            fingerprint=rules.fingerprint,
            units=[asdict(t) for t in rules.types.values() if not t.footprint],
            buildings=[s.name for s in rules.types.values() if s.footprint],
            techs=list(rules.techs),
            civilizations=list(rules.civilizations),
        )
    if args.command == "arena":
        config = Arena(
            _army(args, "left"),
            _army(args, "right"),
            distance=args.distance,
            terrain=args.terrain,
            limit_s=args.seconds,
            hz=args.hz,
            interval=args.interval,
            gap=args.gap,
            jitter=args.jitter,
            systems=system_options.load(getattr(args, "systems", None)),
        )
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


def _open_native(args):
    lib = getattr(args, "native_library", None)
    mods = getattr(args, "native_modules", None)
    if lib is None:
        if mods is not None:
            raise ValueError("--native-modules requires --native-library")
        return None
    chosen = parse_modules(mods) if mods is not None else MODULES
    return NativeScope.open(lib, chosen, require_source_match=True)


def main(argv=None):
    cli = parser()
    args = cli.parse_args(argv)
    try:
        if args.output and args.output.exists():
            raise FileExistsError(args.output)
        scope = _open_native(args)
        from .converted import configured
        pair = configured("match" if args.command == "list" else args.command, args)
        with (scope.activate() if scope is not None else nullcontext()):
            result = execute(args, pair=pair if args.command == "match" else None)
        if scope is not None:
            result["native"] = scope.report(started=True)
        out = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)
        if args.command == "list" and not args.output and args.data_dir is None:
            print(out)
        else:
            cli_output.emit(args, args.command, out)
    except (ValueError, KeyError, TypeError, OSError, AttributeError, RuntimeError) as error:
        cli.error(str(error))


if __name__ == "__main__":
    main()
