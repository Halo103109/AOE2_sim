"""Exercise the native kernels in whole matches. Only pass a trusted, local library."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import nullcontext
from dataclasses import asdict
from hashlib import sha256
import json
import sys
from pathlib import Path
from platform import machine, python_version, system
from statistics import median
from time import perf_counter

from . import arena, match
from .arena import Arena, Army
from .economy import audit
from .match import Match
from .native import current, use_native
from .rules import Rules, cost, digest
from .run import run, report
from .session import Session


def _reject_constant(token: str):
    raise ValueError(f"invalid JSON constant: {token}")


def _unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"duplicate JSON key: {key!r}")
        obj[key] = value
    return obj


def _load_json(path: Path | str, label: str) -> dict:
    if not isinstance(path, (str, Path)) or not str(path).strip():
        raise ValueError(f"{label} must be an existing regular file")
    source = Path(path)
    if not source.is_file():
        raise ValueError(f"{label} must be an existing regular file")
    text = source.read_text(encoding="utf-8")
    data = json.loads(text, parse_constant=_reject_constant, object_pairs_hook=_unique_object)
    if type(data) is not dict:
        raise ValueError(f"{label} top-level JSON value must be an object")
    return data


def _validate_openings(book: dict, rules: Rules, plans=None) -> None:
    try:
        default_plan = book["default"]
        if not isinstance(default_plan, str) or not default_plan:
            raise ValueError("opening default strategy must be a non-empty string")
        if not isinstance(book.get("sites"), list):
            raise ValueError("opening sites must be a list")
        cost(book["stock"])
        match._validate(book, rules, plans if plans is not None else (default_plan,))
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"invalid openings: {exc}") from exc


def cases():
    """Keep smoke tests and measurements comparable across machines."""
    return {
        "choke": Arena(Army("knight:8,archer:8", "focus"),
                       Army("spearman:12,archer:6"), terrain="choke", jitter=.14),
        "fleet": Arena(Army("fire_ship:9,galley:7"), Army("galley:18", "kite"), terrain="water"),
        "mixed": Arena(Army("archer:8,galley:8"), Army("knight:7,fire_ship:8"),
                       terrain="shore", jitter=.18),
        "duel": Match(strategies=("rush", "balanced")),
        "team": Match(teams=(1, 1, 2), strategies=("rush", "boom", "balanced"), limit_s=1500),
        "islands": Match(terrain="islands", strategies=("boom", "balanced"), limit_s=1500),
        "coast": Match(terrain="coast", teams=(None,) * 4, limit_s=900),
        "crowd": Match(teams=(1, 1, 2, 2, None, None, None, None), limit_s=600),
    }


def inputs(combined=False, rules=None, openings=None):
    if type(combined) is not bool:
        raise TypeError("combined must be a boolean")
    if combined and (rules is not None or openings is not None):
        raise ValueError("--combined cannot be used with --rules or --openings")
    if (rules is None) != (openings is None):
        raise ValueError("--rules and --openings must be provided together")
    if rules is not None:
        loaded_rules = Rules.from_dict(_load_json(rules, "rules"))
        loaded_book = _load_json(openings, "openings")
        _validate_openings(loaded_book, loaded_rules)
        return dict(rules=loaded_rules, book=loaded_book)
    if not combined:
        return {}
    return dict(rules=Rules.load(Path(__file__).with_name("standard.json")),
                book=match.openings(Path(__file__).with_name("combined.json")))


def make(game, seed, reverse, trace, options):
    mode = arena if isinstance(game, Arena) else match
    return mode.setup(game, seed=seed, reverse=reverse, trace=trace, **options)


def checkpoints(game, seed, reverse, seconds, options):
    """Observe before commands. Hash the full post-tick state and just that tick's events."""
    w, policies = make(game, seed, reverse, True, options)
    period = w.ticks(game.interval)
    stop = min(w.limit, w.ticks(seconds)) if seconds else w.limit
    cursor = 0
    while True:
        batch, seen = {}, []
        if w.tick < stop and w.outcome is None and w.tick % period == 0:
            for owner in sorted(policies):
                if not w.players[owner].defeated:
                    view = w.observe(owner)
                    seen.append(asdict(view))
                    batch[owner] = tuple(policies[owner](view))
        # Keep referee state, decisions and the per-seat observations separate
        # so an initial mismatch identifies which stage diverged.
        row = {"state": w.checksum(), "events": digest(w.events[cursor:])}
        cursor = len(w.events)
        if seen:
            row.update(views=digest(seen),
                       commands=digest({k: [asdict(o) for o in a] for k, a in batch.items()}))
        if w.tick == stop or w.outcome is not None:
            audit(w)
            row["summary"] = digest(report(w))
            yield row
            return
        if batch:
            row["receipts"] = digest(w.issue(batch))
        yield row
        w.step()


def compare(path, game, seed, reverse, seconds, options):
    expected = list(checkpoints(game, seed, reverse, seconds, options))
    cumulative = sha256()
    length = 0
    with use_native(path) as api:
        for tick, row in enumerate(checkpoints(game, seed, reverse, seconds, options)):
            if tick >= len(expected):
                raise AssertionError(f"native continued beyond reference at tick {tick}")
            keys = sorted(k for k in row.keys() | expected[tick].keys()
                          if row.get(k) != expected[tick].get(k))
            if keys:
                raise AssertionError(f"tick {tick} differs in {keys}: {expected[tick]} vs {row}")
            cumulative.update(digest(row).encode("ascii"))
            length += 1
        if length != len(expected):
            raise AssertionError(f"native ended after {length - 1} of {len(expected) - 1} ticks")
        return dict(ticks=length - 1, trace=cumulative.hexdigest(), calls=dict(api.calls),
                    final=expected[-1]["state"], summary=expected[-1]["summary"])


def run_once(game, seed, reverse, seconds, options):
    w, policies = make(game, seed, reverse, False, options)
    until = min(game.limit_s, seconds) if seconds else None
    result = run(w, policies, interval=game.interval, until=until)
    return w.tick, w.checksum(), digest(result)


def benchmark(path, game, seed, reverse, seconds, options, repeats, expected):
    """Time setup and normal run, including final audit and digest. Exclude dynamic loading."""
    samples = {"python": [], "native": []}
    # Alternate order to reduce bias from heat and OS scheduling. A warm-up
    # for each backend is excluded from the measurements.
    reference = (expected["ticks"], expected["final"], expected["summary"])
    for i in range(repeats + 1):
        for mode in (("python", "native") if i % 2 == 0 else ("native", "python")):
            with (use_native(path) if mode == "native" else nullcontext()) as library:
                start = perf_counter()
                actual = run_once(game, seed, reverse, seconds, options)
                elapsed = perf_counter() - start
                if library is not None:
                    calls = dict(library.calls)
            if reference != actual:
                raise AssertionError(f"{mode} result changed: {reference} vs {actual}")
            if i:
                samples[mode].append(elapsed)
    ratio = median(samples["python"]) / median(samples["native"])
    return dict(ticks=reference[0], final=reference[1], calls=calls,
                seconds=samples, median_speedup=round(ratio, 4))


def resume(path, seed, options):
    """A replay from either engine must work on the other one, including forks."""
    game = Match(teams=(1, 1, 2), terrain="coast", limit_s=300)
    first = Session.match(game, seed=seed, **options)
    for _ in range(12):
        first.step()
    wire = first.dumps()
    with use_native(path) as api:
        second = Session.loads(wire)
        if first.checksum != second.checksum:
            raise AssertionError("checkpoint failed on native reload")
        fork = second.fork()
        for _ in range(7):
            second.step()
            fork.step()
        if second.dumps() != fork.dumps():
            raise AssertionError("fork diverged from original")
        wire = second.dumps()
    third = Session.loads(wire)
    for _ in range(7):
        first.step()
    if wire != first.dumps() or third.dumps() != wire:
        raise AssertionError("session changed after changing engine")
    return dict(ticks=third.tick, checkpoint=third.checksum, calls=dict(api.calls))


def main(argv=None):
    games = cases()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("library", type=Path, help="absolute path to your own release build")
    parser.add_argument("--case", action="append", choices=games, help="repeat to select several")
    parser.add_argument("--seed", type=int, default=77)
    parser.add_argument("--seconds", type=int, help="truncate after this many simulated seconds")
    parser.add_argument("--repeats", type=int, default=0, help="timed pairs in addition to validation")
    parser.add_argument("--mirror", action="store_true", help="check both orientations")
    parser.add_argument("--combined", action="store_true",
                        help="use the bundled standard rules, terrain and seven modules in matches")
    parser.add_argument("--rules", type=Path,
                        help="external sim.rules.v1 JSON file for matches and resume (requires --openings)")
    parser.add_argument("--openings", type=Path,
                        help="external sim.openings.v1 JSON file for matches and resume (requires --rules)")
    parser.add_argument("--output", type=Path, help="write a new JSON report")
    args = parser.parse_args(argv)
    if args.combined and (args.rules is not None or args.openings is not None):
        parser.error("--combined cannot be used with --rules or --openings")
    if (args.rules is None) != (args.openings is None):
        parser.error("--rules and --openings must be provided together")
    if not args.library.is_absolute() or not args.library.is_file():
        parser.error("library must be an absolute path to a local file")
    if args.repeats < 0 or (args.seconds is not None and args.seconds < 1):
        parser.error("invalid repetition count or duration")
    if args.output and (args.output.exists() or args.output.is_symlink()):
        parser.error("output already exists")
    if current() is not None:
        parser.error("run outside a native context to get a Python baseline")
    custom = args.rules is not None
    selected = args.case or list(games)
    try:
        configured = inputs(args.combined, rules=args.rules, openings=args.openings)
        if custom:
            plans = {configured["book"]["default"]}
            for name in selected:
                if isinstance(games[name], Match):
                    plans.update(games[name].strategies)
            _validate_openings(configured["book"], configured["rules"], sorted(plans))
    except (OSError, UnicodeDecodeError, ValueError, TypeError) as exc:
        parser.error(str(exc))
    rows, counts = [], Counter()
    for name in selected:
        game = games[name]
        for reverse in ((False, True) if args.mirror else (False,)):
            options = configured if isinstance(game, Match) else {}
            common = (args.library, game, args.seed, reverse, args.seconds, options)
            row = dict(case=name, reverse=reverse, settings=asdict(game))
            print(f"Checking {name}, reverse={reverse}", file=sys.stderr, flush=True)
            row.update(compare(*common))
            counts.update(row["calls"])
            if args.repeats:
                row["timing"] = benchmark(*common, args.repeats, row)
            rows.append(row)
    checkpoint = resume(args.library, args.seed, configured)
    if not counts["visible"] or (not args.seconds and not counts["advance"]):
        raise AssertionError("simulation did not call the native sight and movement kernels")
    if not args.case and not args.seconds and any(not counts[k] for k in ("route", "straight")):
        raise AssertionError("the full suite must exercise path finding and direct movement")
    result = dict(schema="sim.native-check.v1", platform=system(), machine=machine(),
                  python=python_version(), library_sha256=sha256(args.library.read_bytes()).hexdigest(),
                  seed=args.seed, limit_s=args.seconds, repeats=args.repeats,
                  combined=args.combined,
                  match_rules=(configured.get("rules") or Rules.load()).fingerprint,
                  openings=digest(configured.get("book") or match.openings()),
                  counts=dict(counts), cases=rows, session=checkpoint)
    if custom:
        result["custom_profile"] = True
    data = json.dumps(result, allow_nan=False, indent=2, sort_keys=True)
    if args.output:
        with args.output.open("x", encoding="utf-8", newline="\n") as out:
            out.write(data + "\n")
    else:
        print(data)


if __name__ == "__main__":
    main()
