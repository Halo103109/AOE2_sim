"""Same-scene Python vs Rust (single-module & combinations) parity and speed measurement.

    python -B -m sim.native.bench --scenes per_xs,skirmish --modes headless,studio --repeats 1
    python -B -m sim.native.bench --native-library /abs/libaoes_native.so \
        --configs python,core,command,combat,research,economy,ai,all \
        --scenes per_xs,skirmish,battle,economy_tech --modes headless,studio,studio-fast \
        --repeats 3 --output bench.json

Every run compares Python and Rust on the exact same engine, map seed, AI controllers,
time limit and tick count without changing any physics or AI rule. Per-tick verification
checks world checksums, per-tick event digests, and order/receipt digests separately from
the timed repeats so hashing does not distort timing. Studio modes measure simulation
throughput (ticks/s and match-seconds/s) separately from UI picture rate (pictures/s).

Short public scenes do not guarantee full-match speedups. Modules with fine-grained Python
packing (such as economy) may be slower than Python. Never forge a native library when no
Rust toolchain is installed.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import asdict
import gc
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
from platform import machine, python_version, system
from statistics import median
import sys
from time import perf_counter, process_time
import tracemalloc

from .. import armies
from ..batch import _peak
from ..economy import audit
from ..match import Match, openings, setup as match_setup
from ..per.host_controller import for_match
from ..rules import Rules, digest
from ..studio import battle as studio_battle
from ..studio.archive import Tape, packed
from ..studio.battle import Battle
from ..studio.branch import Points, freeze
from ..studio.room import Room
from ..studio.scenes import Scenario
from .ai_check import program as public_per_xs_program
from .runtime import (
    MODULES,
    NativeScope,
    Preset,
    inspect_library,
    parse_preset,
)
from .unified import VERSIONS

SCHEMA = "sim.native-bench.v1"
MODES = ("headless", "studio", "studio-fast")
HONEST_NOTES = (
    "Short public scenes measure same-config parity and relative cost; they are not full-match speed promises.",
    "Modules with fine-grained call boundaries (such as economy) may run slower than Python.",
    "In Studio modes, rendered_pictures and pictures_per_s_wall track UI frames only and are never treated as simulation throughput.",
    "Full orders/receipts verification runs in the dedicated untimed verification pass; timed repeats check final ticks/outcome/world/events without hooking World.issue during timing.",
    "When median process CPU time is 0s (below OS timer resolution), derived CPU throughput and cpu_speedup are reported as null rather than extrapolated from a tiny floor.",
    "No physics, pathing, combat, economy, or AI decision rules are altered between Python and Rust runs.",
)


@contextmanager
def _public_title(rules: Rules):
    fp = rules.fingerprint
    added = fp not in studio_battle.TITLES
    if added:
        studio_battle.TITLES[fp] = f"{rules.label} (公开测速规则)"
    try:
        yield
    finally:
        if added:
            studio_battle.TITLES.pop(fp, None)


# ----- public deterministic scenes -------------------------------------------------------

def _match_book(*, with_army: bool, with_battlefield: bool) -> dict:
    book = openings()
    start = list(book["start"])
    if with_army:
        army = [[k, 5 + i, j] for i, k in enumerate(("archer", "militia", "archer")) for j in (-2, 0, 2)]
        start.extend([["range", -6.5, -6.5], ["barracks", -6.5, 4.5], *army])
    systems = dict(construction={})
    if with_battlefield:
        systems["battlefield"] = dict(
            weapons=dict(archer=dict(radius=0.9, falloff="linear", on_miss="splash")),
            elevation=dict(high_multiplier=1.25, low_multiplier=0.75),
        )
        systems["projectiles"] = dict(
            default={},
            weapons=dict(archer=dict(mode="ground", radius=0.1, spread=0.5)),
        )
    book = dict(book, start=start, systems=systems)
    return book


def _scene_per_xs(seed: int, ticks: int) -> Scenario:
    """Public PER+XS script vs built-in governor with army, range, tech, economy and splash combat."""
    hz = 2
    limit_s = ticks / hz
    book = _match_book(with_army=True, with_battlefield=True)
    cfg = Match(
        spacing=26,
        strategies=("balanced", "rush"),
        ages=(3, 3),
        stock=(900, 900, 900, 400),
        limit_s=limit_s,
        hz=hz,
        interval=3,
    )
    world, bots = match_setup(cfg, seed=seed, book=book, trace=True)
    bots[1] = for_match(public_per_xs_program(40), cfg, 1, seed=seed, book=book, auto_gather=True)
    periods = {k: world.ticks(cfg.interval) for k in sorted(bots)}
    seats = [dict(name="席位 1 (PER+XS)", ai="public_per_xs"), dict(name="席位 2 (内置)", ai="builtin")]
    source = dict(mode="match", scene="per_xs", seed=seed, ticks=ticks, limit_s=limit_s, seats=seats)
    return Scenario(source, "match", seats, seed, False, world, bots, periods, {1: {"label": "public-per-xs"}}, cfg)


def _scene_skirmish(seed: int, ticks: int) -> Scenario:
    """Built-in rush vs balanced governors with pathing, combat, resources, construction and research."""
    hz = 2
    limit_s = ticks / hz
    book = _match_book(with_army=True, with_battlefield=True)
    cfg = Match(
        spacing=28,
        strategies=("rush", "balanced"),
        ages=(3, 3),
        stock=(900, 900, 900, 400),
        limit_s=limit_s,
        hz=hz,
        interval=2,
    )
    world, bots = match_setup(cfg, seed=seed, book=book, trace=True)
    periods = {k: world.ticks(cfg.interval) for k in sorted(bots)}
    seats = [dict(name="席位 1 (rush)", ai="builtin"), dict(name="席位 2 (balanced)", ai="builtin")]
    source = dict(mode="match", scene="skirmish", seed=seed, ticks=ticks, limit_s=limit_s, seats=seats)
    return Scenario(source, "match", seats, seed, False, world, bots, periods, {}, cfg)


def _scene_battle(seed: int, ticks: int) -> Scenario:
    """Choke/hill arena with melee, ranged, projectiles, splash and starting technologies."""
    hz = 4
    limit_s = ticks / hz
    rows = [("." * 14 + "###" + "." * 15) if y not in (7, 8, 9, 10) else "." * 32 for y in range(18)]
    systems = dict(
        battlefield=dict(
            weapons=dict(archer=dict(radius=1.0, falloff="linear", on_miss="splash")),
            elevation=dict(high_multiplier=1.25, low_multiplier=0.75),
        ),
        projectiles=dict(default={}, weapons=dict(archer=dict(mode="ground", radius=0.1, spread=0.45))),
    )
    left_units = (
        [dict(kind="knight", pos=[6.5, 5.5 + 1.5 * i]) for i in range(6)]
        + [dict(kind="archer", pos=[4.5, 5.0 + 1.4 * i]) for i in range(8)]
    )
    right_units = (
        [dict(kind="pikeman", pos=[24.5, 5.5 + 1.5 * i]) for i in range(6)]
        + [dict(kind="skirmisher", pos=[26.5, 5.0 + 1.4 * i]) for i in range(8)]
    )
    settings = dict(
        map=dict(terrain="custom", rows=rows),
        hz=hz,
        interval=1,
        limit_s=limit_s,
        victory="last_standing",
        systems=systems,
        seats=[
            dict(id=1, team=1, age=4, civ="", techs=["forging", "fletching"], tactic="focus", units=left_units),
            dict(id=2, team=2, age=4, civ="", techs=["scale", "fletching"], tactic="kite", units=right_units),
        ],
    )
    world, bots = armies.setup(settings, seed=seed, trace=True)
    periods = {k: world.ticks(1) for k in sorted(bots)}
    seats = [dict(name="蓝方", ai="builtin"), dict(name="红方", ai="builtin")]
    source = dict(mode="arena", scene="battle", seed=seed, ticks=ticks, limit_s=limit_s, seats=seats)
    return Scenario(source, "arena", seats, seed, False, world, bots, periods, {}, settings)


def _scene_economy_tech(seed: int, ticks: int) -> Scenario:
    """Dark/Feudal economic development with harvesting, building, queuing and research."""
    hz = 2
    limit_s = ticks / hz
    book = _match_book(with_army=False, with_battlefield=False)
    cfg = Match(
        spacing=34,
        strategies=("boom", "balanced"),
        ages=(1, 1),
        stock=(600, 600, 400, 200),
        limit_s=limit_s,
        hz=hz,
        interval=2,
    )
    world, bots = match_setup(cfg, seed=seed, book=book, trace=True)
    periods = {k: world.ticks(cfg.interval) for k in sorted(bots)}
    seats = [dict(name="席位 1 (boom)", ai="builtin"), dict(name="席位 2 (balanced)", ai="builtin")]
    source = dict(mode="match", scene="economy_tech", seed=seed, ticks=ticks, limit_s=limit_s, seats=seats)
    return Scenario(source, "match", seats, seed, False, world, bots, periods, {}, cfg)


SCENES = {
    "per_xs": (_scene_per_xs, 72, 2, "公开 PER+XS 脚本 vs 内置 AI（含寻路、战斗、弹道、资源、科技）"),
    "skirmish": (_scene_skirmish, 80, 2, "内置 AI 常规对战（含寻路、战斗、资源、施工、科技）"),
    "battle": (_scene_battle, 80, 4, "狭口混编对战（含寻路、战斗、弹道范围伤害、科技）"),
    "economy_tech": (_scene_economy_tech, 100, 2, "经济开发与科技推进（含采集、建造、账目、研究）"),
}

# Modules that each public scene actually exercises during normal default-length runs.
# Note: audit(w) runs economy.balanced on every scene (including 'battle' even at ticks=1),
# whereas 'battle' uses armies controllers (never entering native 'ai') and 'economy_tech'
# is a peaceful economic opening (no attacks/shots, never entering native 'combat').
SCENE_APPLICABLE_MODULES = {
    "per_xs": MODULES,
    "skirmish": MODULES,
    "battle": ("core", "command", "combat", "research", "economy"),
    "economy_tech": ("core", "command", "research", "economy", "ai"),
}


def scene_ticks(scene_name: str, *, ticks: int | None = None, seconds: int | None = None) -> int:
    if scene_name not in SCENES:
        raise ValueError(f"unknown benchmark scene {scene_name!r}; choose from {tuple(SCENES)}")
    _, default_ticks, hz, _ = SCENES[scene_name]
    if ticks is not None and seconds is not None:
        raise ValueError("choose at most one of ticks or seconds")
    if ticks is not None:
        if type(ticks) is not int or ticks < 1:
            raise ValueError("ticks must be a positive integer")
        return ticks
    if seconds is not None:
        if type(seconds) is not int or seconds < 1:
            raise ValueError("seconds must be a positive integer")
        return seconds * hz
    return default_ticks


def parse_configs(spec: str | None, *, has_library: bool) -> list[Preset]:
    if spec is None:
        raw = ["python", *MODULES, "all"] if has_library else ["python"]
    else:
        raw = [part.strip() for part in spec.split(",") if part.strip()]
        if not raw:
            raise ValueError("configs must not be empty")
    presets = []
    seen = set()
    for item in raw:
        preset = parse_preset(item)
        if preset.id in seen:
            raise ValueError(f"duplicate benchmark config {preset.id!r}")
        if preset.modules and not has_library:
            raise ValueError(f"config {preset.id!r} requires --native-library")
        seen.add(preset.id)
        presets.append(preset)
    if "python" not in seen:
        presets.insert(0, parse_preset("python"))
    return presets


# ----- execution & per-tick verification -------------------------------------------------

def _open_scope(path: str | None, preset: Preset, lib_info: dict | None) -> NativeScope:
    if not preset.modules:
        return NativeScope.python(lib_info)
    return NativeScope.open(
        path,
        preset.modules,
        preset=preset,
        require_source_match=True,
        expected_sha256=lib_info["sha256"] if lib_info else None,
        expected_source=lib_info["expectedSource"] if lib_info else None,
    )


_EMPTY_ORDERS_DIGEST = digest({})
_EMPTY_RECEIPTS_DIGEST = digest([])


def _orders_only_digest(batches: dict) -> str:
    if not batches:
        return _EMPTY_ORDERS_DIGEST
    return digest({str(k): [asdict(o) for o in batch] for k, batch in sorted(batches.items())})


def _receipts_only_digest(receipts: tuple | list) -> str:
    if not receipts:
        return _EMPTY_RECEIPTS_DIGEST
    return digest([tuple(r) for r in receipts])


def _verify_headless(build_fn, scope: NativeScope, ticks: int, *, per_tick: bool = True) -> dict:
    world_hash = sha256() if per_tick else None
    events_hash = sha256() if per_tick else None
    orders_hash = sha256()
    receipts_hash = sha256()
    rows = []
    orders_total = receipts_total = events_total = 0
    with scope.activate():
        s = build_fn()
        w = s.world
        cursor = len(w.events)
        while w.tick < ticks and w.outcome is None:
            active = {
                k: w.observe(k)
                for k in sorted(w.players)
                if not w.players[k].defeated and w.tick % s.periods[k] == 0
            }
            batches = {k: tuple(s.controllers[k](view)) for k, view in active.items()}
            receipts = ()
            if batches:
                scans = {k: [] for k in batches if k in s.scripts}
                receipts = w.issue(batches)
                for row in receipts:
                    if row[0] in scans:
                        scans[row[0]].append(row)
                for seat, seat_receipts in scans.items():
                    s.controllers[seat].acknowledge(w.tick, seat_receipts)
                orders_total += sum(len(b) for b in batches.values())
                receipts_total += len(receipts)
            w.step()
            od = _orders_only_digest(batches)
            rd = _receipts_only_digest(receipts)
            orders_hash.update(f"{w.tick}:{od}\n".encode("ascii"))
            receipts_hash.update(f"{w.tick}:{rd}\n".encode("ascii"))
            if per_tick:
                tick_events = w.events[cursor:]
                cursor = len(w.events)
                events_total += len(tick_events)
                wd = w.checksum()
                ed = digest(tick_events)
                world_hash.update(wd.encode("ascii"))
                events_hash.update(ed.encode("ascii"))
                rows.append((w.tick, dict(world=wd, events=ed, orders=od, receipts=rd)))
        audit(w)
        events_total = len(w.events)
        final_world = w.checksum()
        final_events = digest(w.events)
    checksums = dict(
        world=final_world,
        events=final_events,
        orders=orders_hash.hexdigest(),
        receipts=receipts_hash.hexdigest(),
        ticks=w.tick,
        outcome=w.outcome,
        events_total=events_total,
        orders_total=orders_total,
        receipts_total=receipts_total,
    )
    if per_tick:
        checksums["world_trace"] = world_hash.hexdigest()
        checksums["events_trace"] = events_hash.hexdigest()
    return dict(
        ticks=w.tick,
        hz=w.hz,
        outcome=w.outcome,
        per_tick=per_tick,
        rows=rows,
        checksums=checksums,
        execution=scope.report(started=w.tick > 0),
    )


def _verify_studio(build_fn, scope: NativeScope, ticks: int, display: str, *, per_tick: bool = True) -> dict:
    world_hash = sha256() if per_tick else None
    events_hash = sha256() if per_tick else None
    orders_hash = sha256()
    receipts_hash = sha256()
    rows = []
    orders_total = receipts_total = events_total = 0
    midpoint = max(1, ticks // 2)
    midpoint_state = None
    with scope.activate():
        s = build_fn()
        with _public_title(s.world.rules):
            battle = Battle(s, backend=scope)
            room = Room(None, None)
            room.display = display
            battle.set_speed(0)
            room.adopt(battle, Tape(battle), Points(battle), scope=scope)
            w = battle.world
            cursor = len(w.events)
            recorded: list[tuple[dict, tuple]] = []
            orig_issue = w.issue

            def tapped_issue(batches):
                res = orig_issue(batches)
                recorded.append((batches, res))
                return res

            while w.tick < ticks and not battle.closed:
                recorded.clear()
                w.issue = tapped_issue
                try:
                    battle.advance(1)
                finally:
                    w.__dict__.pop("issue", None)
                if battle.error:
                    raise RuntimeError(f"Studio battle failed at tick {w.tick}: {battle.error}")
                room.sample(battle)
                batches = recorded[0][0] if recorded else {}
                receipts = recorded[0][1] if recorded else ()
                orders_total += sum(len(b) for b in batches.values())
                receipts_total += len(receipts)
                od = _orders_only_digest(batches)
                rd = _receipts_only_digest(receipts)
                orders_hash.update(f"{w.tick}:{od}\n".encode("ascii"))
                receipts_hash.update(f"{w.tick}:{rd}\n".encode("ascii"))
                if per_tick:
                    tick_events = w.events[cursor:]
                    cursor = len(w.events)
                    events_total += len(tick_events)
                    wd = w.checksum()
                    ed = digest(tick_events)
                    world_hash.update(wd.encode("ascii"))
                    events_hash.update(ed.encode("ascii"))
                    row = dict(world=wd, events=ed, orders=od, receipts=rd)
                    if w.tick == midpoint and not battle.closed:
                        midpoint_state = freeze(battle).state
                        row["point"] = midpoint_state
                    rows.append((w.tick, row))
            audit(w)
            events_total = len(w.events)
            final_world = w.checksum()
            final_events = digest(w.events)
    checksums = dict(
        world=final_world,
        events=final_events,
        orders=orders_hash.hexdigest(),
        receipts=receipts_hash.hexdigest(),
        ticks=w.tick,
        outcome=w.outcome,
        events_total=events_total,
        orders_total=orders_total,
        receipts_total=receipts_total,
    )
    if per_tick:
        checksums["world_trace"] = world_hash.hexdigest()
        checksums["events_trace"] = events_hash.hexdigest()
        checksums["midpoint_point"] = midpoint_state
    return dict(
        ticks=w.tick,
        hz=w.hz,
        outcome=w.outcome,
        per_tick=per_tick,
        rows=rows,
        checksums=checksums,
        execution=scope.report(started=w.tick > 0),
    )


def _time_headless_once(build_fn, scope: NativeScope, ticks: int) -> dict:
    gc.collect()
    with scope.activate():
        wall0, cpu0 = perf_counter(), process_time()
        s = build_fn()
        w = s.world
        while w.tick < ticks and w.outcome is None:
            active = {
                k: w.observe(k)
                for k in sorted(w.players)
                if not w.players[k].defeated and w.tick % s.periods[k] == 0
            }
            batches = {k: tuple(s.controllers[k](view)) for k, view in active.items()}
            if batches:
                scans = {k: [] for k in batches if k in s.scripts}
                for row in w.issue(batches):
                    if row[0] in scans:
                        scans[row[0]].append(row)
                for seat, seat_receipts in scans.items():
                    s.controllers[seat].acknowledge(w.tick, seat_receipts)
            w.step()
        audit(w)
        wall = perf_counter() - wall0
        cpu = process_time() - cpu0
        final_world = w.checksum()
        final_events = digest(w.events)
        events_total = len(w.events)
        ran = w.tick
        hz = w.hz
        outcome = w.outcome
    return dict(
        ticks=ran,
        hz=hz,
        outcome=outcome,
        wall_s=wall,
        cpu_s=cpu,
        world=final_world,
        events=final_events,
        events_total=events_total,
        peak_rss_bytes=_peak(),
    )


def _time_studio_once(build_fn, scope: NativeScope, ticks: int, display: str) -> dict:
    gc.collect()
    pictures = 0
    max_frame_bytes = 0
    with scope.activate():
        wall0, cpu0 = perf_counter(), process_time()
        s = build_fn()
        with _public_title(s.world.rules):
            battle = Battle(s, backend=scope)
            room = Room(None, None)
            room.display = display
            battle.set_speed(0)
            room.adopt(battle, Tape(battle), Points(battle), scope=scope)
            battle.start()
            while battle.running and battle.world.tick < ticks:
                msg = room.pulse(wanted=True)
                if msg is not None:
                    pictures += 1
                    max_frame_bytes = max(max_frame_bytes, len(packed(msg)))
            if battle.error:
                raise RuntimeError(f"Studio battle failed at tick {battle.world.tick}: {battle.error}")
            audit(battle.world)
            wall = perf_counter() - wall0
            cpu = process_time() - cpu0
            final_world = battle.world.checksum()
            final_events = digest(battle.world.events)
            events_total = len(battle.world.events)
            ran = battle.world.tick
            hz = battle.world.hz
            outcome = battle.world.outcome
    return dict(
        ticks=ran,
        hz=hz,
        outcome=outcome,
        wall_s=wall,
        cpu_s=cpu,
        world=final_world,
        events=final_events,
        events_total=events_total,
        peak_rss_bytes=_peak(),
        rendered_pictures=pictures,
        max_frame_bytes=max_frame_bytes,
    )


def _measure_heap(build_fn, scope: NativeScope, ticks: int, mode: str) -> int:
    """Measure Python heap peak in an isolated untimed pass so tracemalloc does not skew CPU/wall."""
    gc.collect()
    was_tracing = tracemalloc.is_tracing()
    if not was_tracing:
        tracemalloc.start()
    else:
        tracemalloc.reset_peak()
    try:
        if mode == "headless":
            _time_headless_once(build_fn, scope, ticks)
        else:
            _time_studio_once(build_fn, scope, ticks, "fast" if mode == "studio-fast" else "smooth")
        _, peak = tracemalloc.get_traced_memory()
        return int(peak)
    finally:
        if not was_tracing:
            tracemalloc.stop()


_REQUIRED_FINAL_KEYS = ("world", "events", "orders", "receipts", "events_total", "orders_total", "receipts_total")
_REQUIRED_ROW_KEYS = ("world", "events", "orders", "receipts")
_ALL_PARITY_FIELDS = ("ticks", "outcome", "world", "events", "orders", "receipts")
_NATURAL_TERMINAL = frozenset(("win", "draw"))
_ALL_TERMINAL = frozenset(("win", "draw", "timeout"))
_MIN_VALID_SECONDS = 1e-6


def _valid_seconds(value: float | None) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value) and value >= _MIN_VALID_SECONDS


def _outcome_status(outcome) -> str | None:
    if outcome is None:
        return None
    if isinstance(outcome, dict) and isinstance(outcome.get("status"), str):
        return outcome["status"]
    return "__invalid__"


def _validate_outcome(outcome) -> str | None:
    """Validate that outcome matches World/Endgame's real completion structure."""
    if outcome is None:
        return None
    if not isinstance(outcome, dict):
        return f"invalid outcome payload {outcome!r}: expected None or dict"
    status = outcome.get("status")
    if status not in _ALL_TERMINAL:
        return f"invalid outcome status {status!r}; expected one of {sorted(_ALL_TERMINAL)}"
    if "winners" not in outcome or not isinstance(outcome["winners"], list):
        return f"invalid {status} outcome: winners must be a list"
    winners = outcome["winners"]
    if status == "win":
        if not winners:
            return "invalid win outcome: winners must be non-empty"
        if any(type(k) is not int or k < 1 for k in winners) or len(set(winners)) != len(winners):
            return f"invalid win outcome: winners must be unique positive seat IDs, got {winners!r}"
    else:
        if winners:
            return f"invalid {status} outcome: winners must be empty, got {winners!r}"
    return None


def _classify_termination(ticks: int, outcome, requested_ticks: int | None) -> str:
    status = _outcome_status(outcome)
    if requested_ticks is None:
        if status in _NATURAL_TERMINAL:
            return "natural_finish"
        if status == "timeout":
            return "timeout_at_limit"
        return "unbounded"
    if ticks == requested_ticks:
        if status in _NATURAL_TERMINAL:
            return "natural_finish"
        if status == "timeout":
            return "timeout_at_limit"
        return "reached_requested_ticks"
    if 1 <= ticks < requested_ticks and status in _NATURAL_TERMINAL:
        return "natural_early_finish"
    return "invalid"


def first_mismatch(expected_rows, actual_rows):
    for (tick, want), (at, got) in zip(expected_rows, actual_rows):
        parts = [k for k in want if want[k] != got.get(k)] if tick == at else ["tick"]
        if parts or want.keys() != got.keys():
            return dict(tick=tick, parts=parts or sorted(want.keys() ^ got.keys()))
    if len(expected_rows) != len(actual_rows):
        return dict(tick=min(len(expected_rows), len(actual_rows)) + 1, parts=["length"])
    return None


def _validate_record(
    record: dict | None,
    *,
    require_per_tick: bool,
    requested_ticks: int | None = None,
) -> str | None:
    """Return an error description if a verification record is missing, truncated, non-contiguous, or illegally terminated."""
    if not isinstance(record, dict):
        return "missing verification record"
    ticks = record.get("ticks")
    if type(ticks) is not int or ticks < 0:
        return "invalid tick count"
    if "outcome" not in record:
        return "missing outcome"
    outcome = record["outcome"]
    outcome_err = _validate_outcome(outcome)
    if outcome_err is not None:
        return outcome_err
    status = _outcome_status(outcome)
    if ticks == 0 and outcome is None:
        return "zero ticks executed without terminal outcome"
    if requested_ticks is not None:
        if type(requested_ticks) is not int or requested_ticks < 1:
            return f"invalid requested_ticks {requested_ticks!r}"
        if ticks > requested_ticks:
            return f"tick overshoot: requested {requested_ticks} ticks but executed {ticks} ticks"
        if ticks < requested_ticks:
            if outcome is None:
                return (
                    f"truncated without terminal outcome: requested {requested_ticks} ticks "
                    f"but stopped at tick {ticks} with outcome=None"
                )
            if status == "timeout":
                return (
                    f"premature timeout: requested {requested_ticks} ticks "
                    f"but timed out early at tick {ticks}"
                )
            if status not in _NATURAL_TERMINAL or ticks == 0:
                return (
                    f"invalid early termination: requested {requested_ticks} ticks "
                    f"but stopped at tick {ticks} with status={status!r}"
                )
    cs = record.get("checksums")
    if not isinstance(cs, dict):
        return "missing checksums"
    for key in ("world", "events", "orders", "receipts"):
        if not isinstance(cs.get(key), str) or not cs[key]:
            return f"missing or invalid checksums.{key}"
    for key in ("events_total", "orders_total", "receipts_total"):
        val = cs.get(key)
        if type(val) is not int or val < 0:
            return f"missing or invalid checksums.{key}"
    if "ticks" in cs and cs["ticks"] != ticks:
        return "checksums.ticks disagrees with ticks"
    if "outcome" in cs and cs["outcome"] != outcome:
        return "checksums.outcome disagrees with outcome"
    if not require_per_tick:
        return None
    if not record.get("per_tick"):
        return "per-tick verification requested but per_tick flag is false"
    rows = record.get("rows")
    if not isinstance(rows, list):
        return "missing per-tick trace rows"
    if len(rows) != ticks:
        return f"incomplete per-tick trace: declared {ticks} ticks but got {len(rows)} rows"
    for expected_tick, item in enumerate(rows, 1):
        if not isinstance(item, (tuple, list)) or len(item) != 2:
            return f"malformed per-tick row at index {expected_tick}"
        tick_no, payload = item
        if tick_no != expected_tick:
            return f"non-contiguous per-tick trace: expected tick {expected_tick}, got {tick_no!r}"
        if not isinstance(payload, dict):
            return f"malformed per-tick payload at tick {expected_tick}"
        for key in _REQUIRED_ROW_KEYS:
            if not isinstance(payload.get(key), str) or not payload[key]:
                return f"missing per-tick {key} digest at tick {expected_tick}"
    if ticks > 0 and rows[-1][1]["world"] != cs["world"]:
        return "final per-tick world checksum disagrees with checksums.world"
    return None


def _inspect_timed_samples(samples: list[dict] | tuple[dict, ...], reference: dict) -> dict:
    """Verify timed repeats against the Python reference and disclose exactly which fields were checked."""
    if not samples:
        return dict(
            incomplete_reason=None,
            mismatch=None,
            checked=[],
            unchecked=list(_ALL_PARITY_FIELDS),
            note="no timed repeats provided; parity reflects the dedicated untimed verification pass only",
        )
    ref_cs = reference["checksums"]
    for idx, sample in enumerate(samples):
        if (
            not isinstance(sample, dict)
            or type(sample.get("ticks")) is not int
            or sample["ticks"] < 0
            or "outcome" not in sample
            or not isinstance(sample.get("world"), str)
            or not sample["world"]
        ):
            return dict(
                incomplete_reason=f"timed repeat sample {idx} is missing required ticks, outcome, or world checksum",
                mismatch=None,
                checked=[],
                unchecked=list(_ALL_PARITY_FIELDS),
                note="timed repeat sample lacked required final-state fields",
            )

    checked = ["ticks", "outcome", "world"]
    unchecked = []
    timed_parts = []

    if any(s["ticks"] != reference["ticks"] for s in samples):
        timed_parts.append("timed_ticks")
    if any(s["outcome"] != reference["outcome"] for s in samples):
        timed_parts.append("timed_outcome")
    if any(s["world"] != ref_cs["world"] for s in samples):
        timed_parts.append("timed_world")
    if any(s["ticks"] != samples[0]["ticks"] for s in samples):
        timed_parts.append("repeat_ticks_drift")
    if any(s["outcome"] != samples[0]["outcome"] for s in samples):
        timed_parts.append("repeat_outcome_drift")
    if any(s["world"] != samples[0]["world"] for s in samples):
        timed_parts.append("repeat_world_drift")

    for field in ("events", "orders", "receipts"):
        present = [field in s and isinstance(s[field], str) and bool(s[field]) for s in samples]
        if all(present):
            checked.append(field)
            if any(s[field] != ref_cs[field] for s in samples):
                timed_parts.append(f"timed_{field}")
            if any(s[field] != samples[0][field] for s in samples):
                timed_parts.append(f"repeat_{field}_drift")
        else:
            unchecked.append(field)
            if any(field in s and s[field] != ref_cs[field] for s in samples):
                timed_parts.append(f"timed_{field}")
        total_key = f"{field}_total"
        if any(total_key in s and s[total_key] != ref_cs[total_key] for s in samples):
            if f"timed_{field}" not in timed_parts:
                timed_parts.append(f"timed_{field}")

    if unchecked:
        note = (
            f"dedicated untimed verification pass checked all fields ({', '.join(_ALL_PARITY_FIELDS)}); "
            f"{len(samples)} timed repeat(s) checked {', '.join(checked)} only "
            f"({', '.join(unchecked)} not hooked during timed repeats)"
        )
    else:
        note = (
            f"dedicated untimed verification pass and all {len(samples)} timed repeat(s) "
            f"checked {', '.join(checked)}"
        )

    mismatch = (
        dict(tick=min(s["ticks"] for s in samples), parts=timed_parts)
        if timed_parts
        else None
    )
    return dict(
        incomplete_reason=None,
        mismatch=mismatch,
        checked=checked,
        unchecked=unchecked,
        note=note,
    )


def _unverified_parity(
    reference: dict | None,
    candidate: dict | None,
    samples: list[dict] | tuple[dict, ...],
    *,
    verify_ticks: bool,
    reason: str,
    requested_ticks: int | None = None,
    timed_note: str = "",
) -> dict:
    return dict(
        status="unverified",
        scope="unverified",
        compared_against_python=False,
        verified_per_tick=False,
        verified_final_state=False,
        exact_match=False,
        final_state_match=False,
        per_tick_match=False if verify_ticks else None,
        first_mismatch=None,
        ticks_verified=0,
        requested_ticks=requested_ticks,
        termination="invalid",
        reference_ticks=reference.get("ticks") if isinstance(reference, dict) else None,
        candidate_ticks=candidate.get("ticks") if isinstance(candidate, dict) else None,
        verification_pass_checked=[],
        timed_repeats_count=len(samples),
        timed_repeats_checked_fields=[],
        timed_repeats_unchecked_fields=list(_ALL_PARITY_FIELDS),
        timed_repeats_full_parity=False,
        timed_repeats_note=timed_note or "comparison did not complete cleanly",
        reason=reason,
    )


def compare_parity(
    reference: dict | None,
    candidate: dict | None,
    samples: list[dict] | tuple[dict, ...] = (),
    *,
    verify_ticks: bool = True,
    requested_ticks: int | None = None,
) -> dict:
    """Compare a candidate run against an independent Python reference.

    Never returns ``exact_match=True`` when no Python reference is available, when a trace
    is truncated/non-contiguous/inconsistent, when a run terminates illegally relative to
    ``requested_ticks`` (premature timeout, overshoot, or unterminated truncation), or when
    comparison was not executed. Clearly distinguishes ``per_tick_match``,
    ``final_state_match``, ``unverified``, and ``mismatch``, and explicitly discloses which
    fields were checked on the untimed verification pass vs the timed repeats.
    """
    if reference is None or candidate is None:
        return _unverified_parity(
            reference,
            candidate,
            samples,
            verify_ticks=verify_ticks,
            requested_ticks=requested_ticks,
            reason="missing independent Python reference or candidate verification output",
        )
    ref_err = _validate_record(reference, require_per_tick=verify_ticks, requested_ticks=requested_ticks)
    if ref_err is not None:
        return _unverified_parity(
            reference,
            candidate,
            samples,
            verify_ticks=verify_ticks,
            requested_ticks=requested_ticks,
            reason=f"invalid Python reference verification record: {ref_err}",
        )
    cand_err = _validate_record(candidate, require_per_tick=verify_ticks, requested_ticks=requested_ticks)
    if cand_err is not None:
        return _unverified_parity(
            reference,
            candidate,
            samples,
            verify_ticks=verify_ticks,
            requested_ticks=requested_ticks,
            reason=f"invalid candidate verification record: {cand_err}",
        )

    timed_info = _inspect_timed_samples(samples, reference)
    if timed_info["incomplete_reason"] is not None:
        return _unverified_parity(
            reference,
            candidate,
            samples,
            verify_ticks=verify_ticks,
            requested_ticks=requested_ticks,
            reason=timed_info["incomplete_reason"],
            timed_note=timed_info["note"],
        )

    ref_cs = reference["checksums"]
    cand_cs = candidate["checksums"]
    final_parts = []
    if reference["ticks"] != candidate["ticks"]:
        final_parts.append("ticks")
    if reference["outcome"] != candidate["outcome"]:
        final_parts.append("outcome")
    if ref_cs["world"] != cand_cs["world"]:
        final_parts.append("world")
    if ref_cs["events"] != cand_cs["events"] or ref_cs["events_total"] != cand_cs["events_total"]:
        final_parts.append("events")
    if ref_cs["orders"] != cand_cs["orders"] or ref_cs["orders_total"] != cand_cs["orders_total"]:
        final_parts.append("orders")
    if ref_cs["receipts"] != cand_cs["receipts"] or ref_cs["receipts_total"] != cand_cs["receipts_total"]:
        final_parts.append("receipts")
    final_mismatch = (
        dict(tick=min(reference["ticks"], candidate["ticks"]), parts=final_parts)
        if final_parts
        else None
    )

    timed_mismatch = timed_info["mismatch"]
    tick_mismatch = first_mismatch(reference["rows"], candidate["rows"]) if verify_ticks else None
    mismatch = tick_mismatch or final_mismatch or timed_mismatch
    ticks_verified = len(candidate["rows"]) if verify_ticks else 0
    termination = _classify_termination(candidate["ticks"], candidate["outcome"], requested_ticks)
    common_timed = dict(
        requested_ticks=requested_ticks,
        termination=termination,
        verification_pass_checked=list(_ALL_PARITY_FIELDS),
        timed_repeats_count=len(samples),
        timed_repeats_checked_fields=timed_info["checked"],
        timed_repeats_unchecked_fields=timed_info["unchecked"],
        timed_repeats_full_parity=bool(samples) and not timed_info["unchecked"],
        timed_repeats_note=timed_info["note"],
    )

    if mismatch is not None:
        return dict(
            status="mismatch",
            scope="per_tick" if verify_ticks else "final_state",
            compared_against_python=True,
            verified_per_tick=bool(verify_ticks),
            verified_final_state=True,
            exact_match=False,
            final_state_match=final_mismatch is None and timed_mismatch is None,
            per_tick_match=(tick_mismatch is None) if verify_ticks else None,
            first_mismatch=mismatch,
            ticks_verified=ticks_verified,
            reference_ticks=reference["ticks"],
            candidate_ticks=candidate["ticks"],
            **common_timed,
            reason=f"diverged from Python reference at tick {mismatch['tick']}: {', '.join(mismatch['parts'])}",
        )

    if verify_ticks:
        return dict(
            status="per_tick_match",
            scope="per_tick",
            compared_against_python=True,
            verified_per_tick=True,
            verified_final_state=True,
            exact_match=True,
            final_state_match=True,
            per_tick_match=True,
            first_mismatch=None,
            ticks_verified=ticks_verified,
            reference_ticks=reference["ticks"],
            candidate_ticks=candidate["ticks"],
            **common_timed,
            reason="",
        )

    return dict(
        status="final_state_match",
        scope="final_state",
        compared_against_python=True,
        verified_per_tick=False,
        verified_final_state=True,
        exact_match=True,
        final_state_match=True,
        per_tick_match=None,
        first_mismatch=None,
        ticks_verified=0,
        reference_ticks=reference["ticks"],
        candidate_ticks=candidate["ticks"],
        **common_timed,
        reason=(
            "per-tick verification disabled; dedicated untimed verification pass matched cross-backend "
            f"final world/event/order/receipt checksums, tick, and outcome against Python reference ({timed_info['note']})"
        ),
    )


def _overall_parity_status(runs: list[dict]) -> tuple[str, bool]:
    if not runs:
        return "unverified", False
    statuses = [r["parity"]["status"] for r in runs]
    if any(s == "mismatch" for s in statuses):
        return "mismatch", False
    if any(s == "unverified" for s in statuses):
        return "unverified", False
    if all(s == "per_tick_match" for s in statuses):
        return "per_tick_match", True
    if all(s in ("per_tick_match", "final_state_match") for s in statuses):
        return "final_state_match", True
    return "unverified", False


def _metrics(samples: list[dict], heap_peak: int | None) -> dict:
    walls = [s["wall_s"] for s in samples]
    cpus = [s["cpu_s"] for s in samples]
    ticks = samples[-1]["ticks"]
    hz = samples[-1]["hz"]
    sim_s = ticks / hz
    med_wall = median(walls)
    med_cpu = median(cpus)
    wall_valid = _valid_seconds(med_wall)
    cpu_valid = _valid_seconds(med_cpu)
    wall_reason = (
        ""
        if wall_valid
        else "median wall time was below valid timer resolution (<=0s); derived wall throughput metrics are null"
    )
    cpu_reason = (
        ""
        if cpu_valid
        else "median process CPU time was 0s (below OS timer resolution); derived CPU throughput metrics are null"
    )
    out = dict(
        repeats=len(samples),
        ticks=ticks,
        hz=hz,
        sim_seconds=round(sim_s, 4),
        wall_s=dict(median=round(med_wall, 6), min=round(min(walls), 6), max=round(max(walls), 6),
                    samples=[round(v, 6) for v in walls]),
        cpu_s=dict(median=round(med_cpu, 6), min=round(min(cpus), 6), max=round(max(cpus), 6),
                   samples=[round(v, 6) for v in cpus]),
        wall_valid=wall_valid,
        wall_insufficient_reason=wall_reason,
        cpu_valid=cpu_valid,
        cpu_insufficient_reason=cpu_reason,
        ms_per_tick_wall=round(med_wall * 1e3 / max(1, ticks), 4) if wall_valid else None,
        ms_per_tick_cpu=round(med_cpu * 1e3 / max(1, ticks), 4) if cpu_valid else None,
        ticks_per_s_wall=round(ticks / med_wall, 2) if wall_valid else None,
        ticks_per_s_cpu=round(ticks / med_cpu, 2) if cpu_valid else None,
        sim_x_realtime_wall=round(sim_s / med_wall, 3) if wall_valid else None,
        sim_x_realtime_cpu=round(sim_s / med_cpu, 3) if cpu_valid else None,
        matches_per_s_wall=round(1.0 / med_wall, 4) if wall_valid else None,
        matches_per_s_cpu=round(1.0 / med_cpu, 4) if cpu_valid else None,
        peak_rss_bytes=max((s["peak_rss_bytes"] for s in samples if s["peak_rss_bytes"] is not None), default=None),
        python_heap_peak_bytes=heap_peak,
    )
    if "rendered_pictures" in samples[-1]:
        pics = [s["rendered_pictures"] for s in samples]
        med_pics = median(pics)
        out["ui"] = dict(
            rendered_pictures_median=round(med_pics, 2),
            pictures_per_s_wall=round(med_pics / med_wall, 2) if wall_valid else None,
            max_frame_bytes=max(s["max_frame_bytes"] for s in samples),
            note="UI picture count only; not simulation throughput.",
        )
    return out


def compute_vs_python(ref_timing: dict, cand_timing: dict) -> dict:
    """Compute wall and CPU speedup ratios, respecting raw validity flags and returning null if either side is invalid."""
    ref_wall = ref_timing["wall_s"]["median"]
    cand_wall = cand_timing["wall_s"]["median"]
    ref_cpu = ref_timing["cpu_s"]["median"]
    cand_cpu = cand_timing["cpu_s"]["median"]

    ref_wall_ok = bool(ref_timing.get("wall_valid", True)) and _valid_seconds(ref_wall)
    cand_wall_ok = bool(cand_timing.get("wall_valid", True)) and _valid_seconds(cand_wall)
    if ref_wall_ok and cand_wall_ok:
        wall_speedup = round(ref_wall / cand_wall, 4)
        wall_reason = ""
    elif not ref_wall_ok and not cand_wall_ok:
        wall_speedup = None
        wall_reason = "both Python reference and candidate median wall time were below valid resolution (<=0s)"
    elif not ref_wall_ok:
        wall_speedup = None
        wall_reason = "Python reference median wall time was below valid resolution (<=0s)"
    else:
        wall_speedup = None
        wall_reason = "candidate median wall time was below valid resolution (<=0s)"

    ref_cpu_ok = bool(ref_timing.get("cpu_valid", True)) and _valid_seconds(ref_cpu)
    cand_cpu_ok = bool(cand_timing.get("cpu_valid", True)) and _valid_seconds(cand_cpu)
    if ref_cpu_ok and cand_cpu_ok:
        cpu_speedup = round(ref_cpu / cand_cpu, 4)
        cpu_reason = ""
    elif not ref_cpu_ok and not cand_cpu_ok:
        cpu_speedup = None
        cpu_reason = "both Python reference and candidate median process CPU time were below valid resolution"
    elif not ref_cpu_ok:
        cpu_speedup = None
        cpu_reason = "Python reference median process CPU time was below valid resolution"
    else:
        cpu_speedup = None
        cpu_reason = "candidate median process CPU time was below valid resolution"

    return dict(
        wall_speedup=wall_speedup,
        cpu_speedup=cpu_speedup,
        wall_valid=wall_speedup is not None,
        cpu_valid=cpu_speedup is not None,
        wall_insufficient_reason=wall_reason,
        cpu_insufficient_reason=cpu_reason,
    )


def benchmark(
    *,
    native_library: str | Path | None = None,
    configs: list[Preset] | None = None,
    scenes: tuple[str, ...] = ("per_xs", "skirmish"),
    modes: tuple[str, ...] = ("headless", "studio"),
    seed: int = 72,
    ticks: int | None = None,
    seconds: int | None = None,
    warmup: int = 1,
    repeats: int = 3,
    verify_ticks: bool = True,
    measure_heap: bool = True,
    require_executed: bool = False,
) -> dict:
    if warmup < 0 or repeats < 1:
        raise ValueError("warmup must be >= 0 and repeats must be >= 1")
    for mode in modes:
        if mode not in MODES:
            raise ValueError(f"unknown benchmark mode {mode!r}; expected subset of {MODES}")
    lib_path = str(native_library) if native_library is not None else None
    presets = configs if configs is not None else parse_configs(None, has_library=lib_path is not None)
    needed = tuple(m for m in MODULES if any(m in p.modules for p in presets))
    lib_info = None
    if lib_path is not None:
        lib_info = inspect_library(lib_path, needed or MODULES, require_source_match=True)
    elif needed:
        raise ValueError("Rust configs require native_library")

    results = []
    all_executed_ok = True
    for scene_name in scenes:
        builder, _, hz, desc = SCENES[scene_name]
        applicable = SCENE_APPLICABLE_MODULES[scene_name]
        n_ticks = scene_ticks(scene_name, ticks=ticks, seconds=seconds)

        def make(fn=builder, s=seed, t=n_ticks):
            return fn(s, t)

        for mode in modes:
            display = "fast" if mode == "studio-fast" else "smooth"
            # Always establish an independent Python reference BEFORE running any candidate,
            # so parity never depends on --configs order (e.g. --configs core,python) or whether
            # 'python' appears before Rust configs.
            ref_scope = NativeScope.python(lib_info)
            ref_verify = (
                _verify_headless(make, ref_scope, n_ticks, per_tick=verify_ticks)
                if mode == "headless"
                else _verify_studio(make, ref_scope, n_ticks, display, per_tick=verify_ticks)
            )
            ref_timing = None
            mode_runs = []
            for preset in presets:
                v_scope = _open_scope(lib_path, preset, lib_info)
                verify_out = (
                    _verify_headless(make, v_scope, n_ticks, per_tick=verify_ticks)
                    if mode == "headless"
                    else _verify_studio(make, v_scope, n_ticks, display, per_tick=verify_ticks)
                )

                # Warmup + measured repeats with fresh scopes so counters reflect one run cleanly.
                for _ in range(warmup):
                    w_scope = _open_scope(lib_path, preset, lib_info)
                    if mode == "headless":
                        _time_headless_once(make, w_scope, n_ticks)
                    else:
                        _time_studio_once(make, w_scope, n_ticks, display)

                samples = []
                last_scope = None
                for _ in range(repeats):
                    t_scope = _open_scope(lib_path, preset, lib_info)
                    sample = (
                        _time_headless_once(make, t_scope, n_ticks)
                        if mode == "headless"
                        else _time_studio_once(make, t_scope, n_ticks, display)
                    )
                    samples.append(sample)
                    last_scope = t_scope

                heap_peak = (
                    _measure_heap(make, _open_scope(lib_path, preset, lib_info), n_ticks, mode)
                    if measure_heap
                    else None
                )
                timing = _metrics(samples, heap_peak)
                if preset.id == "python":
                    ref_timing = timing

                execution = verify_out["execution"] if verify_out is not None else last_scope.report(started=True)
                parity = compare_parity(
                    ref_verify,
                    verify_out,
                    samples,
                    verify_ticks=verify_ticks,
                    requested_ticks=n_ticks,
                )
                unused = [m for m in preset.modules if not execution["modules"][m]["called"]]
                inapplicable = [m for m in preset.modules if m not in applicable]
                if require_executed and unused:
                    all_executed_ok = False

                run_row = dict(
                    scene=scene_name,
                    scene_description=desc,
                    scene_applicable_modules=list(applicable),
                    mode=mode,
                    config=preset.id,
                    label=preset.label,
                    modules=list(preset.modules),
                    seed=seed,
                    requested_ticks=n_ticks,
                    hz=hz,
                    parity=parity,
                    checksums=verify_out["checksums"],
                    timing=timing,
                    vs_python=None,
                    execution=execution,
                    unused_enabled_modules=unused,
                    inapplicable_enabled_modules=inapplicable,
                )
                mode_runs.append(run_row)

            # Populate vs_python after all configs in this (scene, mode) finish so config order
            # (e.g. --configs core,python) never drops speedup comparisons.
            if ref_timing is not None:
                for run_row in mode_runs:
                    if run_row["config"] != "python":
                        run_row["vs_python"] = compute_vs_python(ref_timing, run_row["timing"])
            results.extend(mode_runs)

    parity_status, all_parity_ok = _overall_parity_status(results)
    cpu_insufficient_runs = [
        f"{r['scene']}/{r['mode']}/{r['config']}"
        for r in results
        if not r["timing"]["cpu_valid"] or (r["vs_python"] is not None and not r["vs_python"]["cpu_valid"])
    ]
    return dict(
        schema=SCHEMA,
        ok=all_parity_ok and all_executed_ok,
        parity_ok=all_parity_ok,
        parity_status=parity_status,
        executed_ok=all_executed_ok,
        cpu_timing_valid=not cpu_insufficient_runs,
        cpu_insufficient_runs=cpu_insufficient_runs,
        platform=f"{system()} {machine()}",
        python=python_version(),
        versions=dict(VERSIONS),
        native_configured=lib_path is not None,
        library=lib_info,
        notes=list(HONEST_NOTES),
        runs=results,
    )


_STATUS_TAGS = {
    "per_tick_match": "PER-TICK OK",
    "final_state_match": "FINAL-STATE OK",
    "unverified": "UNVERIFIED",
    "mismatch": "MISMATCH",
}


def _format_summary(report: dict) -> str:
    cpu_valid = report.get("cpu_timing_valid", True)
    lines = [
        f"Schema: {report['schema']} | parity_status={report.get('parity_status', 'unknown')} "
        f"| parity_ok={report['parity_ok']} | cpu_timing_valid={cpu_valid} "
        f"| native_configured={report['native_configured']}"
    ]
    for run in report["runs"]:
        t = run["timing"]
        if t.get("wall_valid", True) and t.get("ms_per_tick_wall") is not None and t.get("ticks_per_s_wall") is not None:
            wall_part = f"wall={t['wall_s']['median']}s ({t['ms_per_tick_wall']}ms/t, {t['ticks_per_s_wall']}t/s)"
        else:
            wall_part = f"wall={t['wall_s']['median']}s (insufficient_wall_res)"
        if t.get("cpu_valid", True) and t.get("ticks_per_s_cpu") is not None:
            cpu_part = f"cpu={t['cpu_s']['median']}s"
        else:
            cpu_part = f"cpu={t['cpu_s']['median']}s (insufficient_cpu_res)"
        vs = ""
        if run["vs_python"]:
            w_sp = f"{run['vs_python']['wall_speedup']}x" if run["vs_python"]["wall_speedup"] is not None else "n/a"
            c_sp = f"{run['vs_python']['cpu_speedup']}x" if run["vs_python"]["cpu_speedup"] is not None else "n/a"
            vs = f" | wall={w_sp} cpu={c_sp}"
        ui = ""
        if "ui" in t:
            pps = f"{t['ui']['pictures_per_s_wall']}/s" if t["ui"]["pictures_per_s_wall"] is not None else "n/a"
            ui = f" | ui_pics={t['ui']['rendered_pictures_median']} ({pps})"
        called = ",".join(run["execution"]["called"]) or "python"
        status = _STATUS_TAGS.get(run["parity"].get("status"), "UNVERIFIED")
        lines.append(
            f"  [{status}] {run['scene']}/{run['mode']}/{run['config']}: "
            f"{t['ticks']}t {wall_part} {cpu_part}{vs}{ui} | called={called}"
        )
    insufficient = report.get("cpu_insufficient_runs") or []
    if insufficient:
        lines.append(
            f"Note: CPU timer resolution insufficient (0s median process CPU time) on {len(insufficient)} run(s): "
            f"{', '.join(insufficient)}; derived CPU throughput and cpu_speedup are null/n/a."
        )
    return "\n".join(lines)


def main(argv=None):
    cli = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )
    cli.add_argument("--native-library", type=Path, help="trusted local absolute path to source-matched aoes_native library")
    cli.add_argument(
        "--configs",
        help="comma-separated backend configs, e.g. python,core,combat,core+combat,all (default: python, or python + all 6 + all when library given)",
    )
    cli.add_argument(
        "--scenes",
        default="per_xs,skirmish",
        help=f"comma-separated scenes from {','.join(SCENES)} (default: per_xs,skirmish)",
    )
    cli.add_argument(
        "--modes",
        default="headless,studio",
        help=f"comma-separated runners from {','.join(MODES)} (default: headless,studio)",
    )
    cli.add_argument("--seed", type=int, default=72)
    duration = cli.add_mutually_exclusive_group()
    duration.add_argument("--ticks", type=int, help="override simulation ticks per scene")
    duration.add_argument("--seconds", type=int, help="override simulated seconds per scene")
    cli.add_argument("--warmup", type=int, default=1, help="unmeasured warmup runs per config")
    cli.add_argument("--repeats", type=int, default=3, help="measured timed runs per config")
    cli.add_argument("--no-verify-ticks", action="store_true", help="skip per-tick world/event/order checksum verification")
    cli.add_argument("--no-heap", action="store_true", help="skip isolated tracemalloc Python heap probe")
    cli.add_argument(
        "--require-executed",
        action="store_true",
        help="return exit code 3 if any enabled Rust module recorded zero calls in a run",
    )
    cli.add_argument("--output", type=Path, help="write new JSON report (refuses to overwrite existing files)")
    args = cli.parse_args(argv)
    try:
        if args.output and (args.output.exists() or args.output.is_symlink()):
            raise FileExistsError(f"output already exists: {args.output}")
        scenes = tuple(s.strip() for s in args.scenes.split(",") if s.strip())
        modes = tuple(m.strip() for m in args.modes.split(",") if m.strip())
        if not scenes:
            raise ValueError("scenes must not be empty")
        if not modes:
            raise ValueError("modes must not be empty")
        presets = parse_configs(args.configs, has_library=args.native_library is not None)
        report = benchmark(
            native_library=args.native_library,
            configs=presets,
            scenes=scenes,
            modes=modes,
            seed=args.seed,
            ticks=args.ticks,
            seconds=args.seconds,
            warmup=args.warmup,
            repeats=args.repeats,
            verify_ticks=not args.no_verify_ticks,
            measure_heap=not args.no_heap,
            require_executed=args.require_executed,
        )
    except (ValueError, TypeError, KeyError, OSError, AttributeError, RuntimeError) as exc:
        cli.error(str(exc))

    text = json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(text + "\n")
    print(_format_summary(report), file=sys.stderr)
    if not args.output:
        print(text)
    if not report["parity_ok"]:
        return 1
    if not report["executed_ok"]:
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
