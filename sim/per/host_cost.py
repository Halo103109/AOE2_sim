"""Measure script callback time over one ordinary run of a ScriptMatch.

An optional diagnostic for a trusted referee, never a seat input or a trainer.
Clock readings live in a recorder outside the match and enter no digest. The
result is a JSON-safe summary without source text, paths, orders or messages.
"""
from __future__ import annotations

from time import perf_counter_ns

from ..rules import integer
from .host_match import ScriptMatch, _Policy
from .host_restart import machine_digest

SCHEMA = "sim.per.cost.v1"


class _Recorder:
    """Calls and nanoseconds of one seat. Every copy of its policy shares it."""

    def __init__(self):
        self.times = {"scan": [0, 0, 0], "manager": [0, 0, 0]}

    def __deepcopy__(self, memo):
        return self

    def add(self, kind, elapsed):
        row = self.times[kind]
        row[0] += 1
        row[1] += elapsed
        row[2] = max(row[2], elapsed)


class _Timed(_Policy):
    """The same policy state and behavior, observed from outside the callback."""

    def __init__(self, policy, recorder):
        self.__dict__.update(vars(policy))
        self.recorder = recorder

    def __call__(self, view):
        scan = not view.tick % self.schedule.every
        if not scan and not self.schedule.between_scans:
            # Called for another seat's scan. Neither PER nor the helper runs.
            return super().__call__(view)
        start = perf_counter_ns()
        try:
            return super().__call__(view)
        finally:
            self.recorder.add("scan" if scan else "manager", perf_counter_ns() - start)


def _observe(match):
    """Return an instrumented fork and its recorders. The given match is unchanged."""
    live = match.fork()
    game, recorders = live._game, {k: _Recorder() for k in live._scripts}
    game.control(manual=game.manual, policies={
        k: _Timed(policy, recorders[k]) if k in recorders else policy
        for k, policy in game._policies.items()})
    return live, recorders


def measure(factory, *, end_tick):
    """Advance one fresh, unattended match to end_tick or its earlier end.

    factory() takes no arguments and returns a ScriptMatch at tick 0 without
    manual seats. Invalid arguments and factory errors are raised. An error
    while running gives status "failed" with the exception class only. Counts
    and digests then describe the last committed step, times also include the
    callbacks of the discarded one.
    """
    if not callable(factory):
        raise TypeError("expected a match factory")
    integer(end_tick, 1)
    match = factory()
    if not isinstance(match, ScriptMatch):
        raise TypeError("the factory must return a ScriptMatch")
    if match.turn.index or match.turn.tick or match.done:
        raise ValueError("the factory must return a fresh ScriptMatch")
    if match._game.manual:
        raise ValueError("manual seats have no supplied orders")
    if end_tick > match._limits.ticks:
        raise ValueError("tick budget exceeded")

    live, recorders = _observe(match)
    error = None
    start = perf_counter_ns()
    try:
        live.run(end_tick)
    except Exception as exc:
        error = type(exc).__name__
    wall = perf_counter_ns() - start

    seats = {}
    for k in live._scripts:
        policy = live._policy(k)
        scan, manager = (recorders[k].times[kind] for kind in ("scan", "manager"))
        discarded = scan[0]-policy.scans, manager[0]-policy.manager_passes
        if min(discarded) < 0 or error is None and any(discarded):
            raise RuntimeError("timed callbacks do not match the committed schedule")
        seats[str(k)] = dict(
            scans=policy.scans, scan_ns=scan[1], scan_max_ns=scan[2], discarded_scans=discarded[0],
            manager_passes=policy.manager_passes, manager_ns=manager[1], manager_max_ns=manager[2],
            discarded_manager_passes=discarded[1], steps=policy.steps, xs_calls=policy.calls,
            defeated=live._game._world.players[k].defeated, machine_digest=machine_digest(policy.ai))
    turn = live.turn
    return dict(schema=SCHEMA, training_eligible=False, status="completed" if error is None else "failed",
                error=error, end_tick=end_tick, wall_ns=wall, done=live.done,
                final=dict(tick=turn.tick, status=turn.status, winners=list(turn.winners)),
                input_digest=live._input_digest, session_digest=live._game.checksum, seats=seats)
