"""A strict, repeatable verdict for one PER/XS package, or its first failing case.

Built on probe(), so the opponent is an idle fixture. A pass means that this
window ran without a known gap and that the engine accepted at least one order
written by the script. It says nothing about equivalence with the real game.
Reports hold digests, counts, command names and rule numbers. They never quote
source text, paths, package names or XS function names.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict

from ..match import Match, openings
from ..rules import digest
from .host_catalog import Catalog
from .host_probe import probe
from .host_restart import machine_digest
from .language import ScriptError, public_operation

SCHEMA = "sim.per.acceptance.v1"
MODES = ("strict", "diagnose")
RUNS = 2
# Only a strict pass exits with 0. Completed runs that prove less get their own code.
EXIT = {"passed": 0, "failed": 1, "diverged": 1, "inconclusive": 3, "diagnostic": 3}


def public_reason(reason):
    """An unresolved line name is a word of the script. The rule number locates it."""
    head = "unavailable:line"
    return head if reason.startswith(head+":") else reason


def failure(error, tick=None, *, stage="scan"):
    """The diagnosis attached to a ScriptError, without its message."""
    return dict(stage=stage, kind=error.kind, tick=tick, rule=error.rule,
                operation=public_operation(error.operation), reason=public_reason(error.reason),
                xs_calls_in_scan=error.xs_calls)


def unloaded(mode, error):
    """No scan took place: an unreadable package, a rejected source or a bad option."""
    kind = error.kind if isinstance(error, ScriptError) else type(error).__name__
    return dict(schema=SCHEMA, mode=mode, status="failed", ok=False, training_eligible=False,
                first_failure=dict(stage="load", kind=kind, tick=None, rule=None,
                                   operation="", reason="", xs_calls_in_scan=0))


class Evidence:
    """Collect one probe run. Scans count once committed, orders once receipted."""

    def __init__(self):
        self.failure = self.first_blocked = self.first_xs = None
        self.first_accepted = self.first_rejected = None
        self.scans = self.steps = self.fired = self.xs_calls = 0
        self.scan_chain = ""
        self.state_chain, self.state_final = "", None
        self.skipped_divisions = 0
        self.sources = {}
        self.approximations = {}
        self.foundations, self.queued = Counter(), Counter()

    def failed(self, tick, error):
        self.failure = failure(error, tick)

    def scanned(self, tick, ai):
        self.scans += 1
        self.steps += ai.steps
        self.fired += len(ai.fired)
        self.xs_calls += ai.xs_calls
        self.scan_chain = digest((self.scan_chain, tick, ai.steps, ai.fired, ai.xs_calls))
        if ai.xs_calls and self.first_xs is None:
            self.first_xs = tick
        if ai.blocked and self.first_blocked is None:
            self.first_blocked = dict(tick=tick, reason=ai.blocked[0][2])
        # Counters keep the order of the first call within a scan.
        for reason, count in ai.approximation_counts.items():
            row = self.approximations.setdefault(public_reason(reason), dict(
                calls=0, first_tick=tick, first_rule=ai.first_approximation[reason]))
            row["calls"] += count

    def receipt(self, tick, source, command, reason):
        source = source or "script"
        row = self.sources.setdefault(source, dict(accepted=Counter(), rejected=Counter()))
        first = dict(tick=tick, source=source, command=command)
        if reason:
            row["rejected"][command+"/"+reason] += 1
            self.first_rejected = self.first_rejected or dict(first, reason=reason)
        else:
            row["accepted"][command] += 1
            if source == "script":
                self.first_accepted = self.first_accepted or first

    def settled(self, tick, ai):
        """Private script state once the receipts of a scan or labor pass are applied.

        Chained, so a difference that disappears again before the end still counts.
        """
        self.state_final = machine_digest(ai)
        self.state_chain = digest((self.state_chain, tick, self.state_final))
        self.skipped_divisions = ai.state.counters["skipped-goal-division"]

    def closed(self, view):
        self.foundations.update(u.kind for u in view.own if not u.finished)
        self.queued.update(item for u in view.own for item in u.queue)


def _run(program, options):
    """One fresh world. A script that cannot be set up is a failed case as well."""
    seen = Evidence()
    try:
        data = probe(program, observer=seen, **options)
    except ScriptError as exc:
        seen.failure, data = failure(exc, stage="setup"), {}
    helpers = sum(sum(row["accepted"].values()) for name, row in seen.sources.items()
                  if name in ("helper", "manager"))
    return dict(
        first_failure=seen.failure,
        ended_early=bool(data.get("error")) and seen.failure is None,
        end_tick=data.get("end_tick"),
        scans=dict(committed=seen.scans, steps=seen.steps, fired=seen.fired,
                   digest=seen.scan_chain),
        state=dict(chain=seen.state_chain, final=seen.state_final),
        skipped=dict(goal_divisions=seen.skipped_divisions),
        xs=dict(calls=seen.xs_calls, first_tick=seen.first_xs,
                default_reads=data.get("xs_default_reads", 0)),
        orders=dict(sources={name: {k: dict(v) for k, v in row.items()}
                             for name, row in seen.sources.items()},
                    blocked=data.get("blocked", {}), first_accepted=seen.first_accepted,
                    first_rejected=seen.first_rejected, first_blocked=seen.first_blocked,
                    digest=data.get("order_digest")),
        completion=dict(events=data.get("completed", []), foundations=dict(seen.foundations),
                        queued=dict(seen.queued)),
        assistance=dict(approximations=seen.approximations, helper_orders=helpers,
                        used=bool(seen.approximations or helpers)),
        stock=dict(initial=data.get("initial_stock"), final=data.get("final_stock")),
        trace_digest=data.get("trace_digest"),
    )


def _open_points(run, gaps):
    """Everything a clean strict run still leaves unproven in this window."""
    points = []
    if gaps:
        points.append("static-gaps")
    if run["ended_early"]:
        points.append("ended-early")
    if run["xs"]["default_reads"]:
        points.append("xs-default-reads")
    if run["orders"]["first_rejected"]:
        points.append("rejected-orders")
    if not run["orders"]["first_accepted"]:
        points.append("no-accepted-script-order")
    return points


def accept(program, *, mode="strict", config=None, catalog=None, seat=1, seed=0, seconds=0, every=1,
           reverse=False, humans=(), civ="", book=None, auto_gather=False, between_scans=False,
           budget=3_000_000, batch_misses=True):
    """Run one configuration twice and judge the first run.

    strict refuses approximations and labor helpers. diagnose allows named
    approximations, plus helpers on request, and can never return a pass.
    """
    from .host import inspect, public_gaps
    from .host_services import Services

    if mode not in MODES:
        raise ValueError("expected strict or diagnose")
    if mode == "strict" and (auto_gather or between_scans):
        raise ValueError("a strict run takes no labor assistance")
    config = config or Match(limit_s=max(60, seconds+1))
    catalog, book = catalog or Catalog(), openings(book)
    settings = dict(seat=seat, seed=seed, seconds=seconds, every=every, reverse=reverse,
                    humans=tuple(sorted(set(humans))), civ=civ, auto_gather=auto_gather,
                    between_scans=between_scans, allow_approximate=mode == "diagnose",
                    budget=budget, batch_misses=batch_misses)
    inputs = dict(script=program.digest, defines=sorted(program.defines), rules=len(program.rules),
                  engine_rules=catalog.rules.fingerprint, catalog=catalog.digest,
                  opening=digest(book), scenario=asdict(config), **settings)
    options = dict(settings, config=config, catalog=catalog, book=book)
    runs = [_run(program, options) for _ in range(RUNS)]
    digests = [digest(run) for run in runs]
    run = runs[0]
    try:
        gaps = public_gaps(inspect(program, service=Services)["gaps"])
    except ScriptError:
        # A setup error is already the first failure of both runs.
        if run["first_failure"] is None:
            raise
        gaps = []
    points = _open_points(run, gaps)
    if len(set(digests)) > 1:
        status = "diverged"
    elif run["first_failure"]:
        status = "failed"
    elif mode == "diagnose":
        status = "diagnostic"
    else:
        status = "inconclusive" if points else "passed"
    # What a strict run would have stopped at. Ties keep the order of execution.
    deviation = next(({"reason": k, **v} for k, v in run["assistance"]["approximations"].items()), None)
    return dict(schema=SCHEMA, mode=mode, status=status, ok=status == "passed", training_eligible=False,
                fixture="one-active-seat", inputs=inputs, input_digest=digest(inputs),
                open_points=points, static_gaps=gaps, first_deviation=deviation,
                repeat=dict(identical=len(set(digests)) == 1, digests=digests), **run)
