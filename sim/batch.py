"""Repeatable CPU batches with isolated worlds and optional serial parity checks."""
from __future__ import annotations

import argparse
import atexit
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from contextvars import Context, copy_context
from hashlib import sha256
import json
from multiprocessing import get_context
import os
from pathlib import Path
import sys
from time import perf_counter

from . import output as cli_output
from . import native
from .native import evidence
from .arena import Arena, Army, setup as arena_setup
from .rules import RESOURCES, Rules, digest, integer, number
from .run import run
from .scenario import reset

_NATIVE_CALL_KEYS = ("visible", "straight", "route", "advance")
_worker_profiles = None
_worker_native_cm = None
_worker_native = None
_worker_library = None


def _peak():
    """Process lifetime peak working set. No third-party monitoring or cross-process reads."""
    if sys.platform == "win32":
        import ctypes as ct

        class Counters(ct.Structure):
            _fields_ = [("cb", ct.c_uint32), ("faults", ct.c_uint32),
                        ("peak", ct.c_size_t), ("rest", ct.c_size_t * 7)]
        info = Counters()
        info.cb = ct.sizeof(info)
        handle = ct.c_void_p(ct.windll.kernel32.GetCurrentProcess())
        if ct.windll.psapi.GetProcessMemoryInfo(handle, ct.byref(info), info.cb):
            return info.peak
    elif sys.platform in ("linux", "darwin"):
        from resource import RUSAGE_SELF, getrusage
        return getrusage(RUSAGE_SELF).ru_maxrss * (1 if sys.platform == "darwin" else 1024)
    return None


def _read(path):
    return json.loads(Path(path).read_text(encoding="utf8"))


def _profile(value):
    if isinstance(value, Rules):
        return value
    if isinstance(value, (str, Path)):
        value = _read(value)
    if not isinstance(value, dict):
        raise ValueError("expected a rules document, Rules or file path")
    # Use the same strict schema as a direct Rules.load(), including
    # civilizations and the built-in (not path-based) reference inheritance.
    return Rules.from_dict(value)


def _profiles(rules, profiles):
    if "default" in profiles:
        raise ValueError("use rules for the default profile")
    sources = {}
    for name, value in {"default": rules, **profiles}.items():
        if not isinstance(name, str) or not name:
            raise ValueError("nonempty profile names required")
        try:
            obj = Rules.load() if name == "default" and value is None else _profile(value)
            # MappingProxyType cannot cross spawn. Serialize once per profile and
            # rebuild immutable values once per worker, never once per game.
            doc = obj.export()
            if Rules.from_dict(doc).fingerprint != obj.fingerprint:
                raise ValueError("rule fingerprint changed during serialization")
            sources[name] = doc
        except (ValueError, TypeError, KeyError, AttributeError, OSError) as exc:
            sources[name] = f"invalid profile {name!r}: {exc}"
    return sources


def _unpack(sources):
    return {k: Rules.from_dict(v) if isinstance(v, dict) else v for k, v in sources.items()}


def _army(value):
    if isinstance(value, dict) and "roster" in value:
        return Army(**value)
    return Army(value)


def _setup(job, profiles):
    unknown = job.keys() - {"id", "mode", "config", "seed", "profile", "reverse", "book", "wildlife"}
    if unknown:
        raise ValueError(f"unsupported job options: {sorted(unknown)}")
    name = job.get("profile", "default")
    if name not in profiles:
        raise ValueError(f"unknown profile {name!r}")
    rules = profiles[name]
    if isinstance(rules, str):
        raise ValueError(rules)
    mode, config = job["mode"], job["config"]
    if not isinstance(config, dict):
        raise ValueError("expected a configuration object")
    if "book" in job and (mode != "match" or not isinstance(job["book"], dict)):
        raise ValueError("use an inline openings document only in match mode")
    if "wildlife" in job and mode != "match":
        raise ValueError("wildlife only applies to match mode")
    reverse = job.get("reverse", False)
    if type(reverse) is not bool:
        raise ValueError("reverse must be boolean")
    seed = integer(job["seed"]) if "seed" in job else None
    if mode == "scenario":
        if reverse:
            raise ValueError("mirror scenario geometry explicitly")
        seed = integer(config.get("seed", 0)) if seed is None else seed
        return reset(config, seed=seed, rules=rules, trace=True), {}, 1
    if mode == "coastal":
        from dataclasses import replace
        from .coastal import check_limits, setup
        coast = dict(config)
        systems = coast.pop("systems", None)
        cfg = check_limits(coast, rules=rules)
        changes = {}
        if seed is not None:
            changes["seed"] = seed
        if "reverse" in job:
            changes["reverse"] = reverse
        if changes:
            cfg = replace(cfg, **changes)
        w, controllers = setup(cfg, rules=rules, trace=True, systems=systems)
        interval = cfg.interval_s
    elif mode == "armies":
        from .armies import setup
        from .session.codec import Limits
        w, controllers = setup(config, seed=0 if seed is None else seed, rules=rules,
                               reverse=reverse, trace=True, limits=Limits())
        interval = config.get("interval", 1.0)
    elif mode == "arena":
        options = dict(config)
        spec = Arena(_army(options.pop("left")), _army(options.pop("right")), **options)
        w, controllers = arena_setup(spec, seed=0 if seed is None else seed, rules=rules,
                                     reverse=reverse, trace=True)
        interval = spec.interval
    elif mode == "match":
        from . import wildlife as wildlife_mod
        from .match import Match, openings, setup
        spec = Match(**config)
        book = job["book"] if "book" in job else None
        if "wildlife" in job:
            wspec = job["wildlife"]
            if wspec is None or (isinstance(wspec, str) and not wspec.strip()):
                raise ValueError("batch job wildlife cannot be empty or null")
            book = wildlife_mod.opening(openings(book), wspec, rules=rules)
        options = {"book": book} if book is not None else {}
        w, controllers = setup(spec, seed=0 if seed is None else seed, rules=rules,
                               reverse=reverse, trace=True, **options)
        interval = spec.interval
    else:
        raise ValueError(f"unsupported batch mode {mode!r}")
    every = w.ticks(number(interval, .001))
    if abs(every / w.hz - interval) > 1e-8:
        raise ValueError("interval must align with world ticks")
    return w, controllers, interval


class _Trajectory:
    """Retain every event and decision-boundary position in a rolling digest."""

    def __init__(self):
        self.stream = sha256()
        self.samples = 0
        self.events = 0

    def __call__(self, world):
        state = [(u.id, u.kind, u.x, u.y, u.hp, u.inside, u.cargo) for u in world.units.values()]
        self.stream.update(bytes.fromhex(digest([world.tick, state, world.events])))
        self.samples += 1
        self.events += len(world.events)
        # The controller only sees View. Keep the counters but bound log memory
        # to a single controller interval, even on very long games.
        world.events.clear()


def _run_job(job, profiles):
    row = dict(id=job["id"])
    started = False
    try:
        row["input"] = digest(job)
        w, controllers, interval = _setup(job, profiles)
        started = True
        trajectory = _Trajectory()
        result = run(w, controllers, interval=interval, sample=trajectory)
        if trajectory.events != sum(result["events"].values()):
            raise AssertionError("incomplete event trace")
        row.update(status="ok", result=result, samples=trajectory.samples, events=trajectory.events,
                   trajectory=trajectory.stream.hexdigest(), state=w.checksum())
    except Exception as exc:
        # A failed simulation must not become a loss or cancel unrelated jobs.
        invalid = not started and isinstance(exc, (TypeError, KeyError, ValueError, ImportError, OSError))
        row.update(status="unsupported" if invalid else "error", error=f"{type(exc).__name__}: {exc}")
    return row


def _one(job, profiles, api=None, library=None):
    before = evidence.measure(api) if api is not None else None
    try:
        row = copy_context().run(_run_job, job, profiles)
    finally:
        used = None
        if api is not None:
            used = dict(stats=evidence.since(api, before), library=library)
    return row, os.getpid(), _peak(), used


def _preflight_native(path):
    with native.use_native(path) as api:
        if api is None:
            raise RuntimeError("native library did not provide an active handle")
        return api.path if isinstance(getattr(api, "path", None), str) else os.fspath(path)


def _close_worker_native():
    global _worker_native_cm, _worker_native, _worker_library
    cm = _worker_native_cm
    _worker_native_cm = None
    _worker_native = _worker_library = None
    if cm is not None:
        cm.__exit__(None, None, None)


atexit.register(_close_worker_native)


def _init_worker(sources, native_path=None):
    global _worker_profiles, _worker_native_cm, _worker_native, _worker_library
    _close_worker_native()
    _worker_profiles = _unpack(sources)
    if native_path is not None:
        cm = native.use_native(native_path)
        api = cm.__enter__()
        if api is None:
            cm.__exit__(None, None, None)
            raise RuntimeError("native library did not provide an active handle")
        _worker_native_cm = cm
        _worker_native = api
        _worker_library = evidence.library(native_path, api)


def _worker(job):
    return _one(job, _worker_profiles, _worker_native, _worker_library)


def _native_summary(jobs, workers, used):
    """Coverage per worker and per job. A worker passes on its own work, never on the total."""
    by_worker, by_job, problems = {}, [], []
    for job, status, pid, part in used:
        row = by_worker.setdefault(pid, dict(worker=len(by_worker) + 1, jobs=[], **evidence.zero()))
        row["jobs"].append(job)
        evidence.add(row, part["stats"])
        by_job.append(dict(id=job, worker=row["worker"], status=status, **part["stats"],
                           uncovered=evidence.uncovered(part["stats"])))
        if status != "ok":
            problems.append(f"job {job}: {status}")
    rows = list(by_worker.values())
    for row in rows:
        row["uncovered"] = evidence.uncovered(row)
        problems += [f"worker {row['worker']}: {k} never completed in the library"
                     for k in row["uncovered"]]
        problems += [f"worker {row['worker']}: {n} failed {k} call(s)"
                     for k, n in row["failed"].items() if n]
    expected = min(workers, len(jobs))
    if len(rows) < expected:
        problems.append(f"only {len(rows)} of {expected} workers received a job")
    seen = [part["library"] for *_, part in used]
    problems += [f"library: {text}" for text in dict.fromkeys(t for i in seen for t in i["problems"])]
    if any(info != seen[0] for info in seen):
        problems.append("library: workers loaded different builds")
    return dict(status="incomplete" if problems else "pass", problems=problems,
                library=seen[0], workers=rows, jobs=by_job)


def _index(rows):
    by_id = {}
    for row in rows:
        key = row.get("id") if isinstance(row, dict) else None
        if not isinstance(key, str) or not key or key in by_id:
            raise ValueError("each job needs a unique nonempty string id")
        by_id[key] = row
    if not by_id:
        raise ValueError("empty batch")
    return by_id


def run_batch(jobs, *, workers=1, rules=None, profiles=None, native_library=None):
    """Evaluate a sequence of JSON jobs in order. Each world has its own seed and slots."""
    integer(workers, 1)
    start = perf_counter()
    jobs = list(_index(jobs).values())
    if any(j.get("mode") == "match" and "book" not in j for j in jobs):
        book = _read(Path(__file__).with_name("openings.json"))
        jobs = [dict(j, book=book) if j.get("mode") == "match" and "book" not in j else j
                for j in jobs]
    sources = _profiles(rules, profiles or {})
    rows, peaks = [], {}
    native_calls = {k: 0 for k in _NATIVE_CALL_KEYS} if native_library is not None else None
    native_used = []

    def collect(results):
        for row, pid, peak, used in results:
            rows.append(row)
            if peak is not None:
                peaks[pid] = max(peaks.get(pid, 0), peak)
            if native_calls is not None and used:
                native_used.append((row["id"], row["status"], pid, used))
                for key, count in used["stats"]["calls"].items():
                    native_calls[key] += count

    if workers == 1:
        loaded = _unpack(sources)
        if native_library is not None:
            with native.use_native(native_library) as api:
                if api is None:
                    raise RuntimeError("native library did not provide an active handle")
                info = evidence.library(native_library, api)
                collect(_one(job, loaded, api, info) for job in jobs)
        else:
            collect(_one(job, loaded) for job in jobs)
    else:
        native_path = _preflight_native(native_library) if native_library is not None else None
        with ProcessPoolExecutor(max_workers=workers, mp_context=get_context("spawn"),
                                 initializer=_init_worker, initargs=(sources, native_path)) as pool:
            collect(pool.map(_worker, jobs, chunksize=1))
    elapsed = perf_counter() - start
    completed = [r["result"] for r in rows if r["status"] == "ok"]
    ticks = sum(r["tick"] for r in completed)
    summary = dict(workers=workers, counts=dict(Counter(row["status"] for row in rows)),
                   elapsed_s=round(elapsed, 6), ticks=ticks,
                   games_per_s=round(len(completed) / elapsed, 3),
                   ticks_per_s=round(ticks / elapsed, 3),
                   executor_peaks_bytes=sorted(peaks.values()), parent_peak_bytes=_peak())
    if native_calls is not None:
        summary["native_calls"] = native_calls
        summary["native"] = _native_summary(jobs, workers, native_used)
    return dict(schema="sim.batch.results.v1", summary=summary, rows=rows)


def _player_errors(a, b):
    hp, stock = 0, 0
    empty = (0,) * len(RESOURCES)
    for owner in a.keys() | b.keys():
        left, right = a.get(owner, {}), b.get(owner, {})
        x, y = left.get("remaining_hp", {}), right.get("remaining_hp", {})
        hp = max([hp] + [abs(x.get(k, 0) - y.get(k, 0)) for k in x.keys() | y.keys()])
        for i in range(len(RESOURCES)):
            stock = max(stock, abs(left.get("stock", empty)[i] - right.get("stock", empty)[i]))
    return hp, stock


def compare(reference, candidate):
    """Join by unique ID. An unsupported or missing game never counts as a match."""
    if any(doc.get("schema") != "sim.batch.results.v1" for doc in (reference, candidate)):
        raise ValueError("expected two sim.batch.results.v1 documents")
    a, b = (_index(result["rows"]) for result in (reference, candidate))
    checks = []
    for key in dict.fromkeys([*a, *b]):
        x, y = a.get(key, {}), b.get(key, {})
        if x.get("status") != "ok" or y.get("status") != "ok":
            checks.append(dict(id=key, status="uncompared", reference=x.get("status", "missing"),
                               candidate=y.get("status", "missing")))
            continue
        left, right = x["result"], y["result"]
        hp, stock = _player_errors(left["players"], right["players"])
        same = dict(job=x["input"] == y["input"], rules=left["fingerprint"] == right["fingerprint"],
                    outcome=all(left[k] == right[k] for k in ("status", "winners")),
                    trajectory=all(x[k] == y[k] for k in ("trajectory", "events", "samples")),
                    state=x["state"] == y["state"], report=digest(left) == digest(right))
        checks.append(dict(id=key, status="match" if all(same.values()) else "mismatch",
                           same=same, tick_error=abs(left["tick"]-right["tick"]),
                           hp_error=hp, stock_error=stock))
    counts = Counter(r["status"] for r in checks)
    measured = [r for r in checks if r["status"] != "uncompared"]
    worst = {k: max((row[k] for row in measured), default=None)
             for k in ("tick_error", "hp_error", "stock_error")}
    return dict(all_match=counts["match"] == len(checks), counts=dict(counts),
                maximum=worst, rows=checks)


def benchmark_jobs(repeats=1):
    """Small mixed CPU workload. Seeds and geometry stay fixed across backends."""
    shore = _read(Path(__file__).with_name("examples") / "shore.json")
    arenas = {
        "field": dict(left="knight:6", right="pikeman:8,crossbowman:2"),
        "choke": dict(left=dict(roster="archer:8", tactic="focus"), right="militia:8",
                      terrain="choke", gap=3),
        "navy": dict(left="galley:5", right="fire_ship:4", terrain="water"),
    }
    jobs = []
    for i in range(integer(repeats, 1)):
        seed = 71+i
        for name, settings in arenas.items():
            for reverse in (False, True):
                jobs.append(dict(id=f"{name}-{seed}-{int(reverse)}", mode="arena", seed=seed,
                                 config=dict(settings, limit_s=90, jitter=.12), reverse=reverse))
        jobs.append(dict(id=f"shore-{seed}", mode="scenario", seed=seed, config=shore))
        config = dict(teams=[1, 1, 2], strategies=["rush", "balanced", "boom"],
                      terrain="coast" if i % 2 else "open", limit_s=90, hz=2, interval=3)
        jobs.append(dict(id=f"match-{seed}", mode="match", seed=seed, config=config))
    return jobs


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("file", nargs="?", type=Path, help="sim.batch.v1 JSON, default: mixed benchmark")
    cli.add_argument("--workers", type=int, default=1)
    cli.add_argument("--rules", type=Path, help="default sim.rules.v1 profile")
    cli.add_argument("--repeats", type=int, help="eight jobs per benchmark seed")
    cli.add_argument("--verify", action="store_true", help="also execute and compare a serial reference")
    cli.add_argument("--native-library", help="trusted local absolute path to C ABI v1 native library")
    cli_output.options(cli)
    args = cli.parse_args(argv)
    try:
        if args.output and args.output.exists():
            raise FileExistsError(args.output)
        if args.file is None:
            jobs = benchmark_jobs(args.repeats if args.repeats is not None else 1)
            profiles = {}
        else:
            if args.repeats is not None:
                raise ValueError("use --repeats only with the built-in benchmark")
            doc = _read(args.file)
            if doc["schema"] != "sim.batch.v1" or doc.keys() - {"schema", "jobs", "profiles"}:
                raise ValueError("expected sim.batch.v1 with jobs and optional profiles")
            from . import wildlife as wildlife_mod
            jobs = []
            for item in doc["jobs"]:
                if isinstance(item, dict) and isinstance(item.get("wildlife"), str):
                    wval = item["wildlife"]
                    if wval.strip() and wval not in (*wildlife_mod.DEMO_NAMES, "converted", "release_only"):
                        wpath = Path(wval)
                        if not wpath.is_absolute():
                            item = dict(item, wildlife=str(args.file.parent / wpath))
                jobs.append(item)
            profiles = {k: args.file.parent/v if isinstance(v, str) else v
                        for k, v in doc.get("profiles", {}).items()}
        from . import converted
        pair = converted.configured("match", args)
        if pair:
            profiles = converted.named_profiles(profiles)
            jobs = converted.bind_jobs(jobs, pair, converted.load("arena"))
        options = dict(rules=pair.rules if pair else args.rules, profiles=profiles)
        results = run_batch(jobs, workers=args.workers, native_library=args.native_library, **options)
        serial = Context().run(run_batch, jobs, **options) if args.verify else None
        if serial:
            results["reference"] = serial["summary"]
            results["comparison"] = compare(serial, results)
        path = cli_output.destination(args, "batch")
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("x", encoding="utf8", newline="\n") as file:
                json.dump(results, file, ensure_ascii=False, allow_nan=False)
                file.write("\n")
            cli_output.saved(args, path)
        if args.output:
            results = {k: v for k, v in results.items() if k != "rows"}
            if serial:
                results["comparison"].pop("rows")
        print(json.dumps(results, indent=2, allow_nan=False))
        if set(results["summary"]["counts"]) != {"ok"} or (
                serial and not results["comparison"]["all_match"]):
            raise SystemExit(1)
        # A verified native run also has to prove that Rust did the work.
        native_run = results["summary"].get("native")
        return 3 if serial and native_run and native_run["status"] != "pass" else 0
    except (ValueError, KeyError, TypeError, OSError, AttributeError, RuntimeError) as exc:
        cli.error(str(exc))


if __name__ == "__main__":
    sys.exit(main())
