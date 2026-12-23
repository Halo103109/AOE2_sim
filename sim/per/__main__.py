"""Check local PER coverage. An explicit --seconds also tests short opening orders."""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict
from hashlib import file_digest
import json
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from ..match import Match, openings, setup
from ..rules import Rules, digest
from ..run import run
from . import for_match, parse

MAX_BYTES = 8 * 1024 * 1024


def arguments():
    cli = argparse.ArgumentParser(prog="python -m sim.per", description=__doc__)
    cli.add_argument("--seat", action="append", required=True, metavar="ID=SOURCE",
                     help="repeat for each PER seat. SOURCE is file.per or file.zip!path/in/zip.per")
    cli.add_argument("--archive-sha256", help="verify the whole ZIP before reading any member")
    group = cli.add_mutually_exclusive_group()
    group.add_argument("--teams", help="teams in simulator order, e.g. 1,1,2 or -,- for solo")
    group.add_argument("--config", type=Path, help="JSON object with sim.match.Match options")
    cli.add_argument("--numbers", help="simulation IDs in PER player order, e.g. 3,2,1")
    cli.add_argument("--humans", help="comma-separated human IDs, idle during this test")
    cli.add_argument("--rules", type=Path, help="rules JSON")
    cli.add_argument("--openings", type=Path, help="openings JSON")
    cli.add_argument("--aliases", type=Path, help="JSON object from PER object token to rule name")
    cli.add_argument("--seed", type=int, default=0)
    cli.add_argument("--reverse", action="store_true")
    cli.add_argument("--seconds", type=int, help="run 1 to 120 game seconds, other seats stay idle")
    cli.add_argument("--allow-partial", action="store_true", help="explicitly allow reported gaps in a short run")
    cli.add_argument("--no-auto-gather", action="store_true", help="disable the worker allocation helper")
    return cli


def _object(path):
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError(f"expected a JSON object in {path}")
    return data


def _read(stream):
    data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("a single source may be at most 8 MiB")
    return parse(data)


def _source(source, expected):
    filename, sep, member = source.partition("!")
    path = Path(filename)
    if not sep and path.suffix.lower() == ".per":
        with path.open("rb") as stream:
            return _read(stream), None
    if not sep or path.suffix.lower() != ".zip" or not member.lower().endswith(".per"):
        raise ValueError("expected a .per file or a .zip!member.per")
    # No extraction, directory walking, entry point or script-dependent path resolution.
    with path.open("rb") as stream:
        checksum = file_digest(stream, "sha256").hexdigest()
        if expected is not None and checksum != expected.lower():
            raise ValueError("archive SHA-256 mismatch")
        stream.seek(0)
        with ZipFile(stream) as archive:
            entries = [e for e in archive.infolist() if e.filename == member]
            if len(entries) != 1 or entries[0].flag_bits & 1:
                raise ValueError("expected one unencrypted member with this exact name")
            with archive.open(entries[0]) as payload:
                return _read(payload), checksum


def execute(args):
    check = args.seconds is None
    settings = _object(args.config) if args.config else {}
    if args.teams is not None:
        settings["teams"] = [None if n.strip() == "-" else int(n) for n in args.teams.split(",")]
    cfg = Match(**settings)
    if not check and not 1 <= args.seconds <= min(120, cfg.limit_s):
        raise ValueError("seconds must be in [1, 120] and within the match time limit")
    numbers = None
    if args.numbers is not None:
        numbers = dict(enumerate(map(int, args.numbers.split(",")), 1))
    humans = tuple(map(int, args.humans.split(","))) if args.humans is not None else ()
    aliases = _object(args.aliases) if args.aliases else {}
    rules = Rules.load(args.rules)
    book = openings(args.openings)
    bots, entries = {}, {}
    for assignment in args.seat:
        owner, sep, source = assignment.partition("=")
        seat = int(owner)
        if not sep or seat in bots or seat in humans:
            raise ValueError("use distinct non-human seats with ID=SOURCE")
        program, checksum = _source(source, args.archive_sha256)
        bot = for_match(program, cfg, seat, rules=rules, book=book, numbers=numbers, humans=humans,
                        aliases=aliases, reverse=args.reverse, seed=args.seed, auto_gather=not args.no_auto_gather,
                        allow_partial=check or args.allow_partial)
        bots[seat] = bot
        entries[str(seat)] = dict(source_sha256=program.digest, archive_sha256=checksum,
                                  rule_count=len(program.rules), operation_count=len(program.operations),
                                  requires_allow_partial=bot.coverage.partial, coverage=asdict(bot.coverage))
    if args.archive_sha256 is not None and not any(e["archive_sha256"] for e in entries.values()):
        raise ValueError("archive verification requested without any ZIP source")
    data = dict(mode="check" if check else "short_run", config=asdict(cfg), seed=args.seed, reverse=args.reverse,
                rules_sha256=rules.fingerprint, openings_sha256=digest(book), aliases=aliases,
                humans=humans, numbers=dict(next(iter(bots.values())).seat.players), seats=entries,
                auto_gather=not args.no_auto_gather, idle=sorted(set(range(1, len(cfg.teams) + 1)) - bots.keys()))
    if check:
        return data
    world, _ = setup(cfg, rules=rules, book=book, seed=args.seed, reverse=args.reverse, trace=True)
    result = run(world, bots, interval=cfg.interval, until=args.seconds)
    data["seconds"] = world.time
    for k, row in entries.items():
        events = [e for e in world.events if e.get("owner") == int(k)]
        row["accepted"] = dict(Counter(e["verb"] for e in events if e["event"] == "accepted"))
        row["rejected"] = dict(Counter(e["reason"] for e in events if e["event"] == "rejected"))
        row["summary"] = {field: result["players"][k][field] for field in
                          ("built", "renewed", "produced", "age", "techs", "stock", "totals")}
    return data


def main(argv=None):
    cli = arguments()
    args = cli.parse_args(argv)
    try:
        from ..converted import configured
        configured("match", args)
        print(json.dumps(execute(args), ensure_ascii=False, indent=2, allow_nan=False))
    except (ValueError, KeyError, TypeError, OverflowError, OSError, BadZipFile, NotImplementedError) as error:
        cli.error(str(error))


if __name__ == "__main__":
    main()
