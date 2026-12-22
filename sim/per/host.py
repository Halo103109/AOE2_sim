"""Inspect a local package or probe a single PER/XS scan in isolation."""
from __future__ import annotations

from argparse import ArgumentParser
import json
from pathlib import Path
from zipfile import BadZipFile

from .host_loader import load
from .host_vm import ACTIONS, FACTS, WIDTH, Machine
from .language import ScriptError
from .sources import Archive, Directory


def object_fields(program, constants):
    """Count literal ObjectData references in a program after conditional expansion."""
    from collections import Counter
    counts = {"object": Counter(), "type": Counter()}
    unknown = Counter()
    fields = {"up-get-object-data": 1, "up-object-data": 1,
              "up-get-object-target-data": 1, "up-object-target-data": 1,
              "up-get-object-type-data": 3, "up-object-type-data": 3,
              "up-remove-objects": 2, "up-clean-search": 2}
    for _, _, row in program.operations():
        op = row[0]
        index = fields.get(op)
        if not index:
            continue
        word = program.resolve(row[index]) if index < len(row) else ""
        code = constants.get(word)
        if code is None:
            try:
                code = int(word)
            except ValueError:
                unknown[op] += 1
                continue
        counts["type" if index == 3 else "object"][code] += 1
    return {k: dict(sorted(v.items())) for k, v in counts.items()} | {"unresolved": dict(unknown)}


def inspect(program, *, service=None):
    """Static gaps. Matching names alone cannot establish semantic coverage."""
    state = Machine(program).state
    handlers = {"action": ACTIONS, "fact": FACTS}
    gaps, calls = {}, set()
    for pc, side, row in program.operations():
        op = row[0]
        reason = None
        if op in handlers[side]:
            if len(row) - 1 != WIDTH[op]:
                reason = "operand count"
            elif op == "xs-script-call":
                func = program.resolve(row[1]).strip('"')
                calls.add(func)
                if func not in state.xs.library.functions:
                    reason = "unresolved XS " + func
            elif op == "up-get-fact" and row[1] not in ("0", "game-time", "random-number"):
                if not service or not service.supports(side, row):
                    reason = "needs world"
        elif not service or not service.supports(side, row):
            reason = "missing handler"
        elif hasattr(service, "operand_count") and service.operand_count(side, row) != len(row) - 1:
            reason = "operand count"
        if reason:
            key = side, op, reason
            if key not in gaps:
                gaps[key] = dict(side=side, operation=op, reason=reason, count=0,
                                 first_rule=pc, source=str(program.rules[pc].location))
            gaps[key]["count"] += 1
    return dict(program.summary(), xs_functions=sorted(state.xs.library.functions),
                xs_calls=sorted(calls), gaps=list(gaps.values()))


def read_package(path, entry, *, sha256=None, **options):
    if Path(path).is_dir():
        if sha256 is not None:
            raise ScriptError("archive hash given for a directory")
        source = Directory(path)
    else:
        source = Archive(path, sha256=sha256)
    return load(source, entry, **options)


def main(args=None):
    p = ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=("inspect", "isolated", "probe"))
    p.add_argument("package", type=Path, help="directory or ZIP, never extracted")
    p.add_argument("entry", help="relative entry within the package")
    p.add_argument("--per-root", default="")
    p.add_argument("--xs-root", default="")
    p.add_argument("--define", action="append", default=[])
    p.add_argument("--sha256", help="pin the input ZIP")
    p.add_argument("--seat", type=int, default=1)
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--world", action="store_true", help="include seat handlers in static inspection")
    p.add_argument("--roster", action="store_true", help="derive DE team, seat, age and cap defines")
    p.add_argument("--humans", default="", help="comma separated human seat numbers")
    p.add_argument("--seconds", type=int, default=0)
    p.add_argument("--every", type=int, default=1, help="number of simulator ticks per scan")
    p.add_argument("--teams", default="1,2", help="team ids in seat order")
    p.add_argument("--cap", type=int, default=100)
    p.add_argument("--civ", default="", help="civilization label visible to the script")
    p.add_argument("--faction", default="", help="actual sim rules faction for the active seat")
    p.add_argument("--rules", type=Path)
    p.add_argument("--catalog", type=Path)
    p.add_argument("--book", type=Path, help="sim.openings.v1 scenario with optional world systems")
    p.add_argument("--reverse", action="store_true")
    p.add_argument("--allow-approximate", action="store_true")
    p.add_argument("--auto-gather", action="store_true")
    p.add_argument("--between-scans", action="store_true",
                   help="also assign idle workers by explicit labor shares between scans")
    p.add_argument("--no-batch", action="store_true", help="run all object ID misses individually")
    ns = p.parse_args(args)
    result = {"mode": ns.mode, "ok": False}
    try:
        defines = ns.define
        if ns.roster or ns.mode == "probe":
            from ..match import Match
            from .host_scenario import symbols
            teams = tuple(int(t) for t in ns.teams.split(","))
            humans = tuple(int(t) for t in ns.humans.split(",")) if ns.humans else ()
            civs = tuple(ns.faction if i == ns.seat else "" for i in range(1, len(teams)+1))
            cfg = Match(teams=teams, cap=ns.cap, civs=civs if ns.faction else (),
                        limit_s=max(60, ns.seconds+1))
            if ns.roster:
                defines = symbols(cfg, ns.seat, humans=humans, civ=ns.civ, defines=ns.define)
        program = read_package(ns.package, ns.entry, sha256=ns.sha256, defines=defines,
                               per_root=ns.per_root, xs_root=ns.xs_root)
        result.update(digest=program.digest, rules=len(program.rules))
        if ns.mode == "inspect":
            from .host_services import Services
            result.update(inspect(program, service=Services if ns.world else None))
        elif ns.mode == "probe":
            from ..rules import Rules
            from .host_catalog import Catalog
            from .host_probe import probe
            if ns.catalog and not ns.rules:
                raise ValueError("--catalog needs matching --rules")
            catalog = (Catalog.load(ns.rules, ns.catalog) if ns.catalog
                       else Catalog(Rules.load(ns.rules)))
            result.update(probe(program, config=cfg, catalog=catalog, seat=ns.seat, humans=humans,
                                seed=ns.seed, seconds=ns.seconds, every=ns.every, book=ns.book,
                                between_scans=ns.between_scans,
                                reverse=ns.reverse, civ=ns.civ, auto_gather=ns.auto_gather,
                                allow_approximate=ns.allow_approximate, batch_misses=not ns.no_batch))
            return emit(result)
        else:
            machine = Machine(program, seat=ns.seat, seed=ns.seed)
            frame = machine.scan(0)
            result.update(steps=frame.steps, fired=len(frame.fired), xs=frame.xs_calls)
        result["ok"] = True
    except (OSError, ValueError, BadZipFile, ArithmeticError, NotImplementedError) as exc:
        result["error"] = str(exc)
    return emit(result)


def emit(result):
    print(json.dumps(result, sort_keys=True))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
