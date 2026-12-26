"""Create, step, fork and verify an offline command recording."""
from __future__ import annotations

import argparse
from contextlib import nullcontext
from dataclasses import asdict
import json
from pathlib import Path
import sys

from . import Limits, Session
from .codec import decode, json_extra, read, require
from ..native.runtime import MODULES, NativeScope, parse_modules
from ..rules import integer


def _assign(session, spec):
    if spec is None:
        return
    if spec == "all":
        manual = session.seats
    elif spec == "none":
        manual = ()
    else:
        manual = [int(k) for k in spec.split(",")]
    session.control(manual=manual)


def _commands(value):
    require(isinstance(value, dict), "orders must map seat IDs to order lists")
    commands = {}
    for label, rows in value.items():
        k = integer(int(label), 1)
        require(str(k) == label and isinstance(rows, list), "invalid seat key or command list")
        commands[k] = rows
    return commands


def _step(session, args):
    _assign(session, args.manual)
    integer(args.steps, 1)
    if args.orders is not None:
        require(args.steps == 1, "give a list of batches instead of repeating commands")
        limits = Limits()
        raw = (decode(sys.stdin.buffer.read(limits.bytes+1), limits)
               if args.orders == "-" else read(args.orders, limits))
        items = raw if isinstance(raw, list) else [raw]
        require(items, "expected at least one batch")
        for item in items:
            session.step(_commands(item), ticks=args.ticks)
    else:
        for _ in range(args.steps):
            if session.done:
                break
            session.step({k: [] for k in session.required} if args.hold else {}, ticks=args.ticks)


def _init(args):
    config = args.config
    if args.left or args.right:
        require(args.mode == "arena" and config is None and args.left and args.right,
                "supply --left and --right together for an arena without --config")
        config = dict(left=args.left, right=args.right)
    require(args.mode == "match" or config is not None, "provide a game configuration")
    from ..converted import apply_systems, configured
    pair = configured(args.mode, args)
    if pair and args.mode != "match":
        if isinstance(config, Path):
            config = read(config, Limits())
        config = apply_systems(config, pair)
    game = Session.create(args.mode, {} if config is None else config, rules=args.rules,
                          seed=args.seed, reverse=args.reverse, interval=args.interval, book=args.book)
    _assign(game, args.manual)
    return game


def _print(value):
    print(json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(",", ":"),
                     default=json_extra))


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="action", required=True)
    new = commands.add_parser("new", help="start and save a game at step zero")
    new.add_argument("mode", choices=("match", "arena", "scenario"))
    new.add_argument("--config", type=Path, help="inline mode settings in a JSON file")
    new.add_argument("--left", help="arena shorthand such as knight:2")
    new.add_argument("--right", help="arena shorthand such as spearman:4")
    new.add_argument("--seed", type=int)
    new.add_argument("--reverse", action="store_true")
    new.add_argument("--interval", type=float, help="default seconds between decisions")
    new.add_argument("--rules", type=Path)
    new.add_argument("--book", type=Path)
    step = commands.add_parser("step", help="resume or branch into a NEW recording")
    show = commands.add_parser("show", help="one verified seat frame")
    replay = commands.add_parser("replay", help="verified seat frames as JSON lines")
    verify = commands.add_parser("verify", help="rebuild every step and compare all checkpoints")
    for sub in (step, show, replay, verify):
        sub.add_argument("input", type=Path)
        sub.add_argument("--expected", help="trusted content SHA-256 from save")
    for sub in (new, step):
        sub.add_argument("output", type=Path)
        sub.add_argument("--manual", help="select all, none, or comma-separated seat IDs")
    for sub in (show, replay):
        sub.add_argument("--seat", type=int, required=True)
    for sub in (show, step):
        sub.add_argument("--at", type=int, help="decision index, 0 for the initial position")
    step.add_argument("--ticks", type=int, help="override this batch duration, in physical ticks")
    step.add_argument("--steps", type=int, default=1, help="repeat native or explicitly held turns")
    group = step.add_mutually_exclusive_group()
    group.add_argument("--orders", help="JSON file, or - for stdin, containing one or more batches")
    group.add_argument("--hold", action="store_true", help="keep existing manual orders")
    for sub in (new, step, show, replay, verify):
        sub.add_argument("--native-library", help="trusted local absolute path to source-matched aoes_native library")
        sub.add_argument(
            "--native-modules",
            help="comma-separated subset of core,command,combat,research,economy,ai, or 'all' (requires --native-library)",
        )
    args = cli.parse_args(argv)
    try:
        if args.native_library is None:
            if args.native_modules is not None:
                raise ValueError("--native-modules requires --native-library")
            scope = None
        else:
            chosen = parse_modules(args.native_modules) if args.native_modules is not None else MODULES
            scope = NativeScope.open(args.native_library, chosen, require_source_match=True)
        with (scope.activate() if scope is not None else nullcontext()):
            if args.action == "replay":
                for frame in Session.replay(args.input, args.seat, expected=args.expected):
                    _print(asdict(frame))
                return
            if args.action == "new":
                session = _init(args)
            else:
                session = Session.load(args.input, expected=args.expected, at=getattr(args, "at", None))
                if args.action == "show":
                    _print(asdict(session.frame(args.seat)))
                    return
                if args.action == "step":
                    require(not session.done, "finished game, select an earlier --at")
                    _step(session, args)
            if args.action in ("new", "step"):
                session.save(args.output)
            summary = dict(
                turn=asdict(session.turn),
                seats=session.seats,
                manual=session.manual,
                required=session.required,
                interval_ticks=session.interval_ticks,
                sha256=session.checksum,
            )
            if scope is not None:
                summary["native"] = scope.report(started=args.action != "new")
            _print(summary)
    except (OSError, ValueError, TypeError, KeyError, IndexError, ArithmeticError, AttributeError, RuntimeError) as exc:
        cli.error(str(exc))


if __name__ == "__main__":
    main()
