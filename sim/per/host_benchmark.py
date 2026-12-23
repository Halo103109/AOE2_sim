"""Compare a continued, a forked and a restarted ScriptMatch over one window.

A diagnostic for a trusted referee, never a seat input or a trainer. Times are
kept apart from every state digest. The result has no source text, paths,
script names or error messages, only digests, counts and component names.
"""
from __future__ import annotations

from time import perf_counter_ns

from ..rules import integer
from ..session import codec
from ..session.core import _checkpoint
from . import host_restart
from .host_match import ScriptMatch

SCHEMA = "sim.per.benchmark.v1"
BRANCHES = ("continued", "fork", "restart")


def _digest(value):
    # The restart encoding keeps tuple keys and orders sets.
    return codec.digest(host_restart._tree(value))


def _snapshot(match):
    """Digest live state by component. Recorded checkpoints alone could be stale."""
    game = match._game
    parts = {
        "turn": _digest(game.turn),
        "world": _digest(_checkpoint(game._world, game._views, game._world.events)),
        "session": game.checksum,
    }
    rows = match.report()["scripts"]
    for seat in match._scripts:
        key = str(seat)
        parts[key+"/machine"] = host_restart.machine_digest(match._policy(seat).ai)
        parts[key+"/report"] = _digest(rows[key])
        parts[key+"/approximations"] = _digest(match.approximation_counts(seat))
        parts[key+"/receipts"] = _digest((
            [[f["ticks"], f["orders"].get(key), [r for r in f["receipts"] if r[0] == seat]]
             for f in game._log], game._batches.get(seat), game._last.get(seat)))
    return parts


def _changes(stage, actual, expected):
    return [f"{stage}:{k}" for k in sorted(actual.keys() | expected.keys())
            if actual.get(k) != expected.get(k)]


def _scans(match):
    return {str(k): match._policy(k).scans for k in match._scripts}


def _timed(times, name, call):
    start = perf_counter_ns()
    try:
        return call()
    finally:
        times[name] = perf_counter_ns() - start


def measure(factory, *, split_tick, end_tick):
    """Run one fresh, unattended match to split_tick, then finish it in three ways.

    factory() returns a new ScriptMatch at tick 0 without manual seats. Status is
    "consistent" only if all branches agree and some script scanned after the
    split. "inconclusive" means that the window tested no continuation, for
    example after an early end. "diverged" lists the differing parts. A timeout
    ends the match but is not a natural end, only a win or a draw is.
    A failure of the original match itself is raised, not reported.
    """
    if not callable(factory):
        raise TypeError("expected a match factory")
    integer(split_tick, 1)
    integer(end_tick, split_tick+1)
    times = {}
    template = _timed(times, "build", factory)
    if not isinstance(template, ScriptMatch):
        raise TypeError("the factory must return a ScriptMatch")
    if template.turn.index or template.turn.tick or template.done:
        raise ValueError("the factory must return a fresh ScriptMatch")
    if template._game.manual:
        raise ValueError("manual seats have no supplied orders")
    if end_tick > template._limits.ticks:
        raise ValueError("tick budget exceeded")

    pristine = _snapshot(template)
    original = _timed(times, "template_fork", template.fork)
    _timed(times, "prefix", lambda: original.run(split_tick))
    split, at_split, prefix = original.turn, _snapshot(original), _scans(original)

    matches = {"continued": original, "fork": _timed(times, "fork", original.fork)}
    raw = _timed(times, "serialize", lambda: host_restart.dumps(original))
    differences = {name: [] for name in BRANCHES}
    errors = dict.fromkeys(BRANCHES)
    try:
        matches["restart"] = _timed(times, "restore", lambda: host_restart.loads(template, raw))
    except ValueError as exc:
        # Messages may quote a source location. Publish the category only.
        errors["restart"] = type(exc).__name__
        differences["restart"].append("restore:error")

    finals = {}
    for name, match in matches.items():
        # A branch must still be at the split after the others ran, or it shares state.
        differences[name] += _changes("split", _snapshot(match), at_split)
        try:
            _timed(times, name, lambda: match.run(end_tick))
        except Exception as exc:
            if name == "continued":
                raise
            errors[name] = type(exc).__name__
            differences[name].append("run:error")
        finals[name] = _snapshot(match)
    for name, match in matches.items():
        differences[name] += _changes("end", finals[name], finals["continued"])
        differences[name] += _changes("isolation", _snapshot(match), finals[name])
    differences["template"] = _changes("isolation", _snapshot(template), pristine)

    final, scans = original.turn, {name: _scans(match) for name, match in matches.items()}
    status, reason = "consistent", None
    if any(differences.values()):
        status = "diverged"
    elif split.status != "running":
        status, reason = "inconclusive", "ended_by_split"
    elif scans["continued"] == prefix:
        status, reason = "inconclusive", "no_scan_after_split"
    return dict(
        schema=SCHEMA, training_eligible=False, status=status, reason=reason,
        consistent=status == "consistent",
        window=dict(split_tick=split_tick, end_tick=end_tick),
        split=dict(tick=split.tick, status=split.status),
        final=dict(tick=final.tick, status=final.status, winners=list(final.winners),
                   natural_end=final.status in ("win", "draw")),
        restart_bytes=len(raw), timings_ns=times,
        scans={seat: dict(prefix=count, **{name: scans[name][seat] if name in scans else None
                                           for name in BRANCHES}) for seat, count in prefix.items()},
        states=dict(split=_digest(at_split), **{name: _digest(finals[name]) if name in finals else None
                                                for name in BRANCHES}),
        differences=differences, errors=errors,
    )
