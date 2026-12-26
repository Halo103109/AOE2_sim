"""Paired PER measurements on a fixed Studio opening. See docs/per-scan-study.md.

Run as a standalone, single-threaded process. Only the probed arm temporarily
wraps class methods. No per-instance service override or detail scan is used.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import ExitStack, contextmanager, nullcontext
from copy import deepcopy
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
import platform
from statistics import median
import subprocess
from time import perf_counter_ns, process_time_ns
from unittest.mock import patch

from sim import converted, match
from sim.native import _validate_path, ai
from sim.native.ai_check import cases, program
from sim.per.host_controller import HostController, for_match
from sim.per.host_restart import machine_digest
from sim.per.host_services import Services
from sim.per.host_vm import Frame, Machine
from sim.per.sources import MappingSource
from sim.rules import digest
from sim.studio.battle import Battle
from sim.studio.diagnose import _Tap
from sim.studio.imports import Library
from sim.studio.packages import LocalAI, registry
from sim.studio.scenes import DIFFICULTIES, Scenario, build
from sim.world import World

SCHEMA = "sim.per.scan-study.v1"
PUBLIC = ("script", "script-small", "services", "services-strict")
# At minimum=1 the first rule can start natively but cannot finish there.
SERVICES = b"""
(defrule (true) (unit-type-count 9999 > 0) => (do-nothing))
(defrule (can-train villager) => (train villager))
"""
FALLBACKS = {
    "short-stretch", "register-value", "xs-state", "budget", "service-loop",
    "error-or-approximation", "scan:probe-or-detail", "scan:unadapted-service",
    "scan:dynamic-constants", "scan:xs-syntax",
}


def opening(args):
    """Bind once, then fork this in-memory scenario for every run."""
    if args.ai is not None:
        profile = converted.load("match", args.profiles)
        scripts = registry(args.ai_config, *converted.script_catalog(profile)) if args.ai_config else {}
        if args.data_dir:
            library = Library(args.data_dir, profile, scripts)
            if library.error:
                raise ValueError("invalid registry")
            scripts = library.scripts()
        if args.ai not in scripts:
            raise ValueError("unregistered script")
        seat = {"ai": args.ai, "civ": args.civ, "difficulty": args.difficulty}
        scene = build({"mode": "match", "seed": args.seed, "seats": [seat, seat.copy()]},
                      profile, scripts=scripts)
        return scene, digest(profile.options)

    if args.case.startswith("services"):
        cfg, size, book = match.Match(interval=1), None, None
    else:
        cfg, size, book = cases()[args.case]
    book = match.openings(book)
    world, bots = match.setup(cfg, seed=args.seed, book=book)
    if size is None:
        local = LocalAI("public", MappingSource({"demo.per": SERVICES}), "demo.per",
                        approximate=args.case == "services")
        for k in bots:
            bots[k], _, _ = local.bind(cfg, k, args.difficulty, world.rules, seed=args.seed, book=book)
    else:
        script = program(size)
        for k in bots:
            bots[k] = for_match(script, cfg, k, seed=args.seed, book=book, rules=world.rules,
                                auto_gather=True)
    scene = Scenario({}, "match", [], args.seed, False, world, bots,
                     {k: world.ticks(cfg.interval) for k in bots}, {k: {} for k in bots}, cfg)
    return scene, digest(book)


class Meter:
    """Partition elapsed time at nested call boundaries, keeping inclusive totals separately."""

    def __init__(self):
        self.calls = Counter()
        self.exclusive = Counter()
        self.inclusive = Counter()
        self.active = "driver"

    def switch(self, name):
        now = perf_counter_ns()
        self.exclusive[self.active] += now - self.last
        self.active, self.last = name, now
        return now

    def wrap(self, original, name):
        def measured(obj, *args, **kwargs):
            label = name
            if name == "invoke":
                label = "service_fact" if args[2] else "service_action"
            if name == "approximation" and self.active == "service_fact":
                label = "fact_approximation"
            if name == "native_scan_call" and args[0] != "scan":
                return original(obj, *args, **kwargs)
            parent = self.active
            if parent == "python_resume" and label in ("native_run", "native_close", "service_finish"):
                parent = "scan"
            start = self.switch(label)
            self.calls[label] += 1
            try:
                result = original(obj, *args, **kwargs)
                # Machine.scan resumes its own loop here, until the next run/close.
                # If session() declined the scan, the loop ends at Services.finish.
                if ((label == "native_run" and 0 <= result[0] < obj.stop)
                        or (label == "native_prepare" and result is None)):
                    parent = "python_resume"
                    self.calls[parent] += 1
                return result
            finally:
                self.inclusive[label] += self.switch(parent) - start
        return measured

    @contextmanager
    def installed(self, native):
        methods = [
            (World, "observe", "observe"), (World, "issue", "issue"), (World, "step", "step"),
            (HostController, "__call__", "controller"), (HostController, "acknowledge", "acknowledge"),
            (Machine, "scan", "scan"), (Frame, "__init__", "frame"),
            (Frame, "approximate", "approximation"),
            (Services, "begin", "service_begin"), (Services, "finish", "service_finish"),
            (Services, "invoke", "invoke"), (Services, "unique", "service_unique"),
        ]
        if native:
            methods.extend([
                (ai.NativeAI, "session", "native_prepare"), (ai._Session, "run", "native_run"),
                (ai._Session, "close", "native_close"), (ai.NativeAI, "_call", "native_scan_call"),
            ])
        with ExitStack() as stack:
            for cls, method, name in methods:
                stack.enter_context(patch.object(cls, method, self.wrap(getattr(cls, method), name)))
            yield

    def verify(self, stats, ticks, execution):
        scans = sum(s["scans"] for s in stats.values())
        approximations = sum(s["approximations"] for s in stats.values())
        handoffs = sum(n for k, n in execution.get("fallback", {}).items() if k != "non_per")
        if (self.calls["scan"] != scans or self.calls["step"] != ticks
                or self.calls["python_resume"] != handoffs
                or self.calls["approximation"] + self.calls["fact_approximation"] != approximations
                or self.calls["native_scan_call"] != execution.get("calls", {}).get("scan", 0)):
            raise ValueError("incomplete timing")


def _fallback(reason):
    if reason.startswith("command:"):
        return "command"
    if reason.startswith(("sites:", "quotas:", "targets:", "controller:")):
        return "non_per"
    return reason if reason in FALLBACKS else "other"


def _native(before, after, steps):
    if after is None:
        return {"status": "not_loaded", "rules_native": 0, "steps_outside_rust": steps}
    # Counter subtraction would silently drop a regression or a disappeared reason.
    deltas = {k: after[k] - before[k] for k in ("rules_native", "xs_calls_native", "units_native")}
    rules = deltas["rules_native"]
    calls = Counter(after["calls"])
    calls.subtract(before["calls"])
    fallback = Counter(after["python"])
    fallback.subtract(before["python"])
    if (min(*deltas.values(), *calls.values(), *fallback.values()) < 0
            or rules > steps or (rules and not calls["scan"])):
        raise ValueError("inconsistent rule counters")
    reasons = Counter()
    for key, n in fallback.items():
        if n:
            reasons[_fallback(key)] += n
    return {"status": "executed" if rules else "no_rules", "calls": dict(calls), **deltas,
            "steps_outside_rust": steps - rules, "fallback": dict(reasons)}


def _state(scene):
    return {"world": scene.world.checksum(), "commanded": digest(scene.world.commanded),
            "machines": digest([machine_digest(c) for c in scene.controllers.values()])}


def _stats():
    return Counter(scans=0, steps=0, fired=0, batched=0, xs_calls=0, blocked=0,
                   commands=0, receipts=0, rejected=0, approximations=0, unavailable_or_unknown=0)


def _decision(taps, tick, stats):
    """Only in the untimed check. Row.serial is missing from tuple equality and JSON."""
    orders, receipts, scans = {}, {}, {}
    for k, tap in taps.items():
        if tap.last_view is None or tap.last_view.tick != tick:
            continue
        orders[k] = [asdict(o) for o in tap.orders]
        receipts[k] = [(*r, r.serial) for r in tap.receipts]
        scans[k] = [tap.steps, tap.fired, tap.xs_calls, tap.batched, tap.approximation_counts]
        row = stats[str(k)]
        row.update(scans=1, steps=tap.steps, fired=len(tap.fired), batched=tap.batched,
                   xs_calls=tap.xs_calls, blocked=len(tap.blocked), commands=len(tap.orders),
                   receipts=len(tap.receipts), rejected=sum(bool(r[2]) for r in tap.receipts),
                   approximations=sum(tap.approximation_counts.values()))
        for reason, n in tap.approximation_counts.items():
            if reason.startswith(("unavailable:", "resource:unavailable:", "private:unknown:")):
                row["unavailable_or_unknown"] += n
    return {"orders": digest(orders), "receipts": digest(receipts), "scans": digest(scans)}


class Difference(Exception):
    def __init__(self, tick, parts):
        self.tick, self.parts = tick, parts


def _compare(tick, expected, actual):
    if actual != expected:
        raise Difference(tick, sorted(k for k in actual.keys() | expected.keys()
                                      if k not in actual or k not in expected or actual[k] != expected[k]))


def _advance(battle, count, meter):
    cpu_start = process_time_ns()
    start = perf_counter_ns()
    if meter:
        meter.last = start
    battle.advance(count)
    end = meter.switch("driver") if meter else perf_counter_ns()
    return end - start, process_time_ns() - cpu_start


def _check_window(battle, stop, meter, ticks, stats, reference):
    world = battle.world
    while world.tick < stop and not battle.closed:
        tick, mark = world.tick, len(world.events)
        _advance(battle, 1, meter)
        if battle.error:
            break
        record = dict(**_state(battle.s), **_decision(battle.s.controllers, tick, stats),
                      events=digest(world.events[mark:]))
        if reference:
            if tick >= len(reference["ticks"]):
                raise Difference(tick, ["length"])
            _compare(tick, reference["ticks"][tick], record)
        ticks.append(record)


def _run(template, args, backend, probed, check, reference, baseline, progress):
    """One fresh game. The check uses a tap per seat. Timed controls have no taps or probes."""
    scene = deepcopy(template)
    world = scene.world
    world.trace = True
    battle = Battle(scene)
    initial = _state(scene)
    if reference:
        _compare(0, reference["initial"], initial)
    if check:
        scene.controllers = {k: _Tap(c) for k, c in scene.controllers.items()}
    end, width = args.seconds * world.hz, args.window * world.hz
    ticks, segments = [], []
    native = backend == "native"
    progress["phase"] = "load_native" if native else "start"
    context = ai.use_native_ai(args.native, minimum=args.minimum) if native else nullcontext()
    with context as api:
        while world.tick < end and not battle.closed:
            start = world.tick
            stop = min(start + width, end)
            progress.update(phase="check" if check else "timing", tick=start)
            meter = Meter() if probed else None
            before = api.report() if api else None
            cursor, counts = len(world.events), world.counts.copy()
            index = len(segments)
            if reference and index >= len(reference["segments"]):
                raise Difference(start, ["length"])
            elapsed = cpu = None
            with meter.installed(native) if meter else nullcontext():
                if check:
                    stats = {str(k): _stats() for k in scene.controllers}
                    _check_window(battle, stop, meter, ticks, stats, reference)
                else:
                    stats = baseline["segments"][index]["stats"]
                    elapsed, cpu = _advance(battle, stop - start, meter)
            if battle.error:
                progress.update(phase="battle", tick=world.tick)
                if check:
                    for k, tap in scene.controllers.items():
                        if tap.failure:
                            progress.update(phase="script", seat=k,
                                            approximation_required=tap.failure["kind"] == "approximate")
                raise ValueError("battle failed")
            progress.update(phase="evidence", tick=world.tick)
            events = world.events[cursor:]
            if Counter(e["event"] for e in events) != world.counts - counts:
                raise ValueError("incomplete trace")
            evidence = dict(**_state(scene), events=digest(events), tick=world.tick,
                            battle=digest([battle.decisions, battle.orders, battle.failed,
                                           battle.approximations]))
            if reference:
                _compare(world.tick, reference["segments"][index]["evidence"], evidence)
            steps = sum(s["steps"] for s in stats.values())
            after = api.report() if api else None
            execution = _native(before, after, steps)
            if baseline:
                _compare(world.tick, {"native_counters": baseline["segments"][index]["after"]},
                         {"native_counters": after})
            if meter:
                meter.verify(stats, world.tick-start, execution)
            segments.append({"evidence": evidence, "stats": stats, "after": after, "native": execution,
                             "start": start, "events": len(events), "elapsed": elapsed, "cpu": cpu,
                             "meter": meter})
    if reference and len(segments) != len(reference["segments"]):
        raise Difference(world.tick, ["length"])
    result = "window" if not world.outcome else (
        "clock" if world.outcome["status"] == "timeout" else "natural")
    return {"initial": initial, "ticks": ticks, "segments": segments, "stop": result}


def _timing(pairs, index):
    plain = [p[False]["segments"][index]["elapsed"] for p in pairs]
    instrumented = [p[True]["segments"][index] for p in pairs]
    probed = [s["elapsed"] for s in instrumented]
    calls, exclusive, inclusive = Counter(), Counter(), Counter()
    for segment in instrumented:
        meter = segment["meter"]
        if sum(meter.exclusive.values()) != segment["elapsed"]:
            raise ValueError("incomplete timing partition")
        calls.update(meter.calls)
        exclusive.update(meter.exclusive)
        inclusive.update(meter.inclusive)
    delta = [b-a for a, b in zip(plain, probed, strict=True)]
    return {"pairs": len(pairs), "plain_ns": plain, "probed_ns": probed, "probe_delta_ns": delta,
            "plain_cpu_ns": [p[False]["segments"][index]["cpu"] for p in pairs],
            "probed_cpu_ns": [s["cpu"] for s in instrumented],
            "median_plain_ns": median(plain), "median_probe_delta_ns": median(delta),
            "samples": dict(calls), "exclusive_ns": dict(exclusive),
            "inclusive_ns": {k: inclusive[k] for k in ("controller", "scan", "native_run")}}


def _version():
    path = Path(__file__).resolve()

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=path.parents[1], timeout=10,
                                       stderr=subprocess.DEVNULL).strip()

    try:
        head = git("rev-parse", "HEAD").decode()
        changed = bool(git("status", "--porcelain", "--untracked-files=no"))
    except (OSError, subprocess.SubprocessError):
        head = changed = None
    return {"commit": head, "tracked_changes": changed, "tool_sha256": sha256(path.read_bytes()).hexdigest(),
            "python": platform.python_version(), "system": platform.system(), "machine": platform.machine()}


def _experiment(scene, args, report, progress):
    backends = ["python"]
    if args.native:
        backends.append("native")
        progress["phase"] = "load_native"
        _validate_path(args.native)
        if not args.native.is_file():
            raise ValueError("missing library")
        report.update(minimum=args.minimum, native="not_attempted",
                      library_sha256=sha256(args.native.read_bytes()).hexdigest())

    baselines = {}
    timings = {b: [] for b in backends}

    def play(backend, probed, round_number):
        progress.update(backend=backend, probed=probed, round=round_number, tick=0, phase="setup")
        return _run(scene, args, backend, probed, round_number == 0,
                    baselines.get("python"), baselines.get(backend), progress)

    # A mismatch in the untimed check precludes any timing claim.
    for backend in backends:
        if backend == "native":
            report["native"] = "unverified"
        run = baselines[backend] = play(backend, False, 0)
        if backend == "native":
            ran = any(s["native"]["rules_native"] for s in run["segments"])
            report["native"] = "executed" if ran else "no_rules"
        play(backend, True, 0)

    # Reverse both orders, including a post-native pure Python reference.
    for r in range(1, args.repeats + 1):
        order = (False, True) if r % 2 else (True, False)
        for backend in (backends if r % 2 else backends[::-1]):
            timings[backend].append({p: play(backend, p, r) for p in order})
    return baselines, timings


def study(args):
    private = args.ai is not None
    progress = {"phase": "opening"}
    report = {"schema": SCHEMA, "training_eligible": False, "version": _version(),
              "case": "registered" if private else args.case, "seed": args.seed, "seconds": args.seconds,
              "window_s": args.window, "repeats": args.repeats, "native": "not_loaded"}
    try:
        if ai.current_ai() is not None:
            raise ValueError("already inside native AI context")
        scene, book = opening(args)
        w = scene.world
        seats = {str(k): {"period": scene.periods[k], "script_sha256": c.script.digest,
                          "rules": len(c.script.rules), "approximate": c.allow_approximate,
                          "labor": "shares" if c.shares_only else c.auto_gather}
                 for k, c in scene.controllers.items()}
        report.update(hz=w.hz, terrain=scene.configuration.terrain, limit_ticks=w.limit,
                      rules_sha256=w.rules.fingerprint, opening_sha256=book, seats=seats,
                      match_sha256=digest(asdict(scene.configuration)))
        if private:
            report["catalog_sha256"] = scene.controllers[1].catalog.digest
        if private or args.case.startswith("services"):
            report["difficulty"] = args.difficulty
        baselines, timings = _experiment(scene, args, report, progress)
        reference = baselines["python"]
        progress["phase"] = "summary"
        windows = []
        for i, base in enumerate(reference["segments"]):
            stop = base["evidence"]["tick"]
            row = {"start_tick": base["start"], "end_tick": stop, "ticks": stop-base["start"],
                   "events": base["events"], "seats": base["stats"],
                   "execution": baselines.get("native", reference)["segments"][i]["native"],
                   "timing": {b: _timing(pairs, i) for b, pairs in timings.items()}}
            if not private:
                row["end"] = base["evidence"]
            windows.append(row)
        report.update(status="uncovered" if report["native"] == "no_rules" else "matched",
                      checked_ticks=len(reference["ticks"]), stop=reference["stop"], windows=windows,
                      checked=["initial", "world", "commanded", "machines", "scans", "orders",
                               "receipts_with_serial", "events", "window_end"])
        if args.native:
            report["checked"].append("native_counters")
        if not private:
            report.update(initial=reference["initial"], trace_sha256=digest(reference["ticks"]))
    except Difference as exc:
        report.update(status="different", first_difference={"tick": exc.tick, "parts": exc.parts},
                      failed_run=progress)
    except Exception:
        # Exceptions, package names, registry keys and paths can all contain private text.
        if progress["phase"] == "load_native":
            report["native"] = "load_failed"
        report.update(status="failed", failed_run=progress)
    return report


class Parser(argparse.ArgumentParser):
    def error(self, message):
        super().error("invalid arguments, see --help")


def main(argv=None):
    cli = Parser(prog="python -m tools.per_scan_study", description=__doc__, allow_abbrev=False)
    source = cli.add_mutually_exclusive_group()
    source.add_argument("--case", choices=PUBLIC, default="script")
    source.add_argument("--ai", help="registered script key for both seats")
    cli.add_argument("--profiles", type=Path, help="parent of the verified live-v1 conversion")
    cli.add_argument("--ai-config", type=Path, help="trusted Studio registry")
    cli.add_argument("--data-dir", type=Path, help="Studio data root for imported packages")
    cli.add_argument("--civ", default="")
    cli.add_argument("--difficulty", choices=DIFFICULTIES, default="hardest")
    cli.add_argument("--seed", type=int, default=771)
    cli.add_argument("--seconds", type=int, default=30)
    cli.add_argument("--window", type=int, default=10, help="seconds per segment")
    cli.add_argument("--repeats", type=int, default=2, help="paired measurements after validation")
    cli.add_argument("--native", type=Path, help="absolute path to a trusted native AI library")
    cli.add_argument("--minimum", type=int, default=8)
    args = cli.parse_args(argv)
    if (not 0 <= args.seed < 2**31 or not 1 <= args.seconds <= 3000 or args.window < 1
            or args.minimum < 1 or args.repeats < 1):
        cli.error("range")
    if args.ai is not None:
        if not args.profiles or not (args.ai_config or args.data_dir):
            cli.error("missing registry")
    elif args.profiles or args.ai_config or args.data_dir or args.civ:
        cli.error("missing script")
    report = study(args)
    print(json.dumps(report, indent=2, sort_keys=True, allow_nan=False))
    return {"matched": 0, "different": 1, "failed": 2, "uncovered": 3}[report["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
