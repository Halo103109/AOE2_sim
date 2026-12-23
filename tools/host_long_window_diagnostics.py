"""Paired long-window diagnostics for ordinary land matches. Never a trainer or a rating.

Every seed is played twice on the same map and rules with the two contenders
exchanging seats. Each game runs in its own process under a wall-clock bound and
ends in exactly one machine-readable status. Only a settlement by the match rules
is a result. An expired window, a clock tiebreak or an error never names a winner.
See docs/host-long-window-diagnostics.md.
"""
from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Callable
from contextlib import suppress
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
import json
from multiprocessing import get_context
from pathlib import Path
import platform
import subprocess
from time import monotonic
from zipfile import BadZipFile

from sim import output as cli_output
from sim.match import Match, openings, setup
from sim.per.host_catalog import Catalog
from sim.per.host_match import Package, Schedule, ScriptMatch
from sim.per.language import ScriptError
from sim.per.sources import Archive, Directory
from sim.rules import Rules, digest, integer, number
from sim.session import Session
from sim.session.codec import Limits
from sim.session.orders import copy_policy, prepare

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = "tools.host_long_window.v1"
# finished:       settled by the match rules (elimination, resignation, wonder, objective)
# unresolved:     the diagnostic window or the in-game clock expired first
# engine_timeout: the wall-clock bound expired, the process was stopped
# script_error:   a contender's script failed to load, scan or address its orders
# engine_error:   anything else that failed, including a lost worker process
STATUSES = ("finished", "unresolved", "engine_timeout", "script_error", "engine_error")
ERRORS = STATUSES[2:]
LEGS = ("original", "swapped")
CLOCK_REASONS = ("timeout", "score", "time")
CHANNELS = {
    "economy": ("delivery", "trade_delivered", "objective_income"),
    "production": ("constructed", "trained", "researched"),
    "combat": ("damage", "death"),
    "settlement": ("defeated", "resigned", "wonder_started", "relic_stored", "site_captured"),
}
_CHANNEL = {event: name for name, events in CHANNELS.items() for event in events}
MAX_SEEDS = 16
MAX_WINDOW_S = 4 * 3600
STARTUP_S = 120

# ZipFile supports optional codecs; do not require either to run plain PER.
_READ_ERRORS = (OSError, BadZipFile, EOFError, NotImplementedError)
with suppress(ImportError):
    from zlib import error as DeflateError
    _READ_ERRORS += (DeflateError,)
with suppress(ImportError):
    from lzma import LZMAError
    _READ_ERRORS += (LZMAError,)


def _hold(view):
    return ()


@dataclass(frozen=True)
class Contender:
    """Exactly one of a built-in plan, a local script package, a callback or an idle seat."""
    name: str
    strategy: str = ""
    package: Package | None = None
    policy: Callable | None = None
    civ: str = ""

    def __post_init__(self):
        if not isinstance(self.name, str) or not self.name:
            raise ValueError("a contender needs a name")
        if sum((bool(self.strategy), self.package is not None, self.policy is not None)) > 1:
            raise ValueError("a contender has a single controller")
        if self.policy is not None:
            copy_policy(self.policy)

    @property
    def kind(self):
        return ("native" if self.strategy else "script" if self.package is not None
                else "policy" if self.policy is not None else "idle")


@dataclass(frozen=True)
class Plan:
    seeds: tuple[int, ...] = (17,)
    window_s: int = 600         # diagnostic window in simulated seconds
    match_limit_s: int = 14400  # the in-game clock, kept separate from the window
    wall_s: float = 300         # wall-clock bound of each game
    stall_s: int = 120          # simulated quiet time that counts as a stall
    sample_s: int = 60
    spacing: int = 36
    cap: int = 100
    hz: int = 2
    interval: float = 3
    schedule: Schedule = Schedule()

    def __post_init__(self):
        object.__setattr__(self, "seeds", tuple(self.seeds))
        if not self.seeds or len(set(self.seeds)) != len(self.seeds) or len(self.seeds) > MAX_SEEDS:
            raise ValueError(f"expected 1..{MAX_SEEDS} distinct seeds")
        for seed in self.seeds:
            integer(seed)
        for key in ("window_s", "match_limit_s", "stall_s", "sample_s"):
            integer(getattr(self, key), 1)
        number(self.wall_s, .001)
        if self.window_s > min(self.match_limit_s, MAX_WINDOW_S):
            raise ValueError(f"the window may not exceed the match clock or {MAX_WINDOW_S} s")


class PolicyError(ScriptError):
    """A callback contender failed. The engine itself did not."""

    def __init__(self, seat, tick):
        super().__init__("callback failed")
        self.seat, self.tick = seat, tick


class _Guard:
    """Attribute a callback's exception or malformed batch to its seat, not to the engine."""

    def __init__(self, callback):
        self.callback = callback

    def __call__(self, view):
        try:
            return prepare(view, self.callback(view), Limits().orders)
        except Exception as exc:
            raise PolicyError(view.owner, view.tick) from exc


@dataclass(frozen=True)
class _Job:
    seed: int
    leg: str
    seats: tuple[Contender, Contender]
    plan: Plan
    rules: dict
    book: dict

    @property
    def config(self):
        plan = self.plan
        native = any(c.strategy for c in self.seats)
        # A plan name is still needed to build a seat whose controller is replaced.
        plans = tuple(c.strategy or self.book["default"] for c in self.seats) if native else ()
        civs = tuple(c.civ for c in self.seats)
        return Match(teams=(None, None), strategies=plans, terrain="open", spacing=plan.spacing,
                     limit_s=plan.match_limit_s, hz=plan.hz, interval=plan.interval, cap=plan.cap,
                     civs=civs if any(civs) else ())

    def header(self):
        return dict(seed=self.seed, leg=self.leg,
                    seats={str(i): c.name for i, c in enumerate(self.seats, 1)})


class _PackageFailure(ScriptError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class _PackageSource:
    """Deliver package I/O errors at the host's seat-specific load boundary."""
    source: object
    entry: str
    open_failed: bool = False

    @classmethod
    def local(cls, path, archived, entry):
        try:
            return cls(Archive(path) if archived else Directory(path.parent), entry)
        except (OSError, BadZipFile, ValueError):
            # Keep a pinned input (or its error) for both legs. A missing path
            # was handled separately by the CLI and still blocks the whole run.
            return cls(None, entry, open_failed=True)

    @classmethod
    def checked(cls, package):
        if isinstance(package.source, cls):
            return package
        return replace(package, source=cls(package.source, package.entry))

    def resolve(self, key):
        if self.open_failed:
            raise _PackageFailure("package_open_failed")
        try:
            return self.source.resolve(key)
        except FileNotFoundError as exc:
            if key != self.entry:
                raise  # the host adds the referencing file and line for dependencies
            raise _PackageFailure("package_entry_missing") from exc
        except OSError as exc:
            raise _PackageFailure("package_resolve_failed") from exc

    def read(self, key):
        try:
            return self.source.read(key)
        except _READ_ERRORS as exc:
            raise _PackageFailure("package_read_failed") from exc


def _start(job):
    rules = Rules.from_dict(deepcopy(job.rules))
    scripts = {i: _PackageSource.checked(c.package) for i, c in enumerate(job.seats, 1)
               if c.package is not None}
    if scripts:
        return ScriptMatch(job.config, scripts, idle=tuple({1, 2} - set(scripts)), seed=job.seed,
                           catalog=Catalog(rules), book=job.book, schedule=job.plan.schedule)
    policies = {i: _Guard(c.policy) if c.policy is not None else _hold
                for i, c in enumerate(job.seats, 1) if not c.strategy}
    return Session.match(job.config, seed=job.seed, rules=rules, book=job.book, policies=policies)


def _world(game):
    return (game._game if isinstance(game, ScriptMatch) else game)._world


def _map(world):
    """The public board: terrain, supplies and starting bases, without who sits where."""
    bases = {}
    for unit in world.units.values():
        if world.spec(unit).footprint:
            bases.setdefault(unit.owner, unit.pos)
    return digest(dict(rows=world.grid.rows, heights=world.grid.heights, bases=sorted(bases.items()),
                       nodes=[asdict(n) for n in world.nodes.values()]))


class _Monitor:
    """Exact progress gaps from the referee log, with evidence taken at the first stall."""

    def __init__(self, world, plan):
        self.stall = world.ticks(plan.stall_s)
        self.every = world.ticks(plan.sample_s)
        self.seen = 0
        self.last = self.longest = 0
        self.channels = {k: dict(count=0, first_tick=None, last_tick=None) for k in CHANNELS}
        self.rejected, self.stuck = Counter(), Counter()
        self.block = self.first_rejection = self.first_path_block = None
        self.samples = []
        self.sample(world)

    def update(self, world):
        """Read the new events. Returns a sample when one is due."""
        for event in world.events[self.seen:]:
            kind, tick = event["event"], event["tick"]
            if channel := _CHANNEL.get(kind):
                self._quiet(world, tick)
                row = self.channels[channel]
                row["count"] += 1
                row["last_tick"] = tick
                if row["first_tick"] is None:
                    row["first_tick"] = tick
                if tick > self.last:
                    self.last = tick
                    self.rejected.clear()
                    self.stuck.clear()
                if self.block is not None and self.block["resumed_tick"] is None:
                    self.block["resumed_tick"] = tick
            elif kind == "rejected":
                self.rejected[event["owner"], event["verb"], event["reason"]] += 1
                if self.first_rejection is None:
                    self.first_rejection = dict(tick=tick, seat=event["owner"], verb=event["verb"],
                                                item=event["item"], reason=event["reason"])
            elif kind == "blocked":
                seat = event["actor"] >> 32
                self.stuck[seat] += 1
                if self.first_path_block is None:
                    self.first_path_block = dict(tick=tick, seat=seat, pos=event["pos"],
                                                 destination=event["destination"])
        self.seen = len(world.events)
        self._quiet(world, world.tick)
        if world.tick - self.samples[-1]["tick"] >= self.every:
            return self.sample(world)
        return None

    def _quiet(self, world, tick):
        gap = tick - self.last
        self.longest = max(self.longest, gap)
        if self.block is None and gap >= self.stall:
            self.block = dict(kind="stall", since_tick=self.last, detected_tick=self.last + self.stall,
                              observed_tick=world.tick, resumed_tick=None,
                              seats={str(k): self._seat(world, k) for k in world.players})

    def _seat(self, world, seat):
        """Observed state at the stall. Signals are leads for a reader, not proven causes."""
        p = world.players[seat]
        units = [u for u in world.units.values() if u.owner == seat]
        mobile = [u for u in units if not world.spec(u).footprint]
        orders = Counter(u.order.verb for u in mobile)
        rejected = [[verb, reason, n] for (owner, verb, reason), n in sorted(self.rejected.items())
                    if owner == seat]
        signals = [name for name, active in (
            ("defeated", p.defeated),
            ("no_mobile_units", not mobile),
            ("all_units_idle", bool(mobile) and set(orders) == {"idle"}),
            ("orders_rejected", bool(rejected)),
            ("path_blocked", bool(self.stuck[seat])),
            ("population_full", p.pop + p.reserved >= min(p.housing, p.slot.cap)),
        ) if active]
        return dict(signals=signals, orders=dict(sorted(orders.items())), rejected=rejected,
                    path_blocked=self.stuck[seat], stock=list(p.stock), age=p.age, population=p.pop,
                    housing=p.housing, queued=sum(len(u.queue) for u in units))

    def sample(self, world):
        seats = {}
        for k, p in world.players.items():
            units = [u for u in world.units.values() if u.owner == k]
            buildings = sum(bool(world.spec(u).footprint) for u in units)
            seats[str(k)] = dict(age=p.age, population=p.pop, units=len(units) - buildings,
                                 buildings=buildings, delivered=sum(p.totals.get("delivered", ())),
                                 lost=sum(n for (owner, _), n in world.losses.items() if owner == k))
        last = self.last if self.observed() else None
        self.samples.append(dict(tick=world.tick, seats=seats, last_progress_tick=last,
                                 events={k: v["count"] for k, v in self.channels.items()}))
        return self.samples[-1]

    def observed(self):
        return any(row["count"] for row in self.channels.values())

    def report(self, world):
        quiet = world.tick - self.last
        state = ("stalled" if quiet >= self.stall else
                 "progressing" if self.observed() else "no_progress_observed")
        return dict(state=state, quiet_ticks=quiet,
                    longest_quiet_ticks=self.longest, stall_ticks=self.stall,
                    channels=self.channels, samples=self.samples)


def _settlement(world):
    """Reason and evidence of the engine's own outcome."""
    outcome = world.outcome
    endgame = world.systems.endgame if world.systems else None
    if endgame is not None and endgame.reason:
        reason = endgame.reason
    else:
        reason = "timeout" if outcome["status"] == "timeout" else world.victory
    defeats = [dict(tick=e["tick"], seat=e["owner"], cause=e.get("reason", "eliminated"))
               for e in world.events if e["event"] == "defeated"]
    if outcome["status"] == "win" and reason in ("conquest", "last_standing", "resign"):
        losers = world.players.keys() - set(outcome["winners"])
        if not losers or losers != {row["seat"] for row in defeats} - set(outcome["winners"]):
            raise RuntimeError("the outcome does not match the recorded defeats")
    return outcome["status"], reason, defeats


def _blank(job, status, cause):
    """All rows share these fields, so an absent result is explicit rather than missing."""
    return dict(job.header(), status=status, cause=cause, reproducible=True, tick=0, time_s=0.0,
                result=None, training_label=None, terminal=None, error=None, progress=None,
                first_block=None, first_rejection=None, first_path_block=None, scripts=None,
                fingerprints=None)


def _failure(exc, phase):
    """Only fixed codes and numeric host metadata. Never copy or parse exception text."""
    kind, code = {"load": ("ScriptError", "script_load_failed"),
                  "scan": ("ScriptError", "script_scan_failed"),
                  "setup": ("EngineError", "engine_setup_failed"),
                  "step": ("EngineError", "engine_step_failed")}[phase]
    seat = tick = rule = None
    if phase in ("load", "scan"):
        seat = getattr(exc, "seat", None)
        if type(seat) is not int or seat not in (1, 2):
            seat = None
        if phase == "scan":
            tick = getattr(exc, "tick", None)
            if type(tick) is not int or tick < 0:
                tick = None
        cause = exc.__cause__
        if isinstance(exc, PolicyError):
            kind, code = "PolicyError", "callback_failed"
        elif phase == "load" and type(cause) is _PackageFailure:
            if cause.code in ("package_open_failed", "package_entry_missing",
                              "package_resolve_failed", "package_read_failed"):
                code = cause.code
        elif phase == "scan" and isinstance(cause, ScriptError):
            # The VM may supply an expanded rule index. Older hosts do not.
            rule = getattr(cause, "rule", None)
            if type(rule) is not int or rule < 0:
                rule = None
    return dict(kind=kind, code=code, phase=phase, seat=seat, tick=tick, rule=rule)


def _play(job, emit=lambda sample: None):
    """Run one game in this process, without a wall-clock bound."""
    try:
        game = _start(job)
    except ScriptError as exc:
        return dict(_blank(job, "script_error", "load"), error=_failure(exc, "load"))
    except Exception as exc:
        return dict(_blank(job, "engine_error", "setup"), error=_failure(exc, "setup"))
    world = _world(game)
    fingerprints = dict(map=_map(world), initial=world.checksum(), rules=world.rules.fingerprint)
    monitor = _Monitor(world, job.plan)
    emit(monitor.samples[-1])
    end = world.ticks(job.plan.window_s)
    error, status, cause, result, terminal = None, "unresolved", "diagnostic_window", None, None
    try:
        while not game.done and world.tick < end:
            gap = game.interval if isinstance(game, ScriptMatch) else game.interval_ticks
            game.step(ticks=min(gap, end - world.tick))
            world = _world(game)
            if sample := monitor.update(world):
                emit(sample)
        if game.done:
            outcome, reason, defeats = _settlement(world)
            terminal = dict(outcome=outcome, reason=reason, tick=world.tick, defeats=defeats)
            if reason in CLOCK_REASONS:
                # Even a decisive score at the clock is a cutoff. Drop its winner.
                cause = "game_clock"
                terminal["outcome"] = "clock_expired"
            else:
                status, cause = "finished", reason
                winners = list(world.outcome["winners"])
                result = dict(outcome=outcome, winner_seats=winners,
                              winner=job.seats[winners[0]-1].name if winners else None)
    except ScriptError as exc:
        status, cause, error = "script_error", "scan", _failure(exc, "scan")
    except Exception as exc:
        status, cause, error = "engine_error", "step", _failure(exc, "step")
    # A failed step was never committed. These readings are the last valid state.
    world = _world(game)
    row = _blank(job, status, cause)
    row.update(tick=world.tick, time_s=world.time, result=result, terminal=terminal, error=error,
               progress=monitor.report(world), first_block=monitor.block,
               first_rejection=monitor.first_rejection, first_path_block=monitor.first_path_block,
               fingerprints=dict(fingerprints, final=world.checksum(), events=digest(world.events)))
    if isinstance(game, ScriptMatch):
        keys = ("scans", "first_blocked", "blocked", "rejected", "approximation_tags")
        report = game.report()
        inputs = report["inputs"]["scripts"]
        row["scripts"] = {k: dict({key: v[key] for key in keys}, script=inputs[k]["script"])
                          for k, v in report["scripts"].items()}
    return row


def _child(pipe, job):
    pipe.send(("ready", None))
    pipe.send(("row", _play(job, lambda sample: pipe.send(("sample", sample)))))
    pipe.close()


def supervise(job):
    """Run one game in its own process. Stopping it is the only hard wall-clock bound."""
    context = get_context("spawn")
    receiver, sender = context.Pipe(False)
    worker = context.Process(target=_child, args=(sender, job), daemon=True)
    row = sample = started = None
    expired = False
    begin = monotonic()
    worker.start()
    sender.close()
    deadline = begin + STARTUP_S
    try:
        while row is None:
            if not expired and not receiver.poll(max(0, deadline - monotonic())):
                # Stop the worker first, then drain what it had already completed.
                expired = True
                worker.kill()
            try:
                kind, value = receiver.recv()
            except (EOFError, OSError):
                break
            if kind == "ready":
                started = monotonic()
                deadline = started + job.plan.wall_s
            elif kind == "sample":
                sample = value
            else:
                row = value
    finally:
        elapsed = monotonic() - (started or begin)
        if row is None:
            worker.kill()
        worker.join()
        code = worker.exitcode
        worker.close()
        receiver.close()
    if row is None:
        row = (_blank(job, "engine_timeout", "wall_clock") if expired and started else
               dict(_blank(job, "engine_error", "worker_lost"),
                    error=dict(kind="WorkerLost", code="worker_lost", phase="process",
                               seat=None, tick=None, rule=None, exit_code=code)))
        # The stopping point depends on this machine. Report the last sample only.
        row["reproducible"] = False
        if sample is not None:
            row.update(tick=sample["tick"], time_s=sample["tick"] / job.plan.hz,
                       progress=dict(state="unknown", samples=[sample]))
    row["digest"] = digest(row)
    row["wall"] = dict(limit_s=job.plan.wall_s, elapsed_s=round(elapsed, 3))
    return row


def _git(*args):
    try:
        done = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True,
                              timeout=30, check=True)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip()


def versions():
    """The commit alone cannot identify a modified tree, so digest the running sources too."""
    files = sorted(p for p in (ROOT / "sim").rglob("*") if p.suffix in (".py", ".json"))
    state = sha256()
    for path in (*files, Path(__file__).resolve()):
        state.update(path.relative_to(ROOT).as_posix().encode() + b"\0")
        state.update(sha256(path.read_bytes()).digest())
    changes = _git("status", "--porcelain", "--untracked-files=no")
    return dict(commit=_git("rev-parse", "HEAD"),
                tracked_changes=None if changes is None else bool(changes),
                sources=state.hexdigest(), python=platform.python_version())


def _summary(rows, names):
    """Counts of real settlements. Deliberately no rate, score or estimate."""
    done = [r for r in rows if r["status"] == "finished"]
    statuses = Counter(r["status"] for r in rows)
    pairs = []
    for i in range(0, len(rows), 2):
        pair = rows[i:i+2]
        maps = [r["fingerprints"] and r["fingerprints"]["map"] for r in pair]
        same = maps[0] == maps[1] if all(maps) else None
        pairs.append(dict(seed=pair[0]["seed"], statuses={r["leg"]: r["status"] for r in pair},
                          same_map=same,
                          settled=bool(same) and all(r["status"] == "finished" for r in pair)))
    return dict(games=len(rows), statuses={k: statuses[k] for k in STATUSES},
                unresolved_causes=dict(sorted(Counter(
                    r["cause"] for r in rows if r["status"] == "unresolved").items())),
                settled=dict(games=len(done), draws=sum(r["result"]["winner"] is None for r in done),
                             wins={n: sum(r["result"]["winner"] == n for r in done) for n in names}),
                pairs=pairs)


def _document(status, **fields):
    return dict(schema=SCHEMA, status=status, training_eligible=False, versions=versions(), **fields)


def blocked(missing):
    """Required local inputs are absent. No game was started."""
    return _document("blocked", missing=sorted(missing), games=[])


def diagnose(a, b, plan=Plan(), *, rules=None, book=None):
    """Play every seed in both seat assignments and return a JSON-ready report."""
    if a.name == b.name:
        raise ValueError("contenders need distinct names")
    kinds = {a.kind, b.kind}
    if "script" in kinds and not kinds <= {"script", "idle"}:
        raise ValueError("a script package may only face another package or an idle seat")
    bundled = rules is None and book is None
    rules = Rules.load() if rules is None else rules
    book = deepcopy(openings(book))
    # An empty endgame settles exactly like the plain engine and also accepts resignation.
    systems = book["systems"] = book.get("systems") or {}
    systems.setdefault("endgame", {})
    jobs = [_Job(seed, leg, seats, plan, rules.export(), book)
            for seed in plan.seeds for leg, seats in zip(LEGS, ((a, b), (b, a)))]
    # Reject an unusable configuration before starting any process.
    for job in jobs[:2]:
        setup(job.config, seed=job.seed, rules=rules, book=book)
    rows = [supervise(job) for job in jobs]
    config = dict(plan=asdict(plan), contenders=[dict(name=c.name, kind=c.kind, strategy=c.strategy,
                                                      civ=c.civ) for c in (a, b)],
                  match=asdict(jobs[0].config), rules=rules.fingerprint, rules_label=rules.label,
                  openings=digest(book), systems=sorted(systems))
    return _document("complete", inputs="bundled-reference" if bundled else "caller-supplied",
                     config=config, config_digest=digest(config), games=rows,
                     summary=_summary(rows, (a.name, b.name)),
                     digest=digest([r["digest"] for r in rows]))


def _contender(name, text, civ, missing):
    """native:PLAN, idle, script:/path/file.per or script:/path/file.zip!entry.per"""
    kind, _, value = text.partition(":")
    if text == "idle":
        return Contender(name, civ=civ)
    if kind == "native" and value:
        return Contender(name, strategy=value, civ=civ)
    if kind != "script" or not value:
        raise ValueError("expected native:PLAN, idle or script:PATH")
    filename, archived, entry = value.partition("!")
    path = Path(filename)
    if not path.is_file():
        missing.append(f"script for {name}")
        return None
    key = entry if archived else path.name
    source = _PackageSource.local(path, archived, key)
    return Contender(name, package=Package(source, key, civ=civ))


def _object(path, label, missing):
    if path is None:
        return None
    if not path.is_file():
        missing.append(label)
        return None
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError(f"{label} must be a JSON object")
    return data


def main(argv=None):
    base = Plan()
    cli = argparse.ArgumentParser(prog="python -m tools.host_long_window_diagnostics",
                                  description=__doc__)
    cli.add_argument("--a", default="native:balanced", help=_contender.__doc__)
    cli.add_argument("--b", default="native:rush")
    cli.add_argument("--civ-a", default="")
    cli.add_argument("--civ-b", default="")
    cli.add_argument("--seeds", default="17", help="comma-separated, two games per seed")
    cli.add_argument("--window-s", type=int, default=base.window_s, help="simulated seconds")
    cli.add_argument("--match-limit-s", type=int, default=base.match_limit_s, help="in-game clock")
    cli.add_argument("--wall-s", type=float, default=base.wall_s, help="real seconds per game")
    cli.add_argument("--stall-s", type=int, default=base.stall_s)
    cli.add_argument("--sample-s", type=int, default=base.sample_s)
    cli.add_argument("--rules", type=Path, help="local sim.rules.v1 JSON")
    cli.add_argument("--openings", type=Path, help="local sim.openings.v1 JSON")
    cli.add_argument("--allow-approximate", action="store_true",
                     help="let scripts use named approximations, recorded in every report")
    cli_output.options(cli)
    args = cli.parse_args(argv)
    try:
        if args.output and args.output.exists():
            raise FileExistsError(args.output)
        plan = Plan(seeds=tuple(int(s) for s in args.seeds.split(",")), window_s=args.window_s,
                    match_limit_s=args.match_limit_s, wall_s=args.wall_s, stall_s=args.stall_s,
                    sample_s=args.sample_s, schedule=Schedule(allow_approximate=args.allow_approximate))
        missing = []
        a = _contender("a", args.a, args.civ_a, missing)
        b = _contender("b", args.b, args.civ_b, missing)
        rules = _object(args.rules, "rules", missing)
        book = _object(args.openings, "openings", missing)
        report = blocked(missing) if missing else diagnose(
            a, b, plan, rules=None if rules is None else Rules.from_dict(rules), book=book)
        cli_output.emit(args, "long-window", json.dumps(report, ensure_ascii=False, indent=2,
                                                       allow_nan=False))
    except (ValueError, KeyError, TypeError, OSError) as exc:
        cli.error(str(exc))
    if report["status"] == "blocked":
        return 3
    return int(any(report["summary"]["statuses"][k] for k in ERRORS))


if __name__ == "__main__":
    raise SystemExit(main())
