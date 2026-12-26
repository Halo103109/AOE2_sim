"""Tests for six-module native runtime wiring, security boundaries, Studio/batch isolation, and bench.

Tests in MockedWiringTests mock dynamic library handles to verify runtime wiring, ContextVar
isolation, multi-worker boundaries, Studio security/replay/branch continuity, and benchmark
reporting without requiring a Rust toolchain. They never claim to prove real Rust execution.

Tests in RealLibraryRuntimeTests require a real self-built library from sim/native:

    SIM_NATIVE_LIBRARY=/abs/path/libaoes_native.so python3 -B -m unittest sim.tests.test_native_runtime
"""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from contextlib import contextmanager, nullcontext, redirect_stderr, redirect_stdout
from contextvars import Context
from hashlib import sha256
from io import StringIO
import gzip
import json
from multiprocessing import get_context
import os
from pathlib import Path
import pickle
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import MagicMock, patch

from sim import __main__ as sim_cli
from sim import armies as armies_cli
from sim import batch
from sim.native import ai, bench, combat, command, economy, evidence, research, runtime, unified
from sim.native.runtime import (
    MODULES,
    NativeHost,
    NativeScope,
    active_modules,
    inspect_library,
    parse_modules,
    parse_preset,
    parse_presets,
)
from sim.model import Order
from sim.per.sources import MappingSource
from sim.session import Session
from sim.session import __main__ as session_cli
from sim.studio import __main__ as studio_cli
from sim.studio import diagnose as studio_diagnose
from sim.studio.archive import Store
from sim.studio.packages import LocalAI
from sim.studio.room import Room
from sim.studio.scenes import build
from sim.tests import studio_standin as standin
from sim.tests.test_batch_native import _IsolatedWorkerPool, _UnpickleableFakeLib, _arena_job, _match_job
from sim.tests.test_studio_branch import ARENA, BLASTS, MATCH, SCRIPTED, script as branch_script

LIBRARY = os.environ.get("SIM_NATIVE_LIBRARY") or os.environ.get("SIM_NATIVE_TEST_LIBRARY")
needs_library = unittest.skipUnless(LIBRARY, "set SIM_NATIVE_LIBRARY to a library built from sim/native")

_HOST_ENV_KEYS = (
    "AOE2_PROFILE_DIR",
    "AOE2_WILDLIFE_DIR",
    "AOE2_DATA_DIR",
    "AOE2_STUDIO_AI",
    "AOE2_STUDIO_NATIVE_LIBRARY",
    "AOE2_STUDIO_NATIVE_MODULES",
    "AOE2_STUDIO_NATIVE_PRESETS",
)


@contextmanager
def _isolated_public_env(workdir: Path):
    """Isolate public tests from host AOE2_* env vars, .env files, and local data/profiles."""
    clean_env = {k: v for k, v in os.environ.items() if k not in _HOST_ENV_KEYS}
    with patch.dict(os.environ, clean_env, clear=True), patch("pathlib.Path.cwd", return_value=workdir):
        yield


class _FakeCore:
    def __init__(self, path):
        self.path = path
        self._calls = {"visible": 0, "straight": 0, "route": 0, "advance": 0}
        self._completed = dict(self._calls)
        self._retries = {"route": 0}
        self._fallbacks = {"straight_short": 0, "straight_outside": 0, "route_outside": 0}

    @property
    def calls(self):
        return dict(self._calls)

    def stats(self):
        failed = {k: 0 for k in self._calls}
        return dict(
            calls=dict(self._calls),
            completed=dict(self._completed),
            retries=dict(self._retries),
            failed=failed,
            fallbacks=dict(self._fallbacks),
        )


class _FakeCommand:
    def __init__(self, path):
        self.path = path
        self._calls = {"schedule": 0, "execute": 0}
        self._native = {}
        self._python = {}

    def report(self):
        return dict(calls=dict(self._calls), native=dict(self._native), python=dict(self._python))


class _FakeCombat:
    def __init__(self, path):
        self.path = path
        self.calls = {"damage": 0, "settle": 0, "elevate": 0}
        self.work = dict(self.calls)
        self.fallbacks = {}


class _FakeResearch:
    def __init__(self, path):
        self.path = path
        self.calls = {"profile": 0, "admit": 0, "convert": 0, "reach": 0}
        self.completed = dict(self.calls)
        self.fallbacks = {}


class _FakeEconomy:
    def __init__(self, path):
        self.path = path
        self.calls = {"post": 0, "labor": 0, "gather": 0}
        self.completed = dict(self.calls)
        self.fallbacks = {}


class _FakeAI:
    def __init__(self, path):
        self.path = path
        self._calls = {"scan": 0, "quotas": 0, "sites": 0, "targets": 0}
        self._stats = {"rules_native": 0}
        self._python = {}

    def _fallback(self, reason):
        self._python[reason] = self._python.get(reason, 0) + 1

    def report(self):
        return dict(calls=dict(self._calls), **self._stats, python=dict(self._python))


def _fake_handles(path, modules):
    factories = {
        "core": _FakeCore,
        "command": _FakeCommand,
        "combat": _FakeCombat,
        "research": _FakeResearch,
        "economy": _FakeEconomy,
        "ai": _FakeAI,
    }
    return {name: factories[name](path) for name in MODULES if name in modules}


def _bump(handle, name, *, call=1, fallback=None):
    if name == "core":
        handle._calls["visible"] += call
        handle._completed["visible"] += call
        if fallback:
            handle._fallbacks["straight_short"] += fallback
    elif name == "command":
        handle._calls["schedule"] += call
        handle._native.setdefault("move", {})["accepted"] = (
            handle._native.get("move", {}).get("accepted", 0) + call
        )
        if fallback:
            handle._python.setdefault("unsupported", {}).setdefault("trade", {})["accepted"] = fallback
    elif name == "combat":
        handle.calls["damage"] += call
        handle.work["damage"] += call
        if fallback:
            handle.fallbacks["legacy"] = handle.fallbacks.get("legacy", 0) + fallback
    elif name == "research":
        handle.calls["profile"] += call
        handle.completed["profile"] += call
        if fallback:
            handle.fallbacks["integer_range"] = handle.fallbacks.get("integer_range", 0) + fallback
    elif name == "economy":
        handle.calls["post"] += call
        handle.completed["post"] += call
        if fallback:
            handle.fallbacks["post:range"] = handle.fallbacks.get("post:range", 0) + fallback
    elif name == "ai":
        handle._calls["quotas"] += call
        handle._stats["rules_native"] += call
        if fallback:
            handle._python["below_minimum"] = handle._python.get("below_minimum", 0) + fallback


@contextmanager
def _mock_trusted_library(file_path: Path, *, source_id: str | None = None, problems=()):
    """Patch runtime's loader to treat a real temp file as a validated 6-module library (mock only)."""
    raw = file_path.read_bytes()
    expected = evidence.source_id()
    src = expected if source_id is None else source_id
    info = dict(
        abi=1,
        sha256=sha256(raw).hexdigest(),
        crate="0.1.1",
        profile="release",
        target="x86_64-linux",
        source=src,
        expected_source=expected,
        compiler="1.85.0-mock",
        problems=list(problems),
    )

    @contextmanager
    def fake_use_native(path):
        yield _FakeCore(str(path))

    @contextmanager
    def fake_use_modules(path, modules=MODULES, **kwargs):
        chosen = parse_modules(modules)
        yield unified.Kit(_fake_handles(str(path), chosen))

    def fake_evidence_library(path, api):
        current = evidence.file_sha256(path)
        probs = list(info["problems"])
        if current is None:
            probs.append("the library file cannot be read")
        elif info["source"] != expected:
            probs.append("the library was built from different Rust sources")
        return dict(info, sha256=current, problems=probs)

    with (
        patch.object(runtime, "use_native", fake_use_native),
        patch.object(runtime, "use_modules", fake_use_modules),
        patch.object(evidence, "library", fake_evidence_library),
    ):
        yield info


class ValidationAndSecurityTests(unittest.TestCase):
    """Real validation & refusal checks (no mocks bypassing path/source/module gates)."""

    def setUp(self):
        self._isolated_dir = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(_isolated_public_env(self._isolated_dir))

    def test_parse_modules_accepts_single_combos_all_and_rejects_invalid(self):
        for name in MODULES:
            self.assertEqual(parse_modules(name), (name,))
        self.assertEqual(parse_modules("all"), MODULES)
        self.assertEqual(parse_modules("ai,core"), ("core", "ai"))
        self.assertEqual(parse_modules("combat+command+economy"), ("command", "combat", "economy"))
        self.assertEqual(parse_modules(["research", "core"]), ("core", "research"))
        for bad in ("", "   ", "sight", "python", "core,core", "all,core", "core,", ",core", "core++ai"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_modules(bad)
        for bad_type in (123, b"core", {"core": 1}):
            with self.subTest(bad_type=bad_type), self.assertRaises(TypeError):
                parse_modules(bad_type)

    def test_parse_presets_validates_ids_and_conflicts(self):
        presets = parse_presets(["core", "fast=core,combat", "all"])
        self.assertEqual([p.id for p in presets], ["python", "core", "fast", "all"])
        self.assertEqual(presets[2].modules, ("core", "combat"))
        for bad in ("", "python=core", "../bad=core", "UPPER=core", "fast=sight"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_preset(bad)
        with self.assertRaises(ValueError):
            parse_presets(["fast=core", "fast=combat"])

    def test_missing_directory_relative_unc_stale_and_standin_libraries_are_refused(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            missing = folder / "missing.so"
            stale_file = folder / "stale.so"
            stale_file.write_bytes(b"not a real elf library")

            # Relative, UNC, empty, NUL, directory, missing file.
            for bad in ("relative.so", "./lib.so", "//server/share/lib.so", "\\\\server\\share\\lib.dll",
                        "", str(folder / "bad\x00.so"), str(folder)):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    inspect_library(bad, ("core",))
            with self.assertRaises(OSError):
                inspect_library(str(missing), ("core",))

            # Stale/outdated source hash or stand-in fails source verification.
            with patch("sim.native.ctypes.CDLL", return_value=_UnpickleableFakeLib()):
                with self.assertRaisesRegex(ValueError, "源码版本校验"):
                    inspect_library(str(stale_file), ("core",), require_source_match=True)

            # Explicit stale source hash through NativeHost.configure also fails.
            with _mock_trusted_library(stale_file, source_id="0000000000000000"):
                with self.assertRaisesRegex(ValueError, "源码版本校验"):
                    NativeHost.configure(str(stale_file), modules="core")

            # Modules/presets without library are refused everywhere.
            with self.assertRaises(ValueError):
                NativeHost.configure(None, modules="core")
            with self.assertRaises(ValueError):
                NativeHost.configure(None, presets=["core"])

    def test_cli_entrypoints_reject_invalid_native_flags_early(self):
        with TemporaryDirectory() as tmp:
            missing = str(Path(tmp) / "missing.so")
            out = Path(tmp) / "out.json"

            # sim match / arena: --native-modules without --native-library, invalid module, missing lib
            for argv in (
                ["match", "--seconds", "10", "--native-modules", "core", "--output", str(out)],
                ["match", "--seconds", "10", "--native-library", missing, "--native-modules", "bogus", "--output", str(out)],
                ["match", "--seconds", "10", "--native-library", missing, "--native-modules", "core", "--output", str(out)],
            ):
                with self.subTest(cmd="sim", argv=argv), redirect_stderr(StringIO()), redirect_stdout(StringIO()):
                    with self.assertRaises(SystemExit) as exited:
                        sim_cli.main(argv)
                    self.assertEqual(exited.exception.code, 2)
                    self.assertFalse(out.exists())

            # sim.batch: --native-modules without --native-library, invalid module
            for argv in (
                ["--native-modules", "core", "--stdout-only"],
                ["--native-library", missing, "--native-modules", "bogus", "--stdout-only"],
                ["--native-library", missing, "--native-modules", "core", "--stdout-only"],
            ):
                with self.subTest(cmd="batch", argv=argv), redirect_stderr(StringIO()), redirect_stdout(StringIO()):
                    with self.assertRaises(SystemExit) as exited:
                        batch.main(argv)
                    self.assertEqual(exited.exception.code, 2)

            # sim.session: --native-modules without --native-library, invalid module
            for argv in (
                ["new", "match", str(out), "--native-modules", "core"],
                ["new", "match", str(out), "--native-library", missing, "--native-modules", "bogus"],
            ):
                with self.subTest(cmd="session", argv=argv), redirect_stderr(StringIO()), redirect_stdout(StringIO()):
                    with self.assertRaises(SystemExit) as exited:
                        session_cli.main(argv)
                    self.assertEqual(exited.exception.code, 2)
                    self.assertFalse(out.exists())

            # sim.studio: --no-native conflict, --native-modules without lib, invalid preset
            for argv in (
                ["--no-native", "--native-library", missing],
                ["--native-modules", "core", "--no-browser"],
                ["--native-library", missing, "--native-preset", "bad=sight", "--no-browser"],
            ):
                with self.subTest(cmd="studio", argv=argv), redirect_stderr(StringIO()), redirect_stdout(StringIO()):
                    with self.assertRaises(SystemExit) as exited:
                        with patch("sys.argv", ["sim.studio", *argv]):
                            studio_cli.main()
                    self.assertEqual(exited.exception.code, 2)

            # sim.native.bench: Rust config without library, invalid config, invalid scene
            for argv in (
                ["--configs", "python,core", "--ticks", "4", "--repeats", "1"],
                ["--scenes", "nonexistent", "--ticks", "4", "--repeats", "1"],
                ["--native-library", missing, "--configs", "python,core", "--ticks", "4", "--repeats", "1"],
            ):
                with self.subTest(cmd="bench", argv=argv), redirect_stderr(StringIO()), redirect_stdout(StringIO()):
                    with self.assertRaises(SystemExit) as exited:
                        bench.main(argv)
                    self.assertEqual(exited.exception.code, 2)


_SYNC_DIR: str | None = None
_SYNC_TARGET: int = 0
_SYNC_DONE_FIRST: bool = False


def _wait_barrier(sync_dir: str, prefix: str, target: int, timeout: float = 60.0) -> None:
    """Pure filesystem rendezvous across real spawn child processes (Windows & Linux safe)."""
    root = Path(sync_dir)
    pid = os.getpid()
    marker = root / f"{prefix}-{pid}"
    marker.write_text(str(pid), encoding="utf-8")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if any(root.glob("abort-*")):
            raise RuntimeError("sibling worker aborted during synchronized multi-worker test")
        if len(list(root.glob(f"{prefix}-*"))) >= target:
            return
        time.sleep(0.01)
    raise TimeoutError(f"timed out waiting for {target} workers at barrier {prefix!r}")


def _real_sync_init_worker(sync_dir: str, target: int, orig_initializer, *initargs) -> None:
    global _SYNC_DIR, _SYNC_TARGET, _SYNC_DONE_FIRST
    _SYNC_DIR = sync_dir
    _SYNC_TARGET = target
    _SYNC_DONE_FIRST = False
    try:
        if orig_initializer is not None:
            orig_initializer(*initargs)
        _wait_barrier(sync_dir, "init", target)
    except BaseException:
        (Path(sync_dir) / f"abort-{os.getpid()}").write_text("init", encoding="utf-8")
        raise


def _real_sync_worker(job):
    global _SYNC_DONE_FIRST
    try:
        res = batch._worker(job)
        if _SYNC_DIR is not None and not _SYNC_DONE_FIRST:
            _SYNC_DONE_FIRST = True
            _wait_barrier(_SYNC_DIR, "firstjob", _SYNC_TARGET)
        return res
    except BaseException:
        if _SYNC_DIR is not None:
            (Path(_SYNC_DIR) / f"abort-{os.getpid()}").write_text("worker", encoding="utf-8")
        raise


class _SynchronizedSpawnPool(ProcessPoolExecutor):
    """Real spawn ProcessPoolExecutor with a deterministic worker-init + first-job rendezvous.

    Guarantees at least ``max_workers`` distinct real OS child processes each initialize and
    execute at least one job without timing guesswork, while running the real ``batch._init_worker``
    and ``batch._worker`` code paths unchanged.
    """

    def __init__(self, *args, sync_dir: str, **kwargs):
        self._sync_dir = sync_dir
        self._sync_target = kwargs.get("max_workers") or (args[0] if args else 1)
        orig_init = kwargs.get("initializer")
        orig_initargs = kwargs.get("initargs", ())
        if self._sync_target >= 2:
            kwargs["initializer"] = _real_sync_init_worker
            kwargs["initargs"] = (sync_dir, self._sync_target, orig_init, *orig_initargs)
        super().__init__(*args, **kwargs)

    def map(self, fn, *iterables, timeout=None, chunksize=1):
        if self._sync_target >= 2 and fn is batch._worker:
            fn = _real_sync_worker
        return super().map(fn, *iterables, timeout=timeout, chunksize=chunksize)


class _MultiPidWorkerPool(_IsolatedWorkerPool):
    """Simulated multi-worker pool with distinct worker PIDs to mirror spawn processes."""

    def map(self, fn, iterable, chunksize=1):
        items = [pickle.loads(pickle.dumps(item)) for item in iterable]
        worker_count = min(self.max_workers, max(1, len(items)))
        buckets = [[] for _ in range(worker_count)]
        for idx, item in enumerate(items):
            buckets[idx % worker_count].append((idx, item))

        outputs = [None] * len(items)
        for worker_idx, bucket in enumerate(buckets, 1):
            ctx = Context()
            fake_pid = 90000 + worker_idx
            try:
                with patch("sim.batch.os.getpid", return_value=fake_pid):
                    if self.initializer is not None:
                        args = pickle.loads(pickle.dumps(self.seen_initargs))
                        ctx.run(self.initializer, *args)
                    for idx, item in bucket:
                        res = ctx.run(fn, item)
                        outputs[idx] = pickle.loads(pickle.dumps(res))
            finally:
                ctx.run(batch._close_worker_native)
        return iter(outputs)


class MockedWiringTests(unittest.TestCase):
    """Verify scope isolation, honesty, drift checks, Studio security, batch workers, and bench."""

    def setUp(self):
        self.tmp = Path(self.enterContext(TemporaryDirectory()))
        self._isolated_cwd = self.tmp / "isolated_cwd"
        self._isolated_cwd.mkdir()
        self.enterContext(_isolated_public_env(self._isolated_cwd))
        self.lib = self.tmp / "libaoes_mock.so"
        self.lib.write_bytes(b"mock-library-bytes-v1")
        # Keep engine kernel dispatch in Python during mock wiring tests (like test_batch_native.py),
        # while runtime._VARS and active_modules() observe the real ContextVars.
        for target in (
            "sim.map.accelerator",
            "sim.combat.accelerator",
            "sim.world.accelerator",
            "sim.world.command_engine",
            "sim.combat.settlement",
            "sim.battlefield.settlement",
            "sim.projectiles.settlement",
            "sim.rules.research_kernel",
            "sim.economy.research_kernel",
            "sim.progression.research_kernel",
            "sim.economy.accelerator",
            "sim.construction.accelerator",
            "sim.exchange.accelerator",
            "sim.native.economy.current",
            "sim.settlement.current_ai",
            "sim.per.host_vm.current_ai",
        ):
            self.enterContext(patch(target, return_value=None, create=True))

    def test_scope_isolates_every_single_module_combo_all_and_pure_python(self):
        combos = [*((m,) for m in MODULES), ("core", "combat"), ("command", "research", "economy"), MODULES]
        with _mock_trusted_library(self.lib):
            outer = NativeScope.open(self.lib, MODULES)
            with outer.activate():
                self.assertEqual(active_modules(), MODULES)
                # Pure Python scope inside an active Rust outer scope clears all 6 ContextVars!
                py = NativeScope.python()
                with py.activate():
                    self.assertEqual(active_modules(), ())
                self.assertEqual(active_modules(), MODULES)
                # Each single module and subset isolates strictly to its exact set.
                for combo in combos:
                    with self.subTest(combo=combo):
                        scope = NativeScope.open(self.lib, combo)
                        with scope.activate():
                            self.assertEqual(active_modules(), combo)
                        self.assertEqual(active_modules(), MODULES)
            self.assertEqual(active_modules(), ())

    def test_honest_reporting_of_unused_and_fallback_modules(self):
        with _mock_trusted_library(self.lib):
            scope = NativeScope.open(self.lib, ("core", "command", "economy", "ai"))
            # Before any call: enabled modules must NOT claim backend="rust".
            before = scope.report(started=False)
            self.assertEqual(before["activeBackend"], "python")
            self.assertEqual(before["called"], [])
            for name in ("core", "command", "economy", "ai"):
                self.assertTrue(before["modules"][name]["enabled"])
                self.assertFalse(before["modules"][name]["called"])
                self.assertEqual(before["modules"][name]["backend"], "python")
                self.assertEqual(before["modules"][name]["status"], "enabled_unused")
                self.assertTrue(before["modules"][name]["reason"])
            # Simulate calls on core (with fallback), economy (clean), ai (fallback only, 0 calls), command (0 calls).
            _bump(scope.kit.handles["core"], "core", call=3, fallback=2)
            _bump(scope.kit.handles["economy"], "economy", call=5, fallback=0)
            _bump(scope.kit.handles["ai"], "ai", call=0, fallback=4)
            after = scope.report(started=True)
            self.assertEqual(after["activeBackend"], "rust")
            self.assertEqual(after["called"], ["core", "economy"])
            self.assertEqual(after["modules"]["core"]["status"], "active_with_fallback")
            self.assertIn("straight_short", after["modules"]["core"]["reason"])
            self.assertEqual(after["modules"]["economy"]["status"], "active")
            self.assertEqual(after["modules"]["economy"]["reason"], "")
            self.assertEqual(after["modules"]["ai"]["backend"], "python")
            self.assertEqual(after["modules"]["ai"]["status"], "enabled_unused")
            self.assertIn("below_minimum", after["modules"]["ai"]["reason"])
            self.assertEqual(after["modules"]["command"]["status"], "enabled_unused")
            self.assertIn("尚未", after["modules"]["command"]["reason"])
            self.assertEqual(after["modules"]["combat"]["status"], "disabled")
            self.assertNotIn(str(self.lib), json.dumps(after, ensure_ascii=False))

    def test_post_startup_file_drift_and_deletion_are_refused(self):
        with _mock_trusted_library(self.lib):
            host = NativeHost.configure(str(self.lib), presets=["core", "all"])
            self.assertTrue(host.catalog_info()["available"])
            # Tamper with file bytes on disk after startup.
            self.lib.write_bytes(b"replaced-library-bytes-v2")
            cat = host.catalog_info()
            self.assertFalse(cat["available"])
            self.assertEqual(cat["library"]["sourceStatus"], "drifted")
            self.assertEqual([p["id"] for p in cat["presets"]], ["python"])
            with self.assertRaisesRegex(ValueError, "已变化"):
                host.open_scope("core")
            # Pure Python preset still works cleanly.
            self.assertEqual(host.open_scope("python").modules, ())
            # Delete library file completely.
            self.lib.unlink()
            self.assertEqual(host.check_integrity()["sourceStatus"], "missing")
            with self.assertRaisesRegex(ValueError, "拒绝"):
                host.open_scope("all")

    def test_studio_room_security_continuity_branching_and_replay_isolation(self):
        with standin.pinned():
            profiles = standin.profiles()
            scripts = {"p": branch_script()}

            # 1) Default Python-only Room refuses Rust selection and arbitrary external library paths.
            py_room = Room(profiles, Store(self.tmp / "py"), scripts)
            ready = py_room.message()
            self.assertFalse(ready["backend"]["available"])
            self.assertEqual([p["id"] for p in ready["backend"]["presets"]], ["python"])
            for bad_req in (
                dict(id=1, op="backend", backend="all"),
                dict(id=2, op="backend", backend=str(self.lib)),
                dict(id=3, op="load", config=ARENA, backend="core"),
                dict(id=4, op="load", config=ARENA, native_library=str(self.lib)),
                dict(id=5, op="load", config=dict(ARENA, native_library=str(self.lib))),
            ):
                with self.subTest(bad_req=bad_req), self.assertRaises(ValueError):
                    py_room.command(bad_req)

            # 2) Admin-configured Room allows ONLY approved presets, keeps scope across steps/views/branches.
            with _mock_trusted_library(self.lib):
                host = NativeHost.configure(str(self.lib), modules="core+combat", presets=["core", "core+combat", "all"])
                room = Room(profiles, Store(self.tmp / "rust"), scripts, backend=host)
                self.assertEqual(room.selected_backend, "core+combat")
                # Unconfigured combo is refused even though the library has all 6 modules!
                with self.assertRaisesRegex(ValueError, "未在启动时配置"):
                    room.command(dict(id=1, op="backend", backend="economy"))
                with self.assertRaisesRegex(ValueError, "未在启动时配置"):
                    room.command(dict(id=2, op="load", config=ARENA, backend="economy"))

                # Patch world.step to verify exact active modules during battle execution.
                seen_in_step = []

                def record_step(orig):
                    def wrapped(self_world, *args, **kwargs):
                        seen_in_step.append(active_modules())
                        for m in active_modules():
                            handle = getattr(runtime, "_VARS")[m].get()
                            _bump(handle, m, call=1)
                        return orig(self_world, *args, **kwargs)
                    return wrapped

                from sim.world import World
                with patch.object(World, "step", record_step(World.step)):
                    loaded = room.command(dict(id=10, op="load", config=ARENA))
                    self.assertEqual(loaded["meta"]["backend"]["preset"], "core+combat")
                    self.assertEqual(loaded["backend"]["enabled"], ["core", "combat"])
                    self.assertEqual(loaded["backend"]["scope"], "referee")
                    self.assertFalse(loaded["backend"]["statsRedacted"])
                    # Cannot switch backend while a battle is loaded.
                    with self.assertRaisesRegex(ValueError, "不能切换后端"):
                        room.command(dict(id=11, op="backend", backend="python"))
                    # Step, switch views, pause, save — backend stays core+combat throughout.
                    room.command(dict(id=12, op="tick"))
                    seat_msg = room.command(dict(id=13, op="view", seat=1))
                    self.assertEqual(seat_msg["backend"]["scope"], "seat")
                    self.assertTrue(seat_msg["backend"]["statsRedacted"])
                    self.assertNotIn("modules", seat_msg["backend"])
                    self.assertNotIn("called", seat_msg["backend"])
                    room.command(dict(id=14, op="tick"))
                    ref_msg = room.command(dict(id=15, op="view", seat=None))
                    self.assertEqual(ref_msg["backend"]["scope"], "referee")
                    self.assertFalse(ref_msg["backend"]["statsRedacted"])
                    saved = room.command(dict(id=16, op="save"))
                    self.assertEqual(seen_in_step, [("core", "combat"), ("core", "combat")])
                    self.assertEqual(saved["backend"]["called"], ["core", "combat"])
                    self.assertEqual(saved["backend"]["activeBackend"], "rust")
                    replay_name = saved["saved"]
                    replay_raw = room.store.read(replay_name).decode("utf-8")
                    # Local library path NEVER leaks into replays.
                    self.assertNotIn(str(self.lib), replay_raw)
                    replay_doc = json.loads(replay_raw)
                    self.assertEqual(replay_doc["meta"]["backend"]["preset"], "core+combat")
                    self.assertEqual(replay_doc["summary"]["backend"]["called"], ["core", "combat"])

                    # Branching from live battle inherits core+combat automatically!
                    seen_in_step.clear()
                    branched = room.command(dict(id=17, op="branch", tick=saved["frame"]["tick"]))
                    self.assertEqual(branched["meta"]["backend"]["preset"], "core+combat")
                    room.command(dict(id=18, op="tick"))
                    self.assertEqual(seen_in_step, [("core", "combat")])

                    # Clear, switch to 'core' preset, read replay, branch from replay: uses 'core', not replay's 'core+combat'!
                    room.command(dict(id=19, op="clear"))
                    room.command(dict(id=20, op="backend", backend="core"))
                    _ = room.store.read(replay_name)  # reading replay must not alter selected_backend
                    self.assertEqual(room.selected_backend, "core")
                    seen_in_step.clear()
                    from_replay = room.command(dict(id=21, op="branch", replay=replay_name, tick=saved["frame"]["tick"]))
                    self.assertEqual(from_replay["meta"]["backend"]["preset"], "core")
                    room.command(dict(id=22, op="tick"))
                    self.assertEqual(seen_in_step, [("core",)])
                # Outside Room commands, all ContextVars are clean.
                self.assertEqual(active_modules(), ())

    def test_headless_sim_session_and_multiworker_batch_scoping(self):
        with _mock_trusted_library(self.lib):
            seen_scopes = []

            def spy_run(world, controllers=None, **kwargs):
                mods = active_modules()
                seen_scopes.append(mods)
                for m in mods:
                    _bump(runtime._VARS[m].get(), m, call=2)
                from sim.run import run as real_run
                return real_run(world, controllers, **kwargs)

            # 1) sim match CLI with --native-library & --native-modules
            out_match = self.tmp / "match.json"
            with (
                patch("sim.match.run", side_effect=spy_run),
                redirect_stdout(StringIO()),
                redirect_stderr(StringIO()),
            ):
                sim_cli.main([
                    "match", "--seconds", "6", "--seed", "7",
                    "--native-library", str(self.lib), "--native-modules", "core,economy",
                    "--output", str(out_match),
                ])
            self.assertEqual(seen_scopes, [("core", "economy")])
            self.assertEqual(active_modules(), ())
            raw_match = out_match.read_text(encoding="utf-8")
            self.assertNotIn(str(self.lib), raw_match)
            doc_match = json.loads(raw_match)
            self.assertEqual(doc_match["native"]["called"], ["core", "economy"])

            # 2) sim.session CLI new -> step -> verify preserves scope and never writes path into session file
            s0 = self.tmp / "s0.json"
            s1 = self.tmp / "s1.json"
            stdout_new, stdout_step, stdout_verify = StringIO(), StringIO(), StringIO()
            with redirect_stdout(stdout_new), redirect_stderr(StringIO()):
                session_cli.main([
                    "new", "match", str(s0), "--seed", "7",
                    "--native-library", str(self.lib), "--native-modules", "command,research",
                ])
            with redirect_stdout(stdout_step), redirect_stderr(StringIO()):
                session_cli.main([
                    "step", str(s0), str(s1), "--steps", "2",
                    "--native-library", str(self.lib), "--native-modules", "command,research",
                ])
            # Session file has no library path and verifies cleanly in pure Python too!
            self.assertNotIn(str(self.lib), s1.read_text(encoding="utf-8"))
            with redirect_stdout(stdout_verify), redirect_stderr(StringIO()):
                session_cli.main(["verify", str(s1)])
            step_json = json.loads(stdout_step.getvalue())
            self.assertEqual(step_json["native"]["enabled"], ["command", "research"])
            self.assertEqual(json.loads(stdout_verify.getvalue())["sha256"], step_json["sha256"])
            self.assertEqual(active_modules(), ())

            # 3) sim.batch workers=2 + --verify: isolated per-worker 6-module scope, clean Python ref
            jobs = [_arena_job(f"a{i}", seed=70 + i) for i in range(4)]
            seen_scopes.clear()
            with (
                patch("sim.batch.ProcessPoolExecutor", side_effect=_MultiPidWorkerPool),
                patch("sim.batch.run", side_effect=spy_run),
            ):
                suite = self.tmp / "suite.json"
                out_batch = self.tmp / "batch.json"
                suite.write_text(json.dumps(dict(schema="sim.batch.v1", jobs=jobs)), encoding="utf-8")
                with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                    code = batch.main([
                        str(suite), "--workers", "2", "--verify",
                        "--native-library", str(self.lib), "--native-modules", "core,combat,ai",
                        "--output", str(out_batch),
                    ])
            self.assertEqual(code, 0)
            # First 4 jobs ran with ("core", "combat", "ai"); 4 serial --verify ref jobs ran pure Python ()!
            self.assertEqual(seen_scopes, [("core", "combat", "ai")] * 4 + [()] * 4)
            raw_batch = out_batch.read_text(encoding="utf-8")
            self.assertNotIn(str(self.lib), raw_batch)
            bdoc = json.loads(raw_batch)
            self.assertTrue(bdoc["comparison"]["all_match"])
            self.assertEqual(bdoc["summary"]["native_modules"]["status"], "pass")
            self.assertEqual(bdoc["summary"]["native_modules"]["called"], ["core", "combat", "ai"])
            self.assertEqual(len(bdoc["summary"]["native_modules"]["workers"]), 2)
            self.assertNotIn("native_modules", bdoc["reference"])
            self.assertEqual(active_modules(), ())

    def test_studio_env_configuration_and_no_native_override(self):
        with _mock_trusted_library(self.lib):
            env = {
                "AOE2_STUDIO_NATIVE_LIBRARY": str(self.lib),
                "AOE2_STUDIO_NATIVE_MODULES": "core",
                "AOE2_STUDIO_NATIVE_PRESETS": "core;all",
            }
            def ns(**kw):
                base = dict(no_native=False, native_library=None, native_modules=None, native_preset=None)
                base.update(kw)
                return type("Opt", (), base)()
            with patch.dict(os.environ, env, clear=False):
                host = studio_cli._native_host(ns())
                self.assertTrue(host.available)
                self.assertEqual(host.default, "core")
                self.assertEqual([p.id for p in host.presets], ["python", "core", "all"])
                py_only = studio_cli._native_host(ns(no_native=True))
                self.assertFalse(py_only.available)
                self.assertEqual([p.id for p in py_only.presets], ["python"])

    def test_benchmark_python_baseline_parity_mismatch_and_mock_rust_reporting(self):
        # 1) Pure Python baseline across headless & studio on per_xs & battle (short ticks).
        report = bench.benchmark(
            scenes=("per_xs", "battle"),
            modes=("headless", "studio", "studio-fast"),
            ticks=12,
            warmup=0,
            repeats=1,
            verify_ticks=True,
            measure_heap=True,
        )
        self.assertTrue(report["ok"])
        self.assertFalse(report["native_configured"])
        by_key = {(r["scene"], r["mode"]): r for r in report["runs"]}
        for scene in ("per_xs", "battle"):
            h = by_key[scene, "headless"]
            s = by_key[scene, "studio"]
            sf = by_key[scene, "studio-fast"]
            self.assertEqual(h["parity"]["status"], "per_tick_match")
            self.assertEqual(s["parity"]["status"], "per_tick_match")
            self.assertEqual(sf["parity"]["status"], "per_tick_match")
            for field in ("world", "world_trace", "events", "orders", "receipts", "ticks", "outcome",
                          "events_total", "orders_total", "receipts_total"):
                self.assertEqual(h["checksums"][field], s["checksums"][field], (scene, field))
                self.assertEqual(h["checksums"][field], sf["checksums"][field], (scene, field))
            self.assertIn("ui", s["timing"])
            self.assertIn("rendered_pictures_median", s["timing"]["ui"])
            self.assertIsNotNone(h["timing"]["python_heap_peak_bytes"])
            self.assertGreater(h["timing"]["ticks_per_s_wall"], 0)
        self.assertEqual(report["parity_status"], "per_tick_match")

        # 2) Mismatch detector catches world/events/orders divergence.
        base = [(1, dict(world="a", events="b", orders="c")), (2, dict(world="d", events="e", orders="f"))]
        self.assertIsNone(bench.first_mismatch(base, base))
        self.assertEqual(
            bench.first_mismatch(base, [base[0], (2, dict(world="x", events="e", orders="z"))]),
            dict(tick=2, parts=["world", "orders"]),
        )

        # 3) Mocked Rust benchmark run reports vs_python, calls/completed/fallback, and --require-executed gate.
        with _mock_trusted_library(self.lib):
            out = self.tmp / "bench_mock.json"
            with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                # Without bumping fake handles, enabled 'core' has 0 calls -> exit code 3 with --require-executed.
                code = bench.main([
                    "--native-library", str(self.lib),
                    "--configs", "python,core",
                    "--scenes", "battle",
                    "--modes", "headless",
                    "--ticks", "8", "--warmup", "0", "--repeats", "1",
                    "--no-heap", "--require-executed",
                    "--output", str(out),
                ])
            self.assertEqual(code, 3)
            raw = out.read_text(encoding="utf-8")
            self.assertNotIn(str(self.lib), raw)
            doc = json.loads(raw)
            self.assertTrue(doc["parity_ok"])
            self.assertFalse(doc["executed_ok"])
            core_run = next(r for r in doc["runs"] if r["config"] == "core")
            self.assertEqual(core_run["unused_enabled_modules"], ["core"])
            self.assertIsNotNone(core_run["vs_python"])
            self.assertIn("wall_speedup", core_run["vs_python"])

    def test_legacy_replay_without_backend_field_still_opens_and_branches(self):
        with standin.pinned():
            profiles = standin.profiles()
            store = Store(self.tmp / "legacy")
            py_room = Room(profiles, store)
            py_room.command(dict(id=1, op="load", config=ARENA))
            for i in range(2, 6):
                py_room.command(dict(id=i, op="tick"))
            saved = py_room.command(dict(id=6, op="save"))
            name = saved["saved"]
            # Rewrite the replay gzip without meta.backend / summary.backend, updating companion .points sha256
            # to simulate an authentic replay saved before #122.
            replay_path = store.root / name
            doc = json.loads(gzip.decompress(replay_path.read_bytes()))
            doc["meta"].pop("backend", None)
            doc["summary"].pop("backend", None)
            raw_json = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            with replay_path.open("wb") as raw_out:
                with gzip.GzipFile(filename="", fileobj=raw_out, mode="wb", compresslevel=2) as gz:
                    gz.write(raw_json)
            new_sha = sha256(replay_path.read_bytes()).hexdigest()
            pts_path = store._points(name)
            head_line, rest = pts_path.read_bytes().split(b"\n", 1)
            head = json.loads(head_line)
            head["payload"]["replay"]["sha256"] = new_sha
            from sim.session import codec
            head["sha256"] = codec.digest(head["payload"])
            pts_path.write_bytes(codec.encode(head) + b"\n" + rest)

            # Open and branch from legacy replay inside a Rust-configured Room.
            with _mock_trusted_library(self.lib):
                host = NativeHost.configure(str(self.lib), modules="core", presets=["core"])
                rust_room = Room(profiles, store, backend=host)
                legacy = json.loads(rust_room.store.read(name))
                self.assertNotIn("backend", legacy["meta"])
                self.assertNotIn("backend", legacy["summary"])
                branched = rust_room.command(dict(id=10, op="branch", replay=name, tick=saved["frame"]["tick"]))
                self.assertEqual(branched["meta"]["backend"]["preset"], "core")
                self.assertEqual(branched["frame"]["tick"], saved["frame"]["tick"])

    def test_real_spawn_workers_never_inherit_parent_scope_and_detect_incomplete_coverage(self):
        # 1) Real spawn ProcessPoolExecutor: parent's active 6-module scope never leaks into Python workers,
        #    and the synchronized real spawn pool deterministically exercises 2 distinct real OS PIDs.
        jobs = [_arena_job("a1"), _match_job("m1"), _arena_job("a2", seed=74), _match_job("m2", seed=76)]
        sync_dir = self.tmp / "py_sync"
        sync_dir.mkdir()
        with _mock_trusted_library(self.lib):
            outer = NativeScope.open(self.lib, MODULES)
            with outer.activate():
                self.assertEqual(active_modules(), MODULES)
                with patch(
                    "sim.batch.ProcessPoolExecutor",
                    side_effect=lambda *a, **kw: _SynchronizedSpawnPool(*a, sync_dir=str(sync_dir), **kw),
                ):
                    parallel = batch.run_batch(jobs, workers=2)
                self.assertEqual(active_modules(), MODULES)
        self.assertNotIn("native_modules", parallel["summary"])
        self.assertNotIn("native_calls", parallel["summary"])
        self.assertEqual(parallel["summary"]["counts"], {"ok": 4})
        self.assertEqual(len(list(sync_dir.glob("firstjob-*"))), 2)

        # 2) Worker library mismatch & uncalled module mark native_modules incomplete (exit 3 with --verify).
        jobs_small = [_arena_job("a1"), _match_job("m1")]
        with _mock_trusted_library(self.lib):
            suite = self.tmp / "suite_inc.json"
            out_inc = self.tmp / "out_inc.json"
            suite.write_text(json.dumps(dict(schema="sim.batch.v1", jobs=jobs_small)), encoding="utf-8")
            with (
                patch("sim.batch.ProcessPoolExecutor", side_effect=_MultiPidWorkerPool),
                redirect_stdout(StringIO()),
                redirect_stderr(StringIO()),
            ):
                # Handles are never bumped -> enabled 'economy' has 0 calls -> exit code 3.
                code = batch.main([
                    str(suite), "--workers", "2", "--verify",
                    "--native-library", str(self.lib), "--native-modules", "economy",
                    "--output", str(out_inc),
                ])
            self.assertEqual(code, 3)
            doc = json.loads(out_inc.read_text(encoding="utf-8"))
            self.assertEqual(doc["summary"]["native_modules"]["status"], "incomplete")
            self.assertTrue(any("never entered Rust" in p for p in doc["summary"]["native_modules"]["problems"]))

            # 3) Preserves 'incomplete' verdict when workers=2 is requested but only 1 worker receives jobs.
            def bump_run(world, controllers=None, **kwargs):
                for m in active_modules():
                    _bump(runtime._VARS[m].get(), m, call=1)
                from sim.run import run as real_run
                return real_run(world, controllers, **kwargs)

            with (
                patch("sim.batch.ProcessPoolExecutor", side_effect=_IsolatedWorkerPool),
                patch("sim.batch.run", side_effect=bump_run),
            ):
                single_worker_res = batch.run_batch(
                    jobs_small,
                    workers=2,
                    native_library=str(self.lib),
                    native_modules="core",
                )
            nm = single_worker_res["summary"]["native_modules"]
            self.assertEqual(nm["status"], "incomplete")
            self.assertEqual(len(nm["workers"]), 1)
            self.assertTrue(any("only 1 of 2 workers received a job" in p for p in nm["problems"]))

    def test_armies_and_diagnose_cli_native_options_and_path_redaction(self):
        secret_dir = self.tmp / "secret-native-dir-99124"
        secret_dir.mkdir()
        secret_lib = secret_dir / "libaoes_secret_99124.so"
        secret_lib.write_bytes(b"mock-secret-lib-99124")
        second_lib = secret_dir / "libaoes_other_99124.so"
        second_lib.write_bytes(b"mock-second-lib-99124")
        cfg = self.tmp / "armies.json"
        cfg.write_text(json.dumps(dict(
            schema="sim.armies.v1",
            limit_s=4,
            interval=1,
            seats=[
                dict(id=1, team=1, roster="knight:2"),
                dict(id=2, team=2, roster="pikeman:2"),
            ],
        )), encoding="utf-8")

        def bump_step(orig):
            def wrapped(self_world, *args, **kwargs):
                for m in active_modules():
                    _bump(runtime._VARS[m].get(), m, call=1)
                return orig(self_world, *args, **kwargs)
            return wrapped

        from sim.world import World
        with _mock_trusted_library(secret_lib), patch.object(World, "step", bump_step(World.step)):
            # 1) All accepted argument forms in single & sweep mode, both stdout and saved file.
            cases = [
                ("space_file", [str(cfg), "--seed", "3", "--native-library", str(secret_lib), "--native-modules", "core,combat", "--output", str(self.tmp / "armies_space.json")], self.tmp / "armies_space.json", False),
                ("equals_stdout", [str(cfg), "--seed=3", f"--native-library={secret_lib}", "--native-modules=core,combat", "--stdout-only"], None, False),
                ("repeated_lib_file", [str(cfg), "--seed", "3", "--native-library", str(second_lib), f"--native-library={secret_lib}", "--native-modules", "core,combat", "--output", str(self.tmp / "armies_rep.json")], self.tmp / "armies_rep.json", False),
                ("sweep_equals_stdout", [str(cfg), "--seed", "3", "--pairs", "1", f"--native-library={secret_lib}", "--native-modules=core,combat", "--stdout-only"], None, True),
                ("default_all_datadir", [str(cfg), "--seed", "3", f"--native-library={secret_lib}", "--data-dir", str(self.tmp / "armies_data")], None, False),
            ]
            for label, argv, out_file, is_sweep in cases:
                with self.subTest(case=label):
                    out_buf, err_buf = StringIO(), StringIO()
                    with redirect_stdout(out_buf), redirect_stderr(err_buf):
                        armies_cli.main(argv)
                    stdout_text = out_buf.getvalue()
                    self.assertNotIn(str(secret_lib), stdout_text)
                    self.assertNotIn("secret-native-dir-99124", stdout_text)
                    self.assertNotIn(str(second_lib), stdout_text)
                    if out_file is not None:
                        raw = out_file.read_text(encoding="utf-8")
                    else:
                        raw = stdout_text
                    self.assertNotIn(str(secret_lib), raw)
                    self.assertNotIn("secret-native-dir-99124", raw)
                    self.assertNotIn(str(second_lib), raw)
                    doc = json.loads(raw)
                    expected_mods = list(MODULES) if label == "default_all_datadir" else ["core", "combat"]
                    self.assertEqual(doc["native"]["enabled"], expected_mods)
                    self.assertEqual(doc["native"]["called"], expected_mods)
                    recorded_argv = doc["cli"]["argv"] if is_sweep else doc["commands"]["invocation"]["argv"]
                    self.assertFalse(any("--native-lib" in tok for tok in recorded_argv))
                    if label != "default_all_datadir":
                        self.assertIn("--native-modules", recorded_argv)
                    if label == "default_all_datadir":
                        saved_files = list((self.tmp / "armies_data").rglob("*.json"))
                        self.assertEqual(len(saved_files), 1)
                        saved_raw = saved_files[0].read_text(encoding="utf-8")
                        self.assertNotIn("secret-native-dir-99124", saved_raw)
                    self.assertEqual(active_modules(), ())

        # 2) Abbreviated --native-lib / --native-lib=... forms are strictly rejected across ALL native CLIs.
        abbrev_checks = [
            ("armies_space", armies_cli.main, [str(cfg), "--native-lib", str(secret_lib), "--stdout-only"]),
            ("armies_eq", armies_cli.main, [str(cfg), f"--native-lib={secret_lib}", "--stdout-only"]),
            ("armies_short", armies_cli.main, [str(cfg), f"--native-l={secret_lib}", "--stdout-only"]),
            ("sim_match_eq", sim_cli.main, ["match", "--seconds", "4", f"--native-lib={secret_lib}", "--stdout-only"]),
            ("sim_session_eq", session_cli.main, ["new", "match", str(self.tmp / "ab_s.json"), f"--native-lib={secret_lib}"]),
            ("sim_batch_eq", batch.main, [f"--native-lib={secret_lib}", "--stdout-only"]),
            ("sim_bench_eq", bench.main, [f"--native-lib={secret_lib}", "--ticks", "4", "--repeats", "1"]),
            ("sim_diagnose_eq", studio_diagnose.main, ["--list", f"--native-lib={secret_lib}"]),
        ]
        for label, fn, argv in abbrev_checks:
            with self.subTest(abbrev=label):
                out_buf, err_buf = StringIO(), StringIO()
                with redirect_stdout(out_buf), redirect_stderr(err_buf):
                    with self.assertRaises(SystemExit) as exited:
                        fn(argv)
                self.assertEqual(exited.exception.code, 2)
                self.assertEqual(out_buf.getvalue(), "")

        # sim.studio CLI also rejects abbreviated --native-lib=
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            with self.assertRaises(SystemExit) as exited:
                with patch("sys.argv", ["sim.studio", f"--native-lib={secret_lib}", "--no-browser"]):
                    studio_cli.main()
            self.assertEqual(exited.exception.code, 2)

        # NativeHost.open_scope never leaks local file path in raised API errors.
        with _mock_trusted_library(secret_lib):
            host = NativeHost.configure(str(secret_lib), presets=["core"])
            with patch.object(NativeScope, "open", side_effect=OSError(f"cannot open {secret_lib}")):
                with self.assertRaises(ValueError) as err:
                    host.open_scope("core")
                self.assertNotIn(str(secret_lib), str(err.exception))
                self.assertNotIn("secret-native-dir-99124", str(err.exception))

        # Diagnose CLI rejects --native-modules without --native-library with exit 2.
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            code = studio_diagnose.main(["--list", "--native-modules", "core"])
        self.assertEqual(code, 2)

    def test_bench_independent_python_ref_no_verify_ticks_reversed_configs_and_negative_cases(self):
        # 1) Direct compare_parity unit guarantees: missing Python ref, truncated/non-contiguous traces,
        #    or unexecuted comparisons NEVER mark PASS.
        def _trace_record(ticks=4, outcome=None, *, per_tick=True, rows=None, world_final=None):
            built_rows = (
                [
                    (t, dict(world=f"w{t}", events=f"e{t}", orders=f"o{t}", receipts=f"r{t}"))
                    for t in range(1, ticks + 1)
                ]
                if rows is None
                else rows
            )
            w_end = world_final if world_final is not None else (f"w{ticks}" if ticks > 0 else "w0")
            return dict(
                ticks=ticks,
                outcome=outcome,
                per_tick=per_tick,
                rows=built_rows,
                checksums=dict(
                    world=w_end,
                    events=f"ev{ticks}",
                    orders=f"or{ticks}",
                    receipts=f"rc{ticks}",
                    ticks=ticks,
                    outcome=outcome,
                    events_total=ticks,
                    orders_total=ticks,
                    receipts_total=ticks,
                ),
            )

        complete_ref = _trace_record(4, None)
        sample_ok = [dict(ticks=4, outcome=None, world="w4", events="ev4", events_total=4)]

        # Valid complete 4-tick per-tick trace passes AND honestly discloses timed-repeat scope.
        ok_p = bench.compare_parity(complete_ref, complete_ref, sample_ok, verify_ticks=True)
        self.assertEqual(ok_p["status"], "per_tick_match")
        self.assertTrue(ok_p["exact_match"])
        self.assertEqual(ok_p["ticks_verified"], 4)
        self.assertEqual(ok_p["timed_repeats_checked_fields"], ["ticks", "outcome", "world", "events"])
        self.assertEqual(ok_p["timed_repeats_unchecked_fields"], ["orders", "receipts"])
        self.assertFalse(ok_p["timed_repeats_full_parity"])
        self.assertIn("orders, receipts", ok_p["timed_repeats_note"])

        # Legitimate early victory (3 ticks with terminal win outcome) & time-limit timeout both pass.
        early_win = _trace_record(3, dict(status="win", winners=[1]))
        early_sample = [dict(ticks=3, outcome=dict(status="win", winners=[1]), world="w3", events="ev3")]
        p_win = bench.compare_parity(early_win, early_win, early_sample, verify_ticks=True)
        self.assertEqual(p_win["status"], "per_tick_match")
        self.assertTrue(p_win["exact_match"])

        timeout_rec = _trace_record(4, dict(status="timeout", winners=[]))
        timeout_sample = [dict(ticks=4, outcome=dict(status="timeout", winners=[]), world="w4", events="ev4")]
        p_timeout = bench.compare_parity(timeout_rec, timeout_rec, timeout_sample, verify_ticks=True)
        self.assertEqual(p_timeout["status"], "per_tick_match")
        self.assertTrue(p_timeout["exact_match"])

        # Legitimate final-state-only verification (verify_ticks=False, rows=[]) passes as final_state_match.
        final_only = _trace_record(4, None, per_tick=False, rows=[])
        p_final = bench.compare_parity(final_only, final_only, sample_ok, verify_ticks=False)
        self.assertEqual(p_final["status"], "final_state_match")
        self.assertTrue(p_final["exact_match"])
        self.assertFalse(p_final["verified_per_tick"])
        self.assertTrue(p_final["verified_final_state"])

        # Negative unverified cases: missing ref/cand, BOTH-sides truncated trace (declared 4 ticks, 1 row),
        # non-contiguous gap, duplicate tick, missing row digest, final-world mismatch, zero-tick no-outcome,
        # and timed repeat missing world/ticks/outcome.
        shared_truncated = _trace_record(
            4, None, rows=[(1, dict(world="w4", events="e1", orders="o1", receipts="r1"))]
        )
        non_contiguous = _trace_record(
            4,
            None,
            rows=[
                (1, dict(world="w1", events="e1", orders="o1", receipts="r1")),
                (2, dict(world="w2", events="e2", orders="o2", receipts="r2")),
                (4, dict(world="w3", events="e3", orders="o3", receipts="r3")),
                (5, dict(world="w4", events="e4", orders="o4", receipts="r4")),
            ],
        )
        duplicate_tick = _trace_record(
            4,
            None,
            rows=[
                (1, dict(world="w1", events="e1", orders="o1", receipts="r1")),
                (1, dict(world="w2", events="e2", orders="o2", receipts="r2")),
                (3, dict(world="w3", events="e3", orders="o3", receipts="r3")),
                (4, dict(world="w4", events="e4", orders="o4", receipts="r4")),
            ],
        )
        missing_row_field = _trace_record(
            2,
            None,
            rows=[
                (1, dict(world="w1", events="e1", orders="o1", receipts="r1")),
                (2, dict(world="w2", events="e2", orders="o2")),
            ],
        )
        final_row_disagrees = _trace_record(4, None, world_final="w_different")
        zero_ticks_no_outcome = _trace_record(0, None, rows=[])
        bad_timed_sample = [dict(ticks=4, outcome=None)]  # missing world checksum

        for label, args in (
            ("missing_ref_per_tick", (None, complete_ref, sample_ok, True)),
            ("missing_ref_final", (None, complete_ref, sample_ok, False)),
            ("missing_cand", (complete_ref, None, sample_ok, False)),
            ("missing_rows_when_per_tick", (_trace_record(4, None, rows=[]), _trace_record(4, None, rows=[]), sample_ok, True)),
            ("both_sides_truncated_4_ticks_1_row", (shared_truncated, shared_truncated, sample_ok, True)),
            ("both_sides_non_contiguous_ticks", (non_contiguous, non_contiguous, sample_ok, True)),
            ("both_sides_duplicate_tick", (duplicate_tick, duplicate_tick, sample_ok, True)),
            ("missing_per_tick_receipts_key", (missing_row_field, missing_row_field, [dict(ticks=2, outcome=None, world="w2", events="ev2")], True)),
            ("final_row_world_disagrees_with_checksum", (final_row_disagrees, final_row_disagrees, [dict(ticks=4, outcome=None, world="w_different", events="ev4")], True)),
            ("zero_ticks_without_outcome", (zero_ticks_no_outcome, zero_ticks_no_outcome, [], True)),
            ("incomplete_checksums", (dict(complete_ref, checksums={"world": "w4"}), complete_ref, sample_ok, False)),
            ("timed_sample_missing_world", (complete_ref, complete_ref, bad_timed_sample, True)),
        ):
            with self.subTest(unverified=label):
                p = bench.compare_parity(args[0], args[1], args[2], verify_ticks=args[3])
                self.assertEqual(p["status"], "unverified")
                self.assertFalse(p["exact_match"])
                self.assertFalse(p["compared_against_python"])
                self.assertFalse(p["verified_per_tick"])
                self.assertFalse(p["verified_final_state"])
        self.assertEqual(bench._overall_parity_status([]), ("unverified", False))

        # Timed repeat carrying orders/receipts is verified when present and caught on divergence.
        full_timed = [dict(ticks=4, outcome=None, world="w4", events="ev4", orders="or4", receipts="rc4")]
        p_full = bench.compare_parity(complete_ref, complete_ref, full_timed, verify_ticks=True)
        self.assertTrue(p_full["timed_repeats_full_parity"])
        self.assertEqual(p_full["timed_repeats_unchecked_fields"], [])
        bad_timed_receipt = [dict(ticks=4, outcome=None, world="w4", events="ev4", orders="or4", receipts="DIFF")]
        p_bad_rc = bench.compare_parity(complete_ref, complete_ref, bad_timed_receipt, verify_ticks=True)
        self.assertEqual(p_bad_rc["status"], "mismatch")
        self.assertFalse(p_bad_rc["exact_match"])
        self.assertIn("timed_receipts", p_bad_rc["first_mismatch"]["parts"])

        # 2) Clean --no-verify-ticks with reversed order (--configs core,python) and repeats=1:
        #    clearly reports final_state_match (NOT per_tick_match) and populates vs_python for core.
        with _mock_trusted_library(self.lib):
            out_final = self.tmp / "bench_final_clean.json"
            err_buf = StringIO()
            with redirect_stdout(StringIO()), redirect_stderr(err_buf):
                code = bench.main([
                    "--native-library", str(self.lib),
                    "--configs", "core,python",
                    "--scenes", "battle",
                    "--modes", "headless,studio",
                    "--ticks", "8", "--warmup", "0", "--repeats", "1",
                    "--no-verify-ticks", "--no-heap",
                    "--output", str(out_final),
                ])
            self.assertEqual(code, 0)
            doc_final = json.loads(out_final.read_text(encoding="utf-8"))
            self.assertTrue(doc_final["parity_ok"])
            self.assertEqual(doc_final["parity_status"], "final_state_match")
            self.assertIn("[FINAL-STATE OK]", err_buf.getvalue())
            self.assertNotIn("[PER-TICK OK]", err_buf.getvalue())
            self.assertEqual([r["config"] for r in doc_final["runs"][:2]], ["core", "python"])
            for r in doc_final["runs"]:
                self.assertEqual(r["parity"]["status"], "final_state_match")
                self.assertTrue(r["parity"]["compared_against_python"])
                self.assertFalse(r["parity"]["verified_per_tick"])
                self.assertTrue(r["parity"]["verified_final_state"])
                self.assertTrue(r["parity"]["final_state_match"])
                self.assertIsNone(r["parity"]["per_tick_match"])
                for key in ("world", "events", "orders", "receipts", "ticks", "outcome"):
                    self.assertIn(key, r["checksums"])
            core_headless = next(r for r in doc_final["runs"] if r["mode"] == "headless" and r["config"] == "core")
            self.assertIsNotNone(core_headless["vs_python"])
            self.assertIn("wall_speedup", core_headless["vs_python"])

        # 3) Deterministic negative tests: controllable backend divergence ONLY when 'core' is active,
        #    with reversed config order (--configs core,python), repeats=1, and --no-verify-ticks!
        from sim.world import World

        def diverge_world_step(orig):
            def wrapped(self_world, *args, **kwargs):
                res = orig(self_world, *args, **kwargs)
                if active_modules() == ("core",) and self_world.tick == 2:
                    u = next(iter(self_world.units.values()))
                    u.hp = max(1.0, u.hp - 1.0)
                return res
            return wrapped

        def diverge_receipts_only(orig):
            def wrapped(self_world, batches):
                receipts = orig(self_world, batches)
                if active_modules() == ("core",) and self_world.tick == 0:
                    return (*receipts, (1, 999999, "injected_receipt_diff"))
                return receipts
            return wrapped

        def diverge_events_only(orig):
            def wrapped(self_world, *args, **kwargs):
                res = orig(self_world, *args, **kwargs)
                if active_modules() == ("core",) and self_world.tick == 2:
                    self_world.events.append({"tick": self_world.tick, "type": "injected_event_diff"})
                return res
            return wrapped

        def diverge_outcome_early(orig):
            def wrapped(self_world, *args, **kwargs):
                res = orig(self_world, *args, **kwargs)
                if active_modules() == ("core",) and self_world.tick == 3:
                    self_world.outcome = {"status": "draw", "winners": []}
                return res
            return wrapped

        negatives = [
            ("world_diff", World, "step", diverge_world_step, "world"),
            ("receipt_diff", World, "issue", diverge_receipts_only, "receipts"),
            ("event_diff", World, "step", diverge_events_only, "events"),
            ("outcome_and_tick_diff", World, "step", diverge_outcome_early, "outcome"),
        ]
        with _mock_trusted_library(self.lib):
            for label, cls, attr, wrapper, expected_part in negatives:
                with self.subTest(negative=label):
                    out_neg = self.tmp / f"bench_neg_{label}.json"
                    err_buf = StringIO()
                    orig_fn = getattr(cls, attr)
                    with patch.object(cls, attr, wrapper(orig_fn)), redirect_stdout(StringIO()), redirect_stderr(err_buf):
                        code = bench.main([
                            "--native-library", str(self.lib),
                            "--configs", "core,python",
                            "--scenes", "battle",
                            "--modes", "headless,studio",
                            "--ticks", "6", "--warmup", "0", "--repeats", "1",
                            "--no-verify-ticks", "--no-heap",
                            "--output", str(out_neg),
                        ])
                    self.assertEqual(code, 1, label)
                    doc = json.loads(out_neg.read_text(encoding="utf-8"))
                    self.assertFalse(doc["ok"])
                    self.assertFalse(doc["parity_ok"])
                    self.assertEqual(doc["parity_status"], "mismatch")
                    self.assertIn("[MISMATCH]", err_buf.getvalue())
                    for mode in ("headless", "studio"):
                        core_row = next(r for r in doc["runs"] if r["mode"] == mode and r["config"] == "core")
                        py_row = next(r for r in doc["runs"] if r["mode"] == mode and r["config"] == "python")
                        self.assertEqual(core_row["parity"]["status"], "mismatch")
                        self.assertFalse(core_row["parity"]["exact_match"])
                        self.assertIn(expected_part, core_row["parity"]["first_mismatch"]["parts"])
                        self.assertEqual(py_row["parity"]["status"], "final_state_match")
                        self.assertTrue(py_row["parity"]["exact_match"])

            # Direct Python API call with configs=[core] ONLY (no 'python' preset in list) STILL checks against
            # independent Python reference and rejects world divergence.
            with patch.object(World, "step", diverge_world_step(World.step)):
                direct = bench.benchmark(
                    native_library=self.lib,
                    configs=[parse_preset("core")],
                    scenes=("battle",),
                    modes=("headless",),
                    ticks=6,
                    warmup=0,
                    repeats=1,
                    verify_ticks=False,
                    measure_heap=False,
                )
            self.assertFalse(direct["parity_ok"])
            self.assertEqual(direct["parity_status"], "mismatch")
            self.assertEqual(direct["runs"][0]["parity"]["status"], "mismatch")

    def test_studio_fog_of_war_seat_isolation_across_views_save_replay_branch_and_pause_resume(self):
        from sim.world import World

        with standin.pinned(), _mock_trusted_library(self.lib):
            profiles = standin.profiles()
            host = NativeHost.configure(str(self.lib), modules="all", presets=["all"])

            # Two-branch fog-of-war proof: Seat 1 and Seat 2 start 36 tiles apart in MATCH
            # (completely outside each other's sight). Both branches share identical Seat 1 inputs
            # and identical static config; ONLY invisible Seat 2's hidden commands differ:
            #   Branch A: hidden Seat 2 submits no orders (quiet).
            #   Branch B: hidden Seat 2 submits real governor orders + triggers command/economy/ai/research
            #             calls and fallback reasons/categories on the active NativeScope.
            world_role: dict[int, str] = {}
            orig_issue = World.issue

            def branch_issue(self_world, batches):
                role = world_role.get(id(self_world))
                if role == "A" and 2 in batches:
                    batches = dict(batches)
                    batches[2] = ()
                elif role == "B" and 2 in batches:
                    if active_modules() == MODULES:
                        _bump(runtime._VARS["ai"].get(), "ai", call=3, fallback=2)
                        _bump(runtime._VARS["command"].get(), "command", call=4, fallback=1)
                        _bump(runtime._VARS["economy"].get(), "economy", call=5, fallback=2)
                        _bump(runtime._VARS["research"].get(), "research", call=2, fallback=1)
                return orig_issue(self_world, batches)

            with patch.object(World, "issue", branch_issue):
                room_a = Room(profiles, Store(self.tmp / "fow_a"), {}, backend=host)
                room_b = Room(profiles, Store(self.tmp / "fow_b"), {}, backend=host)
                room_a.command(dict(id=1, op="load", config=MATCH, backend="all"))
                room_b.command(dict(id=1, op="load", config=MATCH, backend="all"))
                world_role[id(room_a.battle.world)] = "A"
                world_role[id(room_b.battle.world)] = "B"
                self.assertEqual(room_a.battle.world.observe(1).visible, ())
                self.assertEqual(room_b.battle.world.observe(1).visible, ())

                def normalize_seat_msg(msg):
                    """Strip only per-run UUID/filename/wall-clock actual; keep every game & backend field."""
                    copy = json.loads(json.dumps(msg, ensure_ascii=False))
                    copy.pop("actual", None)
                    if copy.get("saved") is not None:
                        copy["saved"] = "<SAVED>"
                    if "meta" in copy and isinstance(copy["meta"], dict):
                        meta = copy["meta"]
                        if "run" in meta and isinstance(meta["run"], dict):
                            meta["run"] = {"id": "<RUN>", "parent": "<PARENT>" if meta["run"].get("parent") else None}
                    return copy

                def assert_seat_safe(msg, label):
                    self.assertEqual(msg["status"]["error"], "", label)
                    be = msg["backend"]
                    self.assertEqual(be["scope"], "seat", label)
                    self.assertTrue(be["statsRedacted"], label)
                    self.assertEqual(be["preset"], "all", label)
                    self.assertEqual(be["enabled"], list(MODULES), label)
                    self.assertEqual(be["library"]["sourceStatus"], "matched", label)
                    self.assertTrue(be["library"]["sha256"], label)
                    self.assertNotIn("called", be, label)
                    self.assertNotIn("activeBackend", be, label)
                    self.assertNotIn("modules", be, label)
                    raw = json.dumps(msg, ensure_ascii=False)
                    self.assertNotIn(str(self.lib), raw, label)
                    self.assertNotIn("below_minimum", raw, label)
                    self.assertNotIn("unsupported", raw, label)
                    self.assertNotIn("post:range", raw, label)

                # 1) Switch to Seat 1 fog-of-war view on both branches.
                va = room_a.command(dict(id=2, op="view", seat=1))
                vb = room_b.command(dict(id=2, op="view", seat=1))
                assert_seat_safe(va, "view_a")
                assert_seat_safe(vb, "view_b")
                self.assertEqual(normalize_seat_msg(va), normalize_seat_msg(vb))

                # 2) Advance ticks & decision boundary in Seat 1 view.
                for req_id, op in ((3, "tick"), (4, "tick"), (5, "decision")):
                    ma = room_a.command(dict(id=req_id, op=op))
                    mb = room_b.command(dict(id=req_id, op=op))
                    assert_seat_safe(ma, f"{op}_{req_id}_a")
                    assert_seat_safe(mb, f"{op}_{req_id}_b")
                    self.assertEqual(normalize_seat_msg(ma), normalize_seat_msg(mb))

                # 3) Play / pulse / pause (pause-resume cycle) in Seat 1 view.
                pa = room_a.command(dict(id=6, op="play"))
                pb = room_b.command(dict(id=6, op="play"))
                assert_seat_safe(pa, "play_a")
                assert_seat_safe(pb, "play_b")
                self.assertEqual(normalize_seat_msg(pa), normalize_seat_msg(pb))
                room_a.clock.pending = 1.0
                room_b.clock.pending = 1.0
                room_a.battle.set_speed(1)
                room_b.battle.set_speed(1)
                pul_a = room_a.pulse(wanted=True)
                pul_b = room_b.pulse(wanted=True)
                self.assertIsNotNone(pul_a)
                self.assertIsNotNone(pul_b)
                assert_seat_safe(pul_a, "pulse_a")
                assert_seat_safe(pul_b, "pulse_b")
                self.assertEqual(normalize_seat_msg(pul_a), normalize_seat_msg(pul_b))
                z_a = room_a.command(dict(id=7, op="pause"))
                z_b = room_b.command(dict(id=7, op="pause"))
                assert_seat_safe(z_a, "pause_a")
                assert_seat_safe(z_b, "pause_b")
                self.assertEqual(normalize_seat_msg(z_a), normalize_seat_msg(z_b))

                # 4) Save while in Seat 1 view: live Seat 1 response stays redacted & identical;
                #    explicit offline replay contains complete referee totals!
                sa = room_a.command(dict(id=8, op="save"))
                sb = room_b.command(dict(id=8, op="save"))
                assert_seat_safe(sa, "save_a")
                assert_seat_safe(sb, "save_b")
                self.assertEqual(normalize_seat_msg(sa), normalize_seat_msg(sb))
                replay_a = json.loads(room_a.store.read(sa["saved"]).decode("utf-8"))
                replay_b = json.loads(room_b.store.read(sb["saved"]).decode("utf-8"))
                self.assertEqual(replay_a["summary"]["backend"]["scope"], "referee")
                self.assertEqual(replay_b["summary"]["backend"]["scope"], "referee")
                self.assertEqual(replay_a["summary"]["backend"]["modules"]["command"]["callsTotal"], 0)
                self.assertGreater(replay_b["summary"]["backend"]["modules"]["command"]["callsTotal"], 0)
                self.assertGreater(replay_b["summary"]["backend"]["modules"]["economy"]["callsTotal"], 0)
                self.assertGreater(replay_b["summary"]["backend"]["modules"]["ai"]["callsTotal"], 0)
                self.assertGreater(replay_b["summary"]["backend"]["modules"]["command"]["fallbackTotal"], 0)
                self.assertGreater(replay_b["summary"]["backend"]["modules"]["ai"]["fallbackTotal"], 0)

                # 5) Switch to referee view (seat=None): full expected counts immediately visible!
                ra = room_a.command(dict(id=9, op="view", seat=None))
                rb = room_b.command(dict(id=9, op="view", seat=None))
                self.assertEqual(ra["backend"]["scope"], "referee")
                self.assertFalse(ra["backend"]["statsRedacted"])
                self.assertEqual(rb["backend"]["scope"], "referee")
                self.assertFalse(rb["backend"]["statsRedacted"])
                self.assertEqual(ra["backend"]["called"], [])
                self.assertEqual(set(rb["backend"]["called"]), {"command", "economy", "ai", "research"})
                self.assertGreater(rb["backend"]["modules"]["command"]["callsTotal"], ra["backend"]["modules"]["command"]["callsTotal"])
                self.assertGreater(rb["backend"]["modules"]["economy"]["callsTotal"], ra["backend"]["modules"]["economy"]["callsTotal"])
                self.assertGreater(rb["backend"]["modules"]["ai"]["callsTotal"], ra["backend"]["modules"]["ai"]["callsTotal"])
                self.assertIn("below_minimum", rb["backend"]["modules"]["ai"]["reason"])
                # Also prove Seat 2's world actually diverged between Branch A and Branch B while Seat 1 saw no diff.
                self.assertNotEqual(room_a.battle.world.checksum(), room_b.battle.world.checksum())

                # 6) Switch back to Seat 1 and branch live: branch preserves seat=1 and stays redacted!
                room_a.command(dict(id=10, op="view", seat=1))
                room_b.command(dict(id=10, op="view", seat=1))
                tick_now = room_a.battle.world.tick
                self.assertEqual(tick_now, room_b.battle.world.tick)
                ba = room_a.command(dict(id=11, op="branch", tick=tick_now))
                bb = room_b.command(dict(id=11, op="branch", tick=tick_now))
                world_role[id(room_a.battle.world)] = "A"
                world_role[id(room_b.battle.world)] = "B"
                self.assertEqual(ba["seat"], 1)
                self.assertEqual(bb["seat"], 1)
                assert_seat_safe(ba, "branch_a")
                assert_seat_safe(bb, "branch_b")
                self.assertEqual(normalize_seat_msg(ba), normalize_seat_msg(bb))
                # Advance across Seat 2's 4-tick decision period after live branch in Seat 1 view -> still zero diff!
                for req_id in range(12, 17):
                    bta = room_a.command(dict(id=req_id, op="tick"))
                    btb = room_b.command(dict(id=req_id, op="tick"))
                    assert_seat_safe(bta, f"branch_tick_{req_id}_a")
                    assert_seat_safe(btb, f"branch_tick_{req_id}_b")
                    self.assertEqual(normalize_seat_msg(bta), normalize_seat_msg(btb))
                # Referee view after live branch sees Branch B's new counts cleanly!
                bra = room_a.command(dict(id=17, op="view", seat=None))
                brb = room_b.command(dict(id=17, op="view", seat=None))
                self.assertEqual(bra["backend"]["called"], [])
                self.assertEqual(set(brb["backend"]["called"]), {"command", "economy", "ai", "research"})

    def test_bench_zero_and_subresolution_cpu_time_and_scene_applicability(self):
        # 1) Zero process CPU time (common on Windows short runs with ~15.6ms process_time quantum)
        #    MUST yield null derived CPU metrics and null cpu_speedup, NEVER 48e9 ticks/s or 1e7x speedup!
        zero_cpu_sample = [dict(ticks=48, hz=4, wall_s=0.012, cpu_s=0.0, peak_rss_bytes=1024,
                                rendered_pictures=3, max_frame_bytes=512)]
        valid_sample = [dict(ticks=48, hz=4, wall_s=0.024, cpu_s=0.016, peak_rss_bytes=1024,
                             rendered_pictures=3, max_frame_bytes=512)]
        zero_wall_sample = [dict(ticks=48, hz=4, wall_s=0.0, cpu_s=0.0, peak_rss_bytes=1024,
                                 rendered_pictures=3, max_frame_bytes=512)]

        m_zero_cpu = bench._metrics(zero_cpu_sample, None)
        self.assertTrue(m_zero_cpu["wall_valid"])
        self.assertFalse(m_zero_cpu["cpu_valid"])
        self.assertTrue(m_zero_cpu["cpu_insufficient_reason"])
        self.assertIsNone(m_zero_cpu["ms_per_tick_cpu"])
        self.assertIsNone(m_zero_cpu["ticks_per_s_cpu"])
        self.assertIsNone(m_zero_cpu["sim_x_realtime_cpu"])
        self.assertIsNone(m_zero_cpu["matches_per_s_cpu"])
        self.assertIsNotNone(m_zero_cpu["ticks_per_s_wall"])

        m_valid = bench._metrics(valid_sample, None)
        self.assertTrue(m_valid["cpu_valid"])
        self.assertEqual(m_valid["cpu_insufficient_reason"], "")

        m_zero_wall = bench._metrics(zero_wall_sample, None)
        self.assertFalse(m_zero_wall["wall_valid"])
        self.assertIsNone(m_zero_wall["ticks_per_s_wall"])
        self.assertIsNone(m_zero_wall["ui"]["pictures_per_s_wall"])

        # Zero denominator (candidate cpu == 0.0) -> cpu_speedup is None (not 1.6e7x!).
        vs_zero_denom = bench.compute_vs_python(m_valid, m_zero_cpu)
        self.assertEqual(vs_zero_denom["wall_speedup"], 2.0)
        self.assertIsNone(vs_zero_denom["cpu_speedup"])
        self.assertFalse(vs_zero_denom["cpu_valid"])
        self.assertIn("candidate", vs_zero_denom["cpu_insufficient_reason"])

        # Zero numerator (Python reference cpu == 0.0, candidate cpu > 0) -> cpu_speedup is None (not 0.0x!).
        vs_zero_numer = bench.compute_vs_python(m_zero_cpu, m_valid)
        self.assertEqual(vs_zero_numer["wall_speedup"], 0.5)
        self.assertIsNone(vs_zero_numer["cpu_speedup"])
        self.assertFalse(vs_zero_numer["cpu_valid"])
        self.assertIn("Python reference", vs_zero_numer["cpu_insufficient_reason"])

        # Both zero -> cpu_speedup is None.
        vs_both_zero = bench.compute_vs_python(m_zero_cpu, m_zero_cpu)
        self.assertIsNone(vs_both_zero["cpu_speedup"])
        self.assertFalse(vs_both_zero["cpu_valid"])
        self.assertIn("both", vs_both_zero["cpu_insufficient_reason"])

        # Sub-microsecond sample (0.00000075s rounds to 1e-6 in median display, but raw wall_valid/cpu_valid
        # are False): compute_vs_python MUST honor wall_valid/cpu_valid and return None (NOT 15625x!).
        sub_us_sample = [dict(ticks=48, hz=4, wall_s=0.00000075, cpu_s=0.00000075, peak_rss_bytes=1024)]
        win_quantum_sample = [dict(ticks=48, hz=4, wall_s=0.015625, cpu_s=0.015625, peak_rss_bytes=1024)]
        m_sub_us = bench._metrics(sub_us_sample, None)
        m_win_q = bench._metrics(win_quantum_sample, None)
        self.assertEqual(m_sub_us["wall_s"]["median"], 1e-6)
        self.assertEqual(m_sub_us["cpu_s"]["median"], 1e-6)
        self.assertFalse(m_sub_us["wall_valid"])
        self.assertFalse(m_sub_us["cpu_valid"])
        self.assertIsNone(m_sub_us["ticks_per_s_wall"])
        self.assertIsNone(m_sub_us["ticks_per_s_cpu"])

        vs_cand_sub_us = bench.compute_vs_python(m_win_q, m_sub_us)
        self.assertIsNone(vs_cand_sub_us["wall_speedup"])
        self.assertIsNone(vs_cand_sub_us["cpu_speedup"])
        self.assertFalse(vs_cand_sub_us["wall_valid"])
        self.assertFalse(vs_cand_sub_us["cpu_valid"])

        vs_ref_sub_us = bench.compute_vs_python(m_sub_us, m_win_q)
        self.assertIsNone(vs_ref_sub_us["wall_speedup"])
        self.assertIsNone(vs_ref_sub_us["cpu_speedup"])
        self.assertFalse(vs_ref_sub_us["wall_valid"])
        self.assertFalse(vs_ref_sub_us["cpu_valid"])

        # Backward compatibility: legacy minimal dicts without wall_valid/cpu_valid keys still compute ratios.
        legacy_ref = dict(wall_s=dict(median=0.04), cpu_s=dict(median=0.02))
        legacy_cand = dict(wall_s=dict(median=0.01), cpu_s=dict(median=0.01))
        vs_legacy = bench.compute_vs_python(legacy_ref, legacy_cand)
        self.assertEqual(vs_legacy["wall_speedup"], 4.0)
        self.assertEqual(vs_legacy["cpu_speedup"], 2.0)
        self.assertTrue(vs_legacy["wall_valid"])
        self.assertTrue(vs_legacy["cpu_valid"])

        # 2) End-to-end bench.benchmark + _format_summary with process_time() returning 0.0:
        #    produces valid JSON nulls, marks cpu_timing_valid=False, prints n/a + note (never Nonex).
        with _mock_trusted_library(self.lib), patch.object(bench, "process_time", return_value=0.0):
            report = bench.benchmark(
                native_library=self.lib,
                configs=bench.parse_configs("python,core", has_library=True),
                scenes=("battle",),
                modes=("headless",),
                ticks=6,
                warmup=0,
                repeats=1,
                verify_ticks=True,
                measure_heap=False,
            )
        self.assertTrue(report["parity_ok"])
        self.assertFalse(report["cpu_timing_valid"])
        self.assertEqual(len(report["cpu_insufficient_runs"]), 2)
        core_run = next(r for r in report["runs"] if r["config"] == "core")
        self.assertIsNone(core_run["timing"]["ticks_per_s_cpu"])
        self.assertIsNone(core_run["vs_python"]["cpu_speedup"])
        # JSON serialization stays strict (no NaN/Inf).
        encoded = json.dumps(report, allow_nan=False)
        self.assertIn('"cpu_speedup": null', encoded)
        summary = bench._format_summary(report)
        self.assertIn("insufficient_cpu_res", summary)
        self.assertIn("cpu=n/a", summary)
        self.assertIn("Note: CPU timer resolution insufficient", summary)
        self.assertNotIn("Nonex", summary)

        # 3) Scene applicability metadata distinguishes full-coverage vs partial-coverage scenes.
        self.assertEqual(set(bench.SCENE_APPLICABLE_MODULES["per_xs"]), set(MODULES))
        self.assertEqual(set(bench.SCENE_APPLICABLE_MODULES["skirmish"]), set(MODULES))
        self.assertEqual(
            set(bench.SCENE_APPLICABLE_MODULES["battle"]),
            {"core", "command", "combat", "research", "economy"},
        )
        self.assertEqual(
            set(bench.SCENE_APPLICABLE_MODULES["economy_tech"]),
            {"core", "command", "research", "economy", "ai"},
        )
        with _mock_trusted_library(self.lib):
            partial = bench.benchmark(
                native_library=self.lib,
                configs=bench.parse_configs("python,economy,ai,combat", has_library=True),
                scenes=("battle", "economy_tech"),
                modes=("headless",),
                ticks=4,
                warmup=0,
                repeats=1,
                verify_ticks=False,
                measure_heap=False,
                require_executed=True,
            )
        # Strict --require-executed: uncalled enabled modules ALWAYS fail executed_ok even when applicable.
        self.assertFalse(partial["executed_ok"])
        by_sc = {(r["scene"], r["config"]): r for r in partial["runs"]}
        self.assertEqual(by_sc[("battle", "economy")]["inapplicable_enabled_modules"], [])
        self.assertEqual(by_sc[("battle", "economy")]["unused_enabled_modules"], ["economy"])
        self.assertEqual(by_sc[("battle", "ai")]["inapplicable_enabled_modules"], ["ai"])
        self.assertEqual(by_sc[("economy_tech", "combat")]["inapplicable_enabled_modules"], ["combat"])
        self.assertEqual(by_sc[("battle", "combat")]["inapplicable_enabled_modules"], [])

    def test_bench_requested_ticks_and_legal_termination_fault_injection(self):
        def _rec(ticks, outcome, *, per_tick=True):
            rows = (
                [
                    (t, dict(world=f"w{t}", events=f"e{t}", orders=f"o{t}", receipts=f"r{t}"))
                    for t in range(1, ticks + 1)
                ]
                if per_tick
                else []
            )
            w_end = f"w{ticks}" if ticks > 0 else "w0"
            return dict(
                ticks=ticks,
                outcome=outcome,
                per_tick=per_tick,
                rows=rows,
                checksums=dict(
                    world=w_end,
                    events=f"ev{ticks}",
                    orders=f"or{ticks}",
                    receipts=f"rc{ticks}",
                    ticks=ticks,
                    outcome=outcome,
                    events_total=ticks,
                    orders_total=ticks,
                    receipts_total=ticks,
                ),
            )

        # 1) Positive legal terminations against requested_ticks:
        #    natural early win (202/300), multi-seat team victory, natural early draw, exact timeout at limit,
        #    exact reach without outcome.
        for label, ticks, req, outcome, per_tick, exp_term in (
            ("early_win_202_per_tick", 202, 300, dict(status="win", winners=[1]), True, "natural_early_finish"),
            ("early_win_202_final_only", 202, 300, dict(status="win", winners=[1]), False, "natural_early_finish"),
            ("team_early_win", 40, 80, dict(status="win", winners=[1, 3]), True, "natural_early_finish"),
            ("early_draw", 12, 40, dict(status="draw", winners=[]), True, "natural_early_finish"),
            ("timeout_at_limit", 4, 4, dict(status="timeout", winners=[]), True, "timeout_at_limit"),
            ("timeout_at_limit_final_only", 4, 4, dict(status="timeout", winners=[]), False, "timeout_at_limit"),
            ("reached_ticks_no_outcome", 4, 4, None, True, "reached_requested_ticks"),
        ):
            with self.subTest(legal=label):
                r = _rec(ticks, outcome, per_tick=per_tick)
                s = [dict(ticks=ticks, outcome=outcome, world=f"w{ticks}", events=f"ev{ticks}")]
                p = bench.compare_parity(r, r, s, verify_ticks=per_tick, requested_ticks=req)
                self.assertEqual(p["status"], "per_tick_match" if per_tick else "final_state_match")
                self.assertTrue(p["exact_match"])
                self.assertEqual(p["requested_ticks"], req)
                self.assertEqual(p["termination"], exp_term)

        # 2) Negative illegal terminations & forged outcome schemas (both per-tick and --no-verify-ticks):
        #    premature timeout, overshoot, untruncated stop without outcome, zero-tick early win,
        #    forged win without winners / invalid winners, forged draw or timeout with winners.
        for label, ticks, req, outcome, per_tick, needle in (
            ("premature_timeout_per_tick", 3, 4, dict(status="timeout", winners=[]), True, "premature timeout"),
            ("premature_timeout_final_only", 3, 4, dict(status="timeout", winners=[]), False, "premature timeout"),
            ("overshoot_per_tick", 5, 4, dict(status="timeout", winners=[]), True, "overshoot"),
            ("overshoot_final_only", 5, 4, None, False, "overshoot"),
            ("truncated_no_outcome_per_tick", 3, 4, None, True, "truncated without terminal outcome"),
            ("truncated_no_outcome_final_only", 3, 4, None, False, "truncated without terminal outcome"),
            ("zero_tick_fake_win", 0, 4, dict(status="win", winners=[1]), True, "invalid early termination"),
            ("forged_win_empty_winners_per_tick", 4, 4, dict(status="win", winners=[]), True, "winners must be non-empty"),
            ("forged_win_empty_winners_final_only", 4, 4, dict(status="win", winners=[]), False, "winners must be non-empty"),
            ("forged_win_missing_winners", 4, 4, dict(status="win"), True, "winners must be a list"),
            ("forged_win_duplicate_winners", 4, 4, dict(status="win", winners=[1, 1]), True, "unique positive seat IDs"),
            ("forged_win_nonpositive_winner", 4, 4, dict(status="win", winners=[0]), True, "unique positive seat IDs"),
            ("forged_win_bool_winner", 4, 4, dict(status="win", winners=[True]), True, "unique positive seat IDs"),
            ("forged_draw_with_winners_per_tick", 4, 4, dict(status="draw", winners=[1]), True, "winners must be empty"),
            ("forged_draw_with_winners_final_only", 4, 4, dict(status="draw", winners=[1]), False, "winners must be empty"),
            ("forged_timeout_with_winners_per_tick", 4, 4, dict(status="timeout", winners=[1]), True, "winners must be empty"),
            ("forged_timeout_with_winners_final_only", 4, 4, dict(status="timeout", winners=[1]), False, "winners must be empty"),
            ("forged_timeout_missing_winners", 4, 4, dict(status="timeout"), True, "winners must be a list"),
        ):
            with self.subTest(illegal=label):
                r = _rec(ticks, outcome, per_tick=per_tick)
                s = [dict(ticks=ticks, outcome=outcome, world=f"w{ticks}", events=f"ev{ticks}")]
                p = bench.compare_parity(r, r, s, verify_ticks=per_tick, requested_ticks=req)
                self.assertEqual(p["status"], "unverified")
                self.assertFalse(p["exact_match"])
                self.assertEqual(p["termination"], "invalid")
                self.assertIn(needle, p["reason"])

        # 3) End-to-end fault injection: BOTH Python reference & candidate prematurely time out at ticks-1
        #    via patched SCENES['battle'] factory (3 complete rows for 4 requested ticks -> MUST NOT PASS!).
        orig_builder, default_ticks, hz, desc = bench.SCENES["battle"]
        short_factory = lambda seed, ticks: orig_builder(seed, ticks - 1)
        for verify_ticks in (True, False):
            with self.subTest(fault_injection_verify_ticks=verify_ticks):
                with patch.dict(bench.SCENES, {"battle": (short_factory, default_ticks, hz, desc)}):
                    rep = bench.benchmark(
                        scenes=("battle",),
                        modes=("headless",),
                        ticks=4,
                        warmup=0,
                        repeats=1,
                        verify_ticks=verify_ticks,
                        measure_heap=False,
                    )
                self.assertFalse(rep["ok"])
                self.assertFalse(rep["parity_ok"])
                self.assertEqual(rep["parity_status"], "unverified")
                row = rep["runs"][0]
                self.assertEqual(row["checksums"]["ticks"], 3)
                self.assertEqual(row["checksums"]["outcome"]["status"], "timeout")
                self.assertEqual(row["parity"]["status"], "unverified")
                self.assertFalse(row["parity"]["exact_match"])
                self.assertEqual(row["parity"]["termination"], "invalid")
                self.assertIn("premature timeout", row["parity"]["reason"])

        # 4) Real natural 202-tick early victory on 'battle' (requested 210 ticks, --no-verify-ticks) still passes!
        early_rep = bench.benchmark(
            scenes=("battle",),
            modes=("headless",),
            ticks=210,
            warmup=0,
            repeats=1,
            verify_ticks=False,
            measure_heap=False,
        )
        self.assertTrue(early_rep["ok"])
        self.assertTrue(early_rep["parity_ok"])
        self.assertEqual(early_rep["parity_status"], "final_state_match")
        early_row = early_rep["runs"][0]
        self.assertEqual(early_row["checksums"]["ticks"], 202)
        self.assertEqual(early_row["checksums"]["outcome"]["status"], "win")
        self.assertEqual(early_row["parity"]["termination"], "natural_early_finish")

    def test_merged_wildlife_and_native_runtime_work_together(self):
        with _mock_trusted_library(self.lib):
            # 1) sim match CLI with BOTH --wildlife demo AND --native-library/--native-modules
            #    Runs cleanly even if a host sets AOE2_PROFILE_DIR (isolated by _isolated_public_env),
            #    while production converted.configured STILL strictly rejects mismatched custom openings!
            combined = Path(__file__).resolve().parents[1] / "combined.json"
            profile_parent = self.tmp / "host_profile_parent"
            standin.write(profile_parent)
            with standin.pinned():
                # Verify production fingerprint enforcement is NOT weakened when AOE2_PROFILE_DIR is explicitly active.
                wrong_book = self.tmp / "wrong_opening.json"
                wrong_book.write_text(json.dumps({"schema": "sim.openings.v1", "base": "tc"}), encoding="utf-8")
                with patch.dict(os.environ, {"AOE2_PROFILE_DIR": str(profile_parent)}, clear=False):
                    with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                        with self.assertRaises(SystemExit) as exited:
                            sim_cli.main([
                                "match", "--seconds", "4", "--seed", "7",
                                "--openings", str(wrong_book), "--wildlife", "demo",
                                "--stdout-only",
                            ])
                    self.assertEqual(exited.exception.code, 2)

            out_match = self.tmp / "wild_native_match.json"
            with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                sim_cli.main([
                    "match", "--seconds", "4", "--seed", "7",
                    "--openings", str(combined), "--wildlife", "demo",
                    "--native-library", str(self.lib), "--native-modules", "core,economy",
                    "--output", str(out_match),
                ])
            doc = json.loads(out_match.read_text(encoding="utf-8"))
            self.assertEqual(doc["native"]["enabled"], ["core", "economy"])
            self.assertNotIn(str(self.lib), out_match.read_text(encoding="utf-8"))

            # 2) sim.session new --wildlife demo --native-library ... -> step -> verify
            s0 = self.tmp / "wild_s0.json"
            s1 = self.tmp / "wild_s1.json"
            with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                session_cli.main([
                    "new", "match", str(s0), "--seed", "7", "--book", str(combined), "--wildlife", "demo",
                    "--native-library", str(self.lib), "--native-modules", "core",
                ])
                session_cli.main([
                    "step", str(s0), str(s1), "--steps", "1",
                    "--native-library", str(self.lib), "--native-modules", "core",
                ])
                session_cli.main(["verify", str(s1)])
            self.assertNotIn(str(self.lib), s1.read_text(encoding="utf-8"))

            # 3) Studio Room + verified standin wildlife release + NativeHost together (load, tick, save, branch)
            rel_dir, pin = standin.write_wildlife_release(self.tmp / "rel")
            with standin.pinned(pin):
                profiles = standin.profiles(wildlife_path=rel_dir)
                host = NativeHost.configure(str(self.lib), modules="core+combat", presets=["core+combat"])
                room = Room(profiles, Store(self.tmp / "wild_studio"), {}, backend=host)
                cfg = dict(MATCH, wildlife="converted")
                loaded = room.command(dict(id=1, op="load", config=cfg))
                self.assertTrue(loaded["meta"]["wildlife"]["verified"])
                self.assertEqual(loaded["meta"]["backend"]["preset"], "core+combat")
                room.command(dict(id=2, op="tick"))
                saved = room.command(dict(id=3, op="save"))
                branched = room.command(dict(id=4, op="branch", tick=saved["frame"]["tick"]))
                self.assertTrue(branched["meta"]["wildlife"]["verified"])
                self.assertEqual(branched["meta"]["backend"]["preset"], "core+combat")

            # 4) Studio diagnose with wildlife + verify + NativeScope
            with standin.pinned(pin):
                profiles = standin.profiles(wildlife_path=rel_dir)
                scripts = {"p": branch_script()}
                scope = NativeScope.open(str(self.lib), ("core", "ai"))
                cfg_diag = dict(SCRIPTED, wildlife="converted")
                res = studio_diagnose.diagnose(cfg_diag, profiles["match"], scripts, seconds=4, window_s=2, verify=True, backend=scope)
                self.assertTrue(res["verified"]["identical"])
                self.assertEqual(res["native"]["enabled"], ["core", "ai"])
                self.assertNotIn(str(self.lib), json.dumps(res, ensure_ascii=False))


@needs_library
class RealLibraryRuntimeTests(unittest.TestCase):
    """End-to-end verification with a real compiled aoes_native library from sim/native."""

    def test_real_library_bench_single_combo_all_and_studio_parity(self):
        configs = bench.parse_configs("python,core,command,combat,research,economy,ai,core+combat,all", has_library=True)
        report = bench.benchmark(
            native_library=LIBRARY,
            configs=configs,
            scenes=("per_xs", "skirmish", "battle", "economy_tech"),
            modes=("headless", "studio"),
            ticks=24,
            warmup=0,
            repeats=1,
            verify_ticks=True,
            measure_heap=False,
        )
        self.assertTrue(report["parity_ok"], [r["parity"] for r in report["runs"] if not r["parity"]["exact_match"]])
        self.assertEqual(report["library"]["sourceStatus"], "matched")
        # Across the 4 scenes with 'all', every one of the 6 modules must have actually executed in Rust.
        executed = set()
        for r in report["runs"]:
            if r["config"] == "all":
                executed.update(r["execution"]["called"])
        self.assertEqual(executed, set(MODULES))

    def test_real_multiworker_batch_all_six_modules(self):
        # Interleave arena & match jobs and synchronize two real spawned child processes via a
        # filesystem rendezvous so BOTH distinct OS worker processes reliably initialize the real
        # DLL and execute jobs on Windows and Linux without timing guesswork.
        jobs = [
            _arena_job("a0", seed=71),
            _match_job("m0", seed=75),
            _arena_job("a1", seed=72),
            _match_job("m1", seed=76),
        ]
        with TemporaryDirectory() as tmp:
            sync_dir = Path(tmp) / "sync"
            sync_dir.mkdir()
            with patch(
                "sim.batch.ProcessPoolExecutor",
                side_effect=lambda *a, **kw: _SynchronizedSpawnPool(*a, sync_dir=str(sync_dir), **kw),
            ):
                res = batch.run_batch(jobs, workers=2, native_library=LIBRARY, native_modules="all")
        ref = Context().run(batch.run_batch, jobs, workers=1)
        self.assertTrue(batch.compare(ref, res)["all_match"])
        nm = res["summary"]["native_modules"]
        self.assertEqual(nm["library"]["sourceStatus"], "matched")
        self.assertEqual(nm["status"], "pass", nm["problems"])
        self.assertEqual(len(nm["workers"]), 2)
        self.assertTrue(all(len(w["jobs"]) >= 1 for w in nm["workers"]))
        self.assertEqual(sum(len(w["jobs"]) for w in nm["workers"]), len(jobs))
        self.assertEqual(set(nm["called"]), set(MODULES))

    def test_real_studio_room_short_clip_branch_and_python_parity(self):
        with standin.pinned(), TemporaryDirectory() as tmp:
            profiles, scripts = standin.profiles(), {"p": branch_script()}
            host = NativeHost.configure(LIBRARY, modules="all", presets=["core", "core+combat", "all"])
            called_union: set[str] = set()

            # 1) Scripted Studio match clip (PER+XS + built-in governor): covers ai/core/command/research/economy,
            #    fog-of-war seat isolation, pause/resume, save, offline replay, live branch, and Python parity.
            scripted_checksums = {}
            for key in ("python", "rust"):
                room = Room(profiles, Store(Path(tmp) / f"scripted_{key}"), scripts,
                            backend=host if key == "rust" else None)
                room.command(dict(id=1, op="load", config=SCRIPTED))
                for i in range(2, 34):
                    room.command(dict(id=i, op="tick"))
                room.command(dict(id=35, op="play"))
                room.command(dict(id=36, op="pause"))
                room.command(dict(id=40, op="view", seat=1))
                seat_step = room.command(dict(id=41, op="tick"))
                self.assertEqual(seat_step["backend"]["scope"], "seat")
                self.assertTrue(seat_step["backend"]["statsRedacted"])
                self.assertNotIn("called", seat_step["backend"])
                self.assertNotIn("modules", seat_step["backend"])
                room.command(dict(id=42, op="view", seat=None))
                saved = room.command(dict(id=43, op="save"))
                replay_doc = json.loads(room.store.read(saved["saved"]).decode("utf-8"))
                scripted_checksums[key] = saved["frame"]["tick"], room.battle.world.checksum()
                if key == "rust":
                    called = set(saved["backend"]["called"])
                    self.assertTrue({"core", "command", "research", "economy", "ai"}.issubset(called), called)
                    self.assertEqual(set(replay_doc["summary"]["backend"]["called"]), called)
                    called_union.update(called)
                room.command(dict(id=44, op="branch", tick=saved["frame"]["tick"]))
                for i in range(45, 55):
                    room.command(dict(id=i, op="tick"))
                scripted_checksums[key + "_branch"] = room.battle.world.checksum()
            self.assertEqual(scripted_checksums["rust"], scripted_checksums["python"])
            self.assertEqual(scripted_checksums["rust_branch"], scripted_checksums["python_branch"])

            # 2) Combat Studio clip (BLASTS: skirmishers vs knights with verified shots/splash/damage):
            #    explicitly proves real attacks/damage occur and Rust 'combat' executes & completes work,
            #    alongside pause/resume, seat isolation, save, replay, live branch, and Python parity.
            combat_checksums = {}
            for key in ("python", "rust"):
                room = Room(profiles, Store(Path(tmp) / f"combat_{key}"), scripts,
                            backend=host if key == "rust" else None)
                room.command(dict(id=1, op="load", config=BLASTS))
                for i in range(2, 26):
                    room.command(dict(id=i, op="tick"))
                room.command(dict(id=30, op="play"))
                room.command(dict(id=31, op="pause"))
                self.assertGreater(room.battle.world.counts.get("fire", 0), 0)
                self.assertGreater(room.battle.world.counts.get("damage", 0), 0)
                room.command(dict(id=40, op="view", seat=1))
                seat_step = room.command(dict(id=41, op="tick"))
                self.assertEqual(seat_step["backend"]["scope"], "seat")
                self.assertTrue(seat_step["backend"]["statsRedacted"])
                self.assertNotIn("called", seat_step["backend"])
                self.assertNotIn("modules", seat_step["backend"])
                room.command(dict(id=42, op="view", seat=None))
                saved = room.command(dict(id=43, op="save"))
                replay_doc = json.loads(room.store.read(saved["saved"]).decode("utf-8"))
                combat_checksums[key] = saved["frame"]["tick"], room.battle.world.checksum()
                if key == "rust":
                    called = set(saved["backend"]["called"])
                    self.assertIn("combat", called)
                    self.assertGreater(saved["backend"]["modules"]["combat"]["callsTotal"], 0)
                    self.assertGreater(saved["backend"]["modules"]["combat"]["completedTotal"], 0)
                    self.assertIn("combat", replay_doc["summary"]["backend"]["called"])
                    called_union.update(called)
                room.command(dict(id=44, op="branch", tick=saved["frame"]["tick"]))
                for i in range(45, 55):
                    room.command(dict(id=i, op="tick"))
                combat_checksums[key + "_branch"] = room.battle.world.checksum()
            self.assertEqual(combat_checksums["rust"], combat_checksums["python"])
            self.assertEqual(combat_checksums["rust_branch"], combat_checksums["python_branch"])

            # Combined Studio Room clips genuinely exercise all six Rust modules end-to-end.
            self.assertEqual(called_union, set(MODULES))

    def test_real_library_reversed_configs_and_no_verify_ticks_final_state_parity(self):
        configs = bench.parse_configs("core,all,python", has_library=True)
        report = bench.benchmark(
            native_library=LIBRARY,
            configs=configs,
            scenes=("battle",),
            modes=("headless",),
            ticks=16,
            warmup=0,
            repeats=1,
            verify_ticks=False,
            measure_heap=False,
        )
        self.assertTrue(report["parity_ok"])
        self.assertEqual(report["parity_status"], "final_state_match")
        for r in report["runs"]:
            self.assertEqual(r["parity"]["status"], "final_state_match")
            self.assertTrue(r["parity"]["compared_against_python"])
            self.assertFalse(r["parity"]["verified_per_tick"])
            self.assertTrue(r["parity"]["verified_final_state"])
            if r["config"] != "python":
                self.assertIsNotNone(r["vs_python"])


if __name__ == "__main__":
    unittest.main()
