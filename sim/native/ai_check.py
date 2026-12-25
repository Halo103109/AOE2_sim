"""Compare native AI decisions with Python on public input, then time both.

    python -m sim.native.ai_check /absolute/path/to/library --output result.json

Part one runs both backends in lock step and stops at the first difference in
views, orders, receipts, events, world or script state. Part two repeats the same
matches without comparisons, in alternating order, and reports CPU seconds
inside the controllers and in total. A passing comparison says nothing about speed, and
a ratio below 1 means that the native path was slower.

Equal results alone do not pass. Each case names the native work it has to contain
(``REQUIRED``). A run that never did it compared Python with Python: it is reported
under ``uncovered`` and fails. ``--repeats 0`` runs no timed match, not even a warm-up.
"""
from __future__ import annotations

import argparse
from contextlib import nullcontext
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
from platform import machine, python_version, system
from statistics import median
from time import process_time

from ..match import Match, openings, setup
from ..per.host_controller import for_match
from ..per.host_loader import load
from ..per.host_restart import machine_digest
from ..per.sources import MappingSource
from ..rules import digest
from .ai import use_native_ai

XS = b"""
int calls = 0; int history = -1;
float pressure(int n = 40) {
    float sum = 0.0; int i = 1;
    while (i <= n) { sum = sum + sqrt(i) / (i + 1); i = i + 1; }
    return (sum);
}
void Plan() {
    if (history < 0) { history = xsArrayCreateInt(8, 0, "history"); }
    calls = calls + 1;
    int slot = xsGetRandomNumberMax(8);
    xsArraySetInt(history, slot, xsArrayGetInt(history, slot) + calls);
    xsSetGoal(60, slot); xsSetGoal(61, pressure() * 10);
}
"""


# Case: what must have happened natively at least once, as in ``observed``.
SCRIPT = ("scan", "rules_native", "xs_calls_native")
REQUIRED = {"script": SCRIPT, "script-small": SCRIPT, "built-in": ("sites", "quotas"),
            "built-in-coast": ("sites", "quotas"), "battle": ("targets", "units_native")}


def observed(report):
    """The counters of ``NativeAI.report`` that prove native work, in one flat dict."""
    return {**report["calls"], **{k: v for k, v in report.items() if k.endswith("_native")}}


def program(rules):
    """A register-heavy script with the usual gates in front of a few world commands."""
    rows = ['(include "seat")', "(defconst g-step 1) (defconst g-plan 60)",
            '(defrule (true) => (set-goal g-step 0) (generate-random-number 9) (xs-script-call "Plan"))']
    for i in range(rules):
        rows.append(f"(defrule (or (goal g-plan {i % 8}) (up-compare-goal g-step c:> {i % 13})) (strategic-number "
                    f"{i % 60} >= 0) => (up-modify-goal {70 + i % 90} c:+ {i}) (up-modify-sn {i % 60} c:max {i % 5}))")
    rows += [
        "(defrule (true) => (up-modify-goal g-step c:+ 1))",
        "(defrule (up-compare-goal g-step c:< 30) => (up-jump-rule -2))",
        "(defrule (goal g-plan 1) (building-type-count-total house < 4) (can-build house) => (build house))",
        "(defrule (up-compare-goal g-plan c:> 2) (can-train villager) => (train villager))",
        "(defrule (game-time > 20) (timer-triggered 1) => (up-modify-goal 62 c:+ 1) (enable-timer 1 15))",
        "(defrule (true) => (enable-timer 1 5) (disable-self))",
    ]
    return load(MappingSource({"check.per": "\n".join(rows).encode(), "seat.xs": XS}), "check.per")


def cases():
    """Name: (match, rules of the script on every seat or None for the built-in policy, opening)."""
    # Both sides start with an army, so that the built-in policy picks targets at once.
    armed = openings()
    armed["start"] = [*armed["start"], *([kind, 4 + i, j] for i, kind in enumerate(
        ("archer", "knight", "ram", "archer")) for j in (-2, 0, 2))]
    return {
        "script": (Match(limit_s=900), 400, None), "script-small": (Match(limit_s=900), 12, None),
        "built-in": (Match(strategies=("rush", "balanced"), limit_s=1800), None, None),
        "built-in-coast": (Match(terrain="coast", teams=(None,) * 4, limit_s=1800), None, None),
        "battle": (Match(spacing=30, strategies=("rush", "rush"), limit_s=1800), None, armed),
    }


def play(name, seconds, seed, *, trace=False):
    """Yield one digest row per decision, then the controller and total CPU time."""
    start = process_time()
    config, rules, book = cases()[name]
    world, bots = setup(config, seed=seed, book=book)
    if rules is not None:
        script = program(rules)
        bots = {k: for_match(script, config, k, seed=seed, auto_gather=True) for k in bots}
    inside, period, cursor = 0.0, world.ticks(config.interval), 0
    while world.outcome is None and world.tick < min(world.limit, world.ticks(seconds)):
        views = {k: world.observe(k) for k in sorted(bots) if not world.players[k].defeated}
        begin = process_time()
        orders = {k: tuple(bots[k](view)) for k, view in views.items()}
        inside += process_time() - begin
        receipts = world.issue(orders)
        if rules is not None:
            for k in views:
                bots[k].acknowledge(world.tick, [r for r in receipts if r[0] == k])
        for _ in range(period):
            world.step()
        if trace:
            yield dict(
                tick=world.tick, views=digest([asdict(v) for v in views.values()]),
                orders=digest({k: [asdict(o) for o in rows] for k, rows in orders.items()}),
                receipts=digest(receipts), events=digest(world.events[cursor:]), world=world.checksum(),
                scripts={k: machine_digest(bots[k]) for k in views} if rules is not None else None)
            cursor = len(world.events)
    yield inside, process_time() - start


def run(path, name, seconds, seed, repeats):
    count, total = 0, sha256()
    reference = play(name, seconds, seed, trace=True)
    with use_native_ai(path) as ai:
        checked = play(name, seconds, seed, trace=True)
        while True:
            row = next(checked)
            # The reference must not see the library that is active in this block.
            expected = _outside(lambda: next(reference))
            if isinstance(row, tuple):
                break
            if row != expected:
                parts = [k for k in expected if row[k] != expected[k]]
                return dict(case=name, equal=False, covered=False, tick=expected["tick"], parts=parts)
            count += 1
            total.update(json.dumps(row, sort_keys=True).encode())
        report = ai.report()
    done = observed(report)
    uncovered = [k for k in REQUIRED[name] if not done.get(k)]
    times = {"python": [], "native": []}
    for i in range(repeats + 1 if repeats else 0):
        for backend in ("python", "native") if i % 2 else ("native", "python"):
            with use_native_ai(path) if backend == "native" else nullcontext():
                *_, spent = play(name, seconds, seed)
            if i:  # The first round only warms up.
                times[backend].append(spent)
    result = dict(case=name, equal=True, covered=not uncovered, uncovered=uncovered, decisions=count,
                  sha256=total.hexdigest(), native=report)
    if repeats:
        middle = {b: [median(column) for column in zip(*rows)] for b, rows in times.items()}
        result["cpu_seconds"] = {b: dict(controllers=[r[0] for r in rows], total=[r[1] for r in rows])
                                 for b, rows in times.items()}
        result["python_over_native"] = dict(zip(
            ("controllers", "total"), (p / max(n, 1e-9) for p, n in zip(middle["python"], middle["native"]))))
    return result


def _outside(call):
    from .ai import _CURRENT
    token = _CURRENT.set(None)
    try:
        return call()
    finally:
        _CURRENT.reset(token)


def main(args=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("library", type=Path, help="absolute path of a library you built yourself")
    p.add_argument("--case", choices=sorted(cases()), action="append")
    p.add_argument("--seconds", type=int, default=120, help="simulated seconds per match")
    p.add_argument("--seed", type=int, default=17)
    p.add_argument("--repeats", type=int, default=3, help="timed rounds per backend after one warm-up, 0 for no timing at all")
    p.add_argument("--output", type=Path, help="new JSON file")
    ns = p.parse_args(args)
    if ns.seconds < 1 or ns.repeats < 0:
        p.error("expected a positive window and no negative repeats")
    results = [run(ns.library, name, ns.seconds, ns.seed, ns.repeats) for name in ns.case or cases()]
    body = dict(schema="sim.native-ai-check.v2", equal=all(r["equal"] for r in results),
                covered=all(r["covered"] for r in results),
                library_sha256=sha256(ns.library.read_bytes()).hexdigest(), python=python_version(),
                platform=f"{system()} {machine()}", seed=ns.seed, seconds=ns.seconds, results=results)
    text = json.dumps(body, indent=2, sort_keys=True)
    if ns.output:
        with open(ns.output, "x", encoding="utf-8") as stream:
            stream.write(text + "\n")
    print(text)
    return 0 if body["equal"] and body["covered"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
