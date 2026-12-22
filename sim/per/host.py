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
    p.add_argument("mode", choices=("inspect", "isolated"))
    p.add_argument("package", type=Path, help="directory or ZIP, never extracted")
    p.add_argument("entry", help="relative entry within the package")
    p.add_argument("--per-root", default="")
    p.add_argument("--xs-root", default="")
    p.add_argument("--define", action="append", default=[])
    p.add_argument("--sha256", help="pin the input ZIP")
    p.add_argument("--seat", type=int, default=1)
    p.add_argument("--seed", type=int, default=0)
    ns = p.parse_args(args)
    result = {"mode": ns.mode, "ok": False}
    try:
        program = read_package(ns.package, ns.entry, sha256=ns.sha256, defines=ns.define,
                               per_root=ns.per_root, xs_root=ns.xs_root)
        result.update(digest=program.digest, rules=len(program.rules))
        if ns.mode == "inspect":
            result.update(inspect(program))
        else:
            machine = Machine(program, seat=ns.seat, seed=ns.seed)
            frame = machine.scan(0)
            result.update(steps=frame.steps, fired=len(frame.fired), xs=frame.xs_calls)
        result["ok"] = True
    except (OSError, ValueError, BadZipFile, ArithmeticError, NotImplementedError) as exc:
        result["error"] = str(exc)
    print(json.dumps(result, sort_keys=True))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
