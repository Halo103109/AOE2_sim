"""Serial, referee-only acceptance for an isolated Build 188329 candidate.

No service, native library, training export, saved match or network access. A
fresh interpreter receives only a same-version point over a private pipe.
"""
from __future__ import annotations

from argparse import ArgumentParser, SUPPRESS
from collections import Counter
from contextlib import contextmanager
from dataclasses import asdict, replace
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

from sim import converted, match
from sim.accounting import summarize
from sim.economy import audit
from sim.per.host_controller import HostController
from sim.per.host_restart import machine_digest
from sim.per.language import ScriptError
from sim.session import codec
from sim.studio import branch, diagnose, scenes
from sim.studio.battle import Battle
from sim.studio.packages import registry
from sim.world import World
from tools.worker_windows import _ending, _status

SEATS = (1, 2)


class CheckFailed(Exception):
    """Only static check names and tick numbers may appear in a failure report."""


def check(ok, label):
    if not ok:
        raise CheckFailed(label)


@contextmanager
def inputs(args):
    if args.fixture:
        from sim.tests import studio_standin
        from sim.per.sources import MappingSource
        from sim.studio.packages import LocalAI
        from sim.tests.test_host_process_restart import PER, XS

        with studio_standin.pinned():
            source = MappingSource({"p.per": PER, "seat.xs": XS})
            yield studio_standin.profiles()["match"], {"probe": LocalAI(
                "Public", source, "p.per", approximate=True, gather=True)}
        return
    for key in ("AOE2_TEST_PROFILES", "IMMORTAL_REGISTRY", "EXPECTED_AI", "EXPECTED_RULES"):
        check(os.environ.get(key), "missing " + key)
    pair = converted.load("match", Path(os.environ["AOE2_TEST_PROFILES"]))
    check(pair.rules.fingerprint == converted.LIVE == os.environ["EXPECTED_RULES"], "rules identity")
    package = registry(Path(os.environ["IMMORTAL_REGISTRY"]), *converted.script_catalog(pair)).get("immortal")
    check(package and package.approximate and package.gather, "registered assisted Immortal")
    check(not (package.script_building_repair or package.script_local_deposit), "unexpected worker opt-in")
    yield pair, {"immortal": package}


def opening(args, pair, scripts, *, strict=False):
    seat = dict(ai=next(iter(scripts)), difficulty="extreme", civ="" if args.fixture else "franks")
    cfg = dict(mode="match", seed=args.seed, reverse=args.reverse, terrain="open", spacing=36, cap=100,
               wildlife=False, limit_s=5400, seats=[dict(seat), dict(seat)])
    s = scenes.build(cfg, pair, scripts=scripts)
    world, _ = match.setup(s.configuration, seed=s.seed, reverse=s.reverse, rules=pair.rules,
                           book=pair.options, trace=True)
    check(world.checksum() == s.world.checksum(), "traced opening")
    check(world.trace and world.hz == 2 and world.limit == 10800 and s.periods == {1: 2, 2: 2}, "timing")
    check(not getattr(world.systems, "wildlife", None), "wildlife disabled")
    ai = [s.controllers[k] for k in SEATS]
    if not args.fixture:
        check([c.script.digest for c in ai] == os.environ["EXPECTED_AI"].split(","), "script identity")
        check(all(len(c.script.rules) == 9736 for c in ai), "rule count")
    for c in ai:
        check(c.allow_approximate is not strict and c.auto_gather is not strict and not c.shares_only,
              "execution options")
        check(c.support.book.get("script_board_after_arrival", False) is not strict
              and not c.support.book.get("script_building_repair") and not c.support.book.get("script_local_deposit"),
              "seat options")
    s.world = world
    return Battle(s)


def strict_boundary(args, pair, scripts):
    """A successful negative control is still a failure to execute this script strictly."""
    bot = replace(scripts["immortal"], approximate=False, gather=False)
    b = opening(args, pair, {"immortal": bot}, strict=True)
    before = b.world.checksum()
    for k in SEATS:
        ai = b.s.controllers[k]
        held = machine_digest(ai)
        try:
            ai(b.world.observe(k))
        except ScriptError as exc:
            check(exc.rule == 3729 and exc.reason == "point:unchecked-search-center" and exc.xs_calls == 0,
                  f"unexpected strict boundary for seat {k}")
        else:
            raise CheckFailed(f"expected a strict refusal for seat {k}")
        check(held == machine_digest(ai) and before == b.world.checksum() and ai.last_view is None,
              f"strict rollback for seat {k}")
    return dict(schema="sim.stable.strict-boundary.v1", referee_only=True, calibrated=False,
                training_eligible=False, strict_supported=False, negative_control=True, seed=args.seed,
                refused_seats=list(SEATS), tick=0, rule=3729, reason="point:unchecked-search-center",
                xs_calls=0, rolled_back=True)


def state(run, start):
    if isinstance(run, Battle):
        w = run.world
        controllers = run.s.controllers
        scans = run.decisions
    else:
        w = run._game._world
        controllers = {k: run._policy(k).ai for k in SEATS}
        scans = {k: run._policy(k).scans for k in SEATS}
    return dict(tick=w.tick, world=w.checksum(), outcome=codec.digest(w.outcome),
                ledger=codec.digest([w.players[k].totals for k in SEATS]),
                controllers=[machine_digest(controllers[k]) for k in SEATS],
                scans=[scans[k] for k in SEATS], events=codec.digest(w.events[start:]),
                event_count=len(w.events), counts=codec.digest(w.counts))


def advance(run, tick, start):
    """Listen at the policy and physical receipt boundaries without changing either."""
    call, issue = HostController.__call__, World.issue
    w = run.world if isinstance(run, Battle) else run._game._world
    expected = [k for k in SEATS if tick % w.hz == 0 and not w.players[k].defeated]
    views, rows, calls = [], [], {}

    def scan(ai, view):
        check(view.owner == ai.seat.owner and view.tick == tick, f"seat observation at {tick}")
        before = codec.digest(asdict(view))
        orders = call(ai, view)
        views.append((view.owner, before, codec.digest([asdict(o) for o in orders])))
        calls[view.owner] = (ai.xs_calls, sum(ai.approximation_counts.values()))
        return orders

    def settle(world, batches):
        result = issue(world, batches)
        submitted = ((k, order) for k in sorted(batches) for order in batches[k])
        for (k, order), row in zip(submitted, result, strict=True):
            check(row[:2] == (k, order.actor), f"receipt owner/actor at {tick}")
            rows.append((k, asdict(order), tuple(row), row.serial))
        return result

    with patch.object(HostController, "__call__", scan), patch.object(World, "issue", settle):
        if isinstance(run, Battle):
            run.advance(1)
            check(not run.error, f"Studio execution at {tick}")
        else:
            run.step(ticks=1)
    check([row[0] for row in views] == expected, f"scheduled seats at {tick}")
    frame = state(run, start)
    check(frame["tick"] == tick + 1, f"tick progression at {tick}")
    frame.update(observations=codec.digest([v[:2] for v in views]),
                 decisions=codec.digest([v[2] for v in views]),
                 orders_and_receipts=codec.digest(rows), orders=len(rows),
                 by_seat=[sum(row[0] == k for row in rows) for k in SEATS],
                 calls=[calls.get(k, (0, 0)) for k in SEATS],
                 rejected=sum(bool(row[2][2]) for row in rows))
    return frame


def compare(expected, actual):
    for name in expected:
        check(actual[name] == expected[name], f"{name} at tick {expected['tick']}")


def verify_world(w):
    audit(w)
    check(w.trace and Counter(e["event"] for e in w.events) == w.counts, "complete trace")
    check(summarize(w)["reconciliation"]["ok"], "resource reconciliation")


def resume(battle, end):
    stream = sys.stdin.buffer
    tick, expected = json.loads(stream.readline(192))
    blob = stream.read(branch.MAX_STATE + 1)
    check(0 < tick < end and len(blob) <= branch.MAX_STATE, "restore input")
    battle = branch.restore(branch.Point(tick, expected, blob), battle)
    hashes = []
    while not battle.closed and battle.world.tick < end:
        frame = advance(battle, battle.world.tick, len(battle.world.events))
        hashes.append(codec.digest(frame))
    verify_world(battle.world)
    return dict(start=tick, stop=battle.world.tick, hashes=hashes)


def check_resume(argv, point, end, hashes):
    header = codec.encode([point.tick, point.state]) + b"\n"
    proc = subprocess.run([sys.executable, "-B", "-E", "-X", "utf8", "-m", "tools.stable_probe",
                           *argv, "--restore-stdin"], input=header + point.blob, capture_output=True)
    check(proc.returncode == 0, "fresh interpreter could not restore or finish")
    other = json.loads(proc.stdout)
    check(other["start"] == point.tick and other["stop"] == end, "restored tick range")
    check(len(other["hashes"]) == end - point.tick, "restored tick count")
    for tick, actual in enumerate(other["hashes"], point.tick + 1):
        check(hashes[tick] == actual, f"restored frame at tick {tick}")


def run(args, argv, pair, scripts):
    if args.strict_boundary:
        return strict_boundary(args, pair, scripts)
    battle = opening(args, pair, scripts)
    w = battle.world
    end = args.seconds * w.hz
    if args.restore_stdin:
        return resume(battle, end)
    game = diagnose._headless_match(battle, scripts, pair.options)
    first = state(battle, 0)
    compare(first, state(game, 0))
    hashes = [codec.digest(first)]
    point = None
    orders = rejected = 0
    submitted, xs, approximations = [0, 0], [0, 0], [0, 0]
    while not battle.closed and w.tick < end:
        tick, start = w.tick, len(w.events)
        if tick == args.resume_at:
            point = branch.freeze(battle)
        frame = advance(battle, tick, start)
        compare(frame, advance(game, tick, start))
        orders += frame["orders"]
        submitted = [x + y for x, y in zip(submitted, frame["by_seat"], strict=True)]
        for i, (calls, approx) in enumerate(frame["calls"]):
            xs[i] += calls
            approximations[i] += approx
        rejected += frame["rejected"]
        hashes.append(codec.digest(frame))
    check(point is not None, "match ended before the requested checkpoint")
    check(battle.closed == game.done, "terminal agreement")
    check(submitted == [battle.orders[k] for k in SEATS] and rejected == sum(battle.failed.values()),
          "command totals")
    check(approximations == [battle.approximations[k] for k in SEATS], "approximation totals")
    check(not args.fixture or all(xs), "fixture XS coverage")
    verify_world(w)
    verify_world(game._game._world)
    check_resume(argv, point, w.tick, hashes)
    delivered = [list(w.players[k].totals.get("delivered", ())) for k in SEATS]
    status = _status(battle)
    termination, reason = _ending(w, status)
    damage = [e for e in w.events if e["event"] == "damage" and e["damage"] > 0
              and type(e["actor"]) is int and type(e["target"]) is int
              and {e["actor"] >> 32, e["target"] >> 32} == set(SEATS)]
    gates = []
    if (not args.fixture and args.seconds >= 180
            and (not all(submitted) or not all(map(sum, delivered)))):
        gates.append("orders and delivery by both seats")
    if args.require_combat and not damage:
        gates.append("opposing seats must deal damage")
    if termination == "unverified" or (args.require_natural and termination != "natural"):
        gates.append("verified natural terminal")
    return dict(schema="sim.stable.verification.v1", referee_only=True, calibrated=False, training_eligible=False,
                fixture=args.fixture, build=None if args.fixture else converted.DEFAULT_BUILD,
                engine=branch.version(), seed=args.seed, reverse=args.reverse, requested_seconds=args.seconds,
                hz=w.hz, final_tick=w.tick, compared_frames=len(hashes), orders=orders, rejected=rejected,
                orders_by_seat=submitted, scans=[battle.decisions[k] for k in SEATS], delivered=delivered,
                events=len(w.events), fire_events=w.counts["fire"], xs_calls=xs, approximations=approximations,
                winners=list(w.outcome["winners"]) if w.outcome else [],
                damage_events=len(damage), first_damage_tick=damage[0]["tick"] if damage else None,
                resumed_from=point.tick, resumed_ticks=w.tick-point.tick, reconciliation=True,
                frames_sha256=sha256(b"".join(bytes.fromhex(h) for h in hashes)).hexdigest(),
                checkpoint_sha256=point.state, last_world=w.checksum(), status=status,
                termination=termination, reason=reason, failed_gates=gates)


def main(argv):
    parser = ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--fixture", action="store_true", help="public PER+XS plumbing check only")
    source.add_argument("--live", action="store_true", help="independently pinned private inputs required")
    parser.add_argument("--seed", type=int, choices=(771, 772), default=771)
    parser.add_argument("--reverse", action="store_true")
    parser.add_argument("--seconds", type=int)
    parser.add_argument("--resume-at", type=int, help="restore tick, not seconds")
    parser.add_argument("--strict-boundary", action="store_true", help="live negative control at tick 0 only")
    parser.add_argument("--require-combat", action="store_true")
    parser.add_argument("--require-natural", action="store_true")
    parser.add_argument("--restore-stdin", action="store_true", help=SUPPRESS)
    args = parser.parse_args(argv)
    if args.strict_boundary and (not args.live or args.reverse or args.seed != 771 or args.restore_stdin
                                 or args.seconds is not None or args.resume_at is not None
                                 or args.require_combat or args.require_natural):
        parser.error("the strict negative control accepts only --live --strict-boundary")
    if args.seconds is None:
        args.seconds = 12 if args.fixture else 180
    if args.resume_at is None:
        args.resume_at = min(41, args.seconds)
    if not 1 <= args.seconds <= 5400 or not 0 < args.resume_at < 2 * args.seconds:
        parser.error("expected 1..5400 seconds and a checkpoint strictly inside the run")
    if args.fixture and (args.require_combat or args.require_natural or args.seconds > 30):
        parser.error("the public fixture only checks the harness for up to 30 seconds")
    try:
        with inputs(args) as (pair, scripts):
            report = run(args, argv, pair, scripts)
    except Exception as error:
        # Never print a private file path, a match point, a script or a rule body.
        why = str(error) if isinstance(error, CheckFailed) else type(error).__name__
        print(json.dumps(dict(failed_check=why)), file=sys.stderr)
        return 2
    print(json.dumps(report, sort_keys=True))
    return 1 if report.get("failed_gates") else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
