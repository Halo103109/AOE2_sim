"""Read-only answer to "the script loaded, but its villagers do nothing".

Runs one ordinary match through the same registry, scene and Battle as the page, and
records per window what each scripted seat scanned, ordered and got refused, and what its
workers physically did. Loading, a first scan or an accepted order never counts as work:
only resources taken from a site and stored in a depot do.

Nothing is written, not even a replay. The report has rule numbers, operation names and
counts, never source text, paths or package names. It reads both seats' private state, so
it is for the referee only. An idle script stays idle here: no built-in AI takes over.
"""
from __future__ import annotations

from argparse import ArgumentParser
from collections import Counter
from contextlib import nullcontext
from copy import deepcopy
import json
from math import dist
from pathlib import Path
import sys

from ..native.runtime import MODULES, NativeScope, parse_modules
from ..per.host_accept import failure, public_reason
from ..per.host_catalog import LABOR
from ..per.host_vm import Frame
from ..per.host_restart import machine_digest
from ..per.host_services import Services
from ..per.language import ScriptError, public_operation
from .battle import Battle
from .branch import freeze, restore
from .inspection import details
from .scenes import build, wildlife_book

SCHEMA = "sim.studio.diagnose.v1"
SHARES = tuple(k for k, name in LABOR.items() if name.endswith("-gatherer-percentage"))
MAX_SECONDS = 1800
# Ordinary reasons to wait. Anything else that is refused points at the host or the map.
WAITING = {"insufficient_resources", "reserved_in_escrow", "housing_required", "population_cap", "age_required",
           "missing_prerequisite", "missing_producer", "producer_queue_busy", "producer_already_reserved",
           "already_queued", "already_researched", "no_available_builder", "empty_selection"}
# Named approximations that answer a question with a fixed default. A rule may wait for it forever.
DEFAULTS = ("unavailable:", "resource:unavailable:", "private:unknown:", "market:trading-disabled")
VERDICTS = {
    "working": "村民在本时段采集并入库",
    "underway": "村民有移动、采集或施工，本时段尚未入库",
    "paused": "游戏时间没有推进，对局处于暂停",
    "not_scanned": "游戏时间在推进，但脚本没有新的扫描",
    "script_error": "脚本扫描出错，对局已停止。见 first_failure",
    "shares_not_executed": "脚本用采集比例指挥村民，但该脚本登记为严格运行且未启用辅助派工，宿主没有执行这些比例。"
                           "请重新登记并选择「允许实验近似」或启用辅助派工",
    "unreachable": "村民接到了采集命令，但既不移动也采不到资源，资源点可能走不到或被占满",
    "orders_rejected": "脚本发出的命令全部被引擎拒绝。见 rejected",
    "orders_no_progress": "村民接到了被接受的命令，但本时段既没有位移，也没有采集或入库。见 accepted",
    "host_limited": "脚本在扫描，但请求被宿主拦截，或条件读到了宿主的默认值。见 blocked 和 defaults",
    "script_quiet": "脚本在正常扫描，但没有给村民下令。见 waiting_for",
    "no_workers": "该席位没有村民",
}
FINE = ("working", "underway")
WORKER_VERBS = frozenset(("move", "gather", "drop", "build", "finish", "renew", "repair", "board", "idle"))


def _held_up(world, owner, u):
    """Read-only copy of sim.reach.held_up without mutating world caches."""
    if u.inside or u.order.verb not in ("gather", "drop"):
        return ""
    types = world.players[owner].types
    if u.cargo and (u.returning or u.order.verb == "drop"):
        medium = types[u.kind].medium
        if not any(v.owner == owner and not v.builders_needed and types[v.kind].medium == medium
                   and u.cargo_kind in types[v.kind].accepts for v in world.units.values()):
            return "no_depot"
        return "depot" if u.blocked else ""
    return "site" if u.blocked and u.order.verb == "gather" else ""


def _has_worker_orders(row):
    if "worker_accepted" in row:
        return bool(row["worker_accepted"])
    return any(k.rpartition("/")[2] in WORKER_VERBS for k, n in row["accepted"].items() if n)


class _Tap:
    """Stands in front of one controller during the observed run and keeps what Battle drops."""

    def __init__(self, ai):
        self.ai, self.failure = ai, None
        self.orders, self.receipts, self.scans = (), (), 0

    def __getattr__(self, name):
        return getattr(self.ai, name)

    def __call__(self, view):
        try:
            self.orders = self.ai(view)
        except ScriptError as exc:
            self.failure = failure(exc, view.tick)
            raise
        self.scans += 1
        return self.orders

    def acknowledge(self, tick, receipts):
        self.receipts = tuple(receipts)
        self.ai.acknowledge(tick, receipts)


def _resources(total):
    return [round(float(v), 3) for v in total]


def _shares(ai):
    return {LABOR[k]: ai.strategic[k] for k in SHARES if k in ai.strategic}


class _Seat:
    """Evidence of one seat, closed into a row at the end of each window."""

    def __init__(self, world, owner, tap):
        self.owner, self.tap = owner, tap
        # Collect the real baseline before the first step so tick 0 -> 1 is never skipped.
        self.last = self._workers(world)
        self.totals = self._accounts(world)
        self.rows, self.scan_ticks, self.sources = [], [], Counter()
        self._clear(world.tick)

    def _clear(self, tick):
        self.since, self.scans, self.fired = tick, 0, 0
        self.accepted, self.worker_accepted = Counter(), Counter()
        self.rejected, self.blocked, self.defaults = Counter(), Counter(), Counter()
        self.moved, self.busy, self.idle, self.seen = 0., 0, 0, 0
        self.active, self.stuck = set(), Counter()

    def _workers(self, world):
        types = world.players[self.owner].types
        return {u.id: (u.pos, u.cargo, u.work) for u in world.units.values()
                if u.owner == self.owner and not u.builders_needed and types[u.kind].gathers}

    def _accounts(self, world):
        totals = world.players[self.owner].totals
        return {k: tuple(totals.get(k, (0,)*4)) for k in ("collected", "delivered")}

    def scan(self, tick, world):
        ai, tap = self.tap.ai, self.tap
        self.scans += 1
        self.scan_ticks.append(tick)
        self.fired += len(ai.fired)
        types = world.players[self.owner].types
        workers = ({u.id for u in ai.last_view.own if u.finished and types[u.kind].gathers}
                   if ai.last_view is not None else set(self.last))
        for order, (_, _, reason) in zip(tap.orders, tap.receipts, strict=True):
            helped = order.actor in ai.assisted
            name = ("helper/" if helped else "") + order.verb
            if reason:
                self.rejected[name + "/" + reason] += 1
            else:
                self.accepted[name] += 1
                if order.actor in workers:
                    self.worker_accepted[name] += 1
                self.sources["helper" if helped else "script"] += 1
        self.blocked.update(public_operation(op) + "/" + reason for op, _, reason in ai.blocked)
        self.defaults.update({public_reason(k): n for k, n in ai.approximation_counts.items()
                              if k.startswith(DEFAULTS)})

    def physics(self, world, acts):
        """What happened to each worker in one executed tick, whatever its order says."""
        now = {}
        types = world.players[self.owner].types
        for u in world.units.values():
            if u.owner != self.owner or u.builders_needed or not types[u.kind].gathers:
                continue
            now[u.id] = (u.pos, u.cargo, u.work)
            self.seen += 1
            before = self.last.get(u.id)
            if before is None:
                continue
            step = dist(before[0], u.pos)
            self.moved += step
            act = acts.get((self.owner, u.id), {}).get("action")
            if step > 1e-6 or before[1:] != now[u.id][1:] or act in ("build", "repair"):
                self.busy += 1
                self.active.add(u.id)
            elif u.order.verb == "idle":
                self.idle += 1
            elif u.order.verb in ("gather", "drop"):
                self.stuck[u.id] += 1
        self.last = now

    def close(self, world, error=False):
        """End a window, also one in which no time passed."""
        ai, ticks = self.tap.ai, world.tick - self.since
        totals = self._accounts(world)
        gains = {k: _resources(b - a for a, b in zip(self.totals[k], totals[k])) for k in totals}
        shares = _shares(ai)
        # A worker counts as stuck if it made no progress in the window and either stood still
        # at a gather/drop order for the whole window or ended physically held up on gather/drop.
        stuck = 0
        if ticks:
            types = world.players[self.owner].types
            for u in world.units.values():
                if u.owner != self.owner or u.builders_needed or not types[u.kind].gathers:
                    continue
                if u.id in self.active:
                    continue
                if self.stuck[u.id] >= ticks or (self.stuck[u.id] > 0 and _held_up(world, self.owner, u)):
                    stuck += 1
        row = dict(from_tick=self.since, to_tick=world.tick, scans=self.scans, fired=self.fired,
                   accepted=dict(self.accepted), worker_accepted=dict(self.worker_accepted),
                   rejected=dict(self.rejected),
                   blocked=dict(self.blocked.most_common(16)), defaults=dict(self.defaults.most_common(16)),
                   gatherer_shares=shares, workers=len(self.last), active_workers=len(self.active),
                   idle_worker_ticks=self.idle, stuck_workers=stuck, distance=round(self.moved, 2), **gains)
        row["verdict"] = verdict(row, error=error, executes_shares=ai.auto_gather)
        self.rows.append(row)
        self.totals = totals
        self._clear(world.tick)
        return row


def verdict(row, *, error=False, executes_shares=True):
    """The first cause that the evidence of one window supports. Order matters."""
    if error:
        return "script_error"
    if row["to_tick"] == row["from_tick"]:
        return "paused"
    if not row["scans"]:
        return "not_scanned"
    if not row["workers"]:
        return "no_workers"
    if any(row["delivered"]):
        return "working"
    if any(v > 0 for v in row["gatherer_shares"].values()) and not executes_shares and row["idle_worker_ticks"]:
        return "shares_not_executed"
    if row["active_workers"] or any(row.get("collected", ())):
        return "underway"
    if row["stuck_workers"]:
        return "unreachable"
    if row["rejected"] and not row["accepted"]:
        return "orders_rejected"
    if _has_worker_orders(row):
        return "orders_no_progress"
    if row["defaults"] or any(k.rpartition("/")[2] not in WAITING for k in row["blocked"]):
        return "host_limited"
    return "script_quiet"


def waiting(ai, view):
    """Which condition keeps each rule that gives orders from firing, on a private copy.

    Conditions are read with the registers as they stand after the last scan. That can
    differ from their value when the rule was passed, so this is a pointer, not a proof.
    """
    from ..per.controller import Scan

    ai = deepcopy(ai)
    state = ai.state
    frame = Frame(ai.machine, view.tick * 1000 // view.hz, Services(Scan(ai, view), ai))
    frame.service.begin(frame)
    unmet, rules = Counter(), Counter()
    orders = ("train", "build", "research", "up-train", "up-build", "up-research", "up-build-line",
              "up-target-objects", "up-target-point")
    for pc, rule in enumerate(ai.script.rules):
        if not any(row[0] in orders for row in rule.actions):
            continue
        if pc in state.disabled:
            rules["disabled"] += 1
            continue
        frame.pc = frame._rule = pc
        try:
            test = next((t for t in rule.facts if not frame.fact(t)), None)
        except (ValueError, ArithmeticError, IndexError, KeyError, TypeError):
            rules["unreadable"] += 1
            continue
        if test is None:
            rules["ready"] += 1
            continue
        rules["waiting"] += 1
        while test[0] == "not":
            test = test[1]
        unmet[public_operation(test[0])] += 1
    return dict(order_rules=dict(rules), first_unmet=dict(unmet.most_common(12)))


def _timers(ai, view):
    now = view.tick * 1000 // view.hz
    left = [end - now for end in ai.timers.values()]
    return dict(running=sum(v > 0 for v in left), triggered=sum(v <= 0 for v in left),
                next_s=min((v / 1000 for v in left if v > 0), default=None))


def _states(battle):
    return dict(world=battle.world.checksum(),
                scripts={str(k): machine_digest(battle.s.controllers[k]) for k in sorted(battle.s.scripts)})


def observe(battle, seconds, *, window_s=30):
    """Drive a fresh Battle and return the evidence. The orders are the ones it always gives."""
    w = battle.world
    taps = {k: _Tap(battle.s.controllers[k]) for k in battle.s.scripts}
    battle.s.controllers.update(taps)
    seats = {k: _Seat(w, k, tap) for k, tap in taps.items()}
    end, window = seconds * w.hz, window_s * w.hz
    try:
        while w.tick < end and not battle.closed:
            tick, before = w.tick, {k: tap.scans for k, tap in taps.items()}
            battle.advance(1)
            for k, seat in seats.items():
                # A scan of a failed step was never sent to the world.
                if taps[k].scans > before[k] and w.tick > tick:
                    seat.scan(tick, w)
            if w.tick > tick:
                acts = details(w)
                for seat in seats.values():
                    seat.physics(w, acts)
                if w.tick % window == 0 or w.tick == end:
                    for seat in seats.values():
                        seat.close(w)
    finally:
        battle.s.controllers.update({k: tap.ai for k, tap in taps.items()})
    for k, seat in seats.items():
        # The seat that failed, or an unfinished last window. Others were stopped with it.
        if taps[k].failure or w.tick > seat.since or not seat.rows:
            seat.close(w, bool(taps[k].failure))
    return seats, taps


def _seat_report(battle, seat, tap):
    ai, view = tap.ai, battle.world.observe(seat.owner)
    gaps = [b - a for a, b in zip(seat.scan_ticks, seat.scan_ticks[1:])]
    last = seat.rows[-1]
    row = dict(verdict=last["verdict"], meaning=VERDICTS[last["verdict"]],
               first_failure=tap.failure, period_ticks=battle.s.periods[seat.owner],
               scans=len(seat.scan_ticks), last_scan_tick=seat.scan_ticks[-1] if seat.scan_ticks else None,
               scan_gaps=dict(Counter(map(str, gaps))), accepted_by=dict(seat.sources),
               rules=len(ai.script.rules), disabled_rules=len(ai.disabled), timers=_timers(ai, view),
               delivering_windows=sum(any(r["delivered"]) for r in seat.rows), windows=seat.rows)
    if last["verdict"] not in FINE and tap.failure is None and ai.last_view is not None:
        row["waiting_for"] = waiting(ai, view)
    return row


def interrupted(make, ticks, at):
    """Pause at one tick, resume, and also go on from an exact restore point in a new Battle."""
    paused = make()
    paused.start()
    paused.advance(at)
    paused.pause()
    held = _states(paused)
    point = freeze(paused)
    steady = paused.world.tick == at and _states(paused) == held
    paused.start()
    paused.advance(ticks - at)
    restored = restore(point, make())
    restored.advance(ticks - at)
    return dict(pause_holds_time=steady, paused=_states(paused), restored=_states(restored))


def headless(battle, ticks, scripts, book):
    """The same match without Studio, through ScriptMatch. Every seat must be a script."""
    from ..per.host_match import Package, Schedule, ScriptMatch

    s = battle.s
    packages, schedules = {}, {}
    for k, seat in enumerate(s.seats, 1):
        ai = scripts[seat["ai"]]
        packages[k] = Package(ai.source, ai.entry, ai.per_root, ai.xs_root,
                              tuple(s.scripts[k]["defines"]), s.scripts[k]["civ"])
        schedules[k] = Schedule(every=s.periods[k], allow_approximate=ai.approximate, auto_gather=ai.labor)
    game = ScriptMatch(s.configuration, packages, schedules=schedules, seed=s.seed, reverse=s.reverse,
                       catalog=s.controllers[1].catalog, book=book)
    game.run(ticks)
    return dict(world=game._game._world.checksum(),
                scripts={str(k): machine_digest(game._policy(k).ai) for k in game._scripts})


def diagnose(config, profile, scripts, *, seconds=180, window_s=30, verify=False, backend=None):
    """Report on one opening. ``verify`` runs it three more times along the other paths."""
    if type(seconds) is not int or not 1 <= seconds <= MAX_SECONDS:
        raise ValueError(f"时长应为 1 至 {MAX_SECONDS} 秒")
    if type(window_s) is not int or not 1 <= window_s <= seconds:
        raise ValueError("时段应为正整数秒，且不超过总时长")

    def make():
        return Battle(build(config, profile, scripts=scripts), backend=backend)

    ctx = backend.activate() if backend is not None else nullcontext()
    with ctx:
        battle = make()
        if not battle.s.scripts:
            raise ValueError("该场景没有使用外部脚本的席位")
        if battle.world.limit <= seconds * battle.world.hz:
            raise ValueError("诊断时长应短于对局时限")
        seats, taps = observe(battle, seconds, window_s=window_s)
        rows = {str(k): _seat_report(battle, seat, taps[k]) for k, seat in seats.items()}
        stopped = bool(battle.error)
        result = dict(schema=SCHEMA, training_eligible=False, ticks=battle.world.tick, hz=battle.world.hz,
                      requested_ticks=seconds * battle.world.hz, stopped=stopped,
                      rules=battle.world.rules.fingerprint,
                      scripts={str(k): {key: v[key] for key in ("digest", "rules", "civ", "approximate", "gather", "labor",
                                                             "defines")} for k, v in battle.s.scripts.items()},
                      seats=rows, state=_states(battle),
                      ok=not stopped and all(r["verdict"] in FINE and r["delivering_windows"] for r in rows.values()))
        if backend is not None:
            result["native"] = backend.report(started=battle.world.tick > 0)
        if verify and not stopped and battle.world.tick > 1:
            ticks = battle.world.tick
            checks = interrupted(make, ticks, max(1, ticks // 2))
            others = [checks["paused"], checks["restored"]]
            if len(battle.s.scripts) == len(battle.s.seats):
                book = wildlife_book(battle.s.source.get("wildlife", False), profile)
                checks["headless"] = headless(make(), ticks, scripts, book)
                others.append(checks["headless"])
            checks["identical"] = checks["pause_holds_time"] and all(x == result["state"] for x in others)
            result["verified"] = checks
            result["ok"] = result["ok"] and checks["identical"]
        return result


def _config(options):
    if options.config:
        config = json.loads(options.config.read_text(encoding="utf-8-sig"))
        if not isinstance(config, dict) or config.get("mode") != "match":
            raise ValueError("需要常规对局的场景 JSON")
        return config
    seat = dict(ai=options.ai, civ=options.civ, difficulty=options.difficulty)
    return dict(mode="match", seed=options.seed, seats=[dict(seat), dict(seat)])


def main(argv=None):
    from .. import converted
    from ..output import base_directory, setting
    from .imports import Library
    from .packages import registry

    p = ArgumentParser(prog="python -m sim.studio.diagnose", description=__doc__, allow_abbrev=False)
    p.add_argument("--list", action="store_true", help="list registered scripts and stop")
    p.add_argument("--ai", help="key of a registered script, played on both seats")
    p.add_argument("--config", type=Path, help="scene saved by the page, instead of --ai")
    p.add_argument("--civ", default="")
    p.add_argument("--difficulty", default="extreme")
    p.add_argument("--seed", type=int, default=771)
    p.add_argument("--seconds", type=int, default=180, help="simulated seconds")
    p.add_argument("--window", type=int, default=30, help="simulated seconds per row")
    p.add_argument("--verify", action="store_true",
                   help="also compare with a paused, a restored and a headless run (four runs in all)")
    p.add_argument("--profiles", type=Path, help="parent directory of the verified live-v1 conversion")
    p.add_argument("--wildlife", help="versioned wildlife release directory matching the verified rules")
    p.add_argument("--ai-config", type=Path, help="trusted local script registry")
    p.add_argument("--data-dir", type=Path, help="data directory of the page, only read")
    p.add_argument("--native-library", help="trusted local absolute path to source-matched aoes_native library")
    p.add_argument(
        "--native-modules",
        help="comma-separated subset of core,command,combat,research,economy,ai, or 'all' (requires --native-library)",
    )
    options = p.parse_args(argv)
    if sum((options.list, options.ai is not None, options.config is not None)) != 1:
        p.error("choose one of --list, --ai or --config")
    try:
        scope = None
        if options.native_library is None:
            if options.native_modules is not None:
                raise ValueError("--native-modules requires --native-library")
        else:
            chosen = parse_modules(options.native_modules) if options.native_modules is not None else MODULES
            scope = NativeScope.open(options.native_library, chosen, require_source_match=True)
        if options.ai_config is None and (local := setting(Path.cwd(), "AOE2_STUDIO_AI")):
            options.ai_config = Path(local)
        profile = converted.load("match", options.profiles, wildlife_dir=options.wildlife)
        if options.wildlife is not None:
            converted.resolve_wildlife(profile, source=options.wildlife, mode="converted")
        manual = registry(options.ai_config, *converted.script_catalog(profile)) if options.ai_config else {}
        library = Library(base_directory(options.data_dir), profile, manual)
        if library.error:
            raise ValueError(library.error)
        scripts = library.scripts()
        if options.list:
            for key, ai in scripts.items():
                print(f"{key}\t{ai.label}\t{'近似' if ai.approximate else '严格'}\t派工={ai.labor}")
            return 0
        if options.ai is not None and options.ai not in scripts:
            raise ValueError("没有这个脚本代号，可用 --list 查看")
        result = diagnose(_config(options), profile, scripts, seconds=options.seconds,
                          window_s=options.window, verify=options.verify, backend=scope)
    except (OSError, ValueError, TypeError, AttributeError, RuntimeError) as exc:
        # The message can name local files. Only the JSON on stdout is meant to be shared.
        print(f"诊断未能运行：{exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=1))
    for k, row in result["seats"].items():
        print(f"席位 {k}：{row['meaning']}", file=sys.stderr)
    return 0 if result["ok"] else 3


if __name__ == "__main__":
    raise SystemExit(main())
