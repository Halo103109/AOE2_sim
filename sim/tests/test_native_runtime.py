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
from sim.tests.test_studio_branch import ARENA, MATCH, SCRIPTED, script as branch_script

LIBRARY = os.environ.get("SIM_NATIVE_LIBRARY") or os.environ.get("SIM_NATIVE_TEST_LIBRARY")
needs_library = unittest.skipUnless(LIBRARY, "set SIM_NATIVE_LIBRARY to a library built from sim/native")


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
                    # Cannot switch backend while a battle is loaded.
                    with self.assertRaisesRegex(ValueError, "不能切换后端"):
                        room.command(dict(id=11, op="backend", backend="python"))
                    # Step, switch views, pause, save — backend stays core+combat throughout.
                    room.command(dict(id=12, op="tick"))
                    room.command(dict(id=13, op="view", seat=1))
                    room.command(dict(id=14, op="tick"))
                    room.command(dict(id=15, op="view", seat=None))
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
            for field in ("world", "world_trace", "events", "orders", "events_total", "orders_total"):
                self.assertEqual(h["checksums"][field], s["checksums"][field], (scene, field))
                self.assertEqual(h["checksums"][field], sf["checksums"][field], (scene, field))
            self.assertIn("ui", s["timing"])
            self.assertIn("rendered_pictures_median", s["timing"]["ui"])
            self.assertIsNotNone(h["timing"]["python_heap_peak_bytes"])
            self.assertGreater(h["timing"]["ticks_per_s_wall"], 0)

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
        # 1) Real spawn ProcessPoolExecutor: parent's active 6-module scope never leaks into Python workers.
        jobs = [_arena_job("a1"), _match_job("m1")]
        with _mock_trusted_library(self.lib):
            outer = NativeScope.open(self.lib, MODULES)
            with outer.activate():
                self.assertEqual(active_modules(), MODULES)
                parallel = batch.run_batch(jobs, workers=2)
                self.assertEqual(active_modules(), MODULES)
        self.assertNotIn("native_modules", parallel["summary"])
        self.assertNotIn("native_calls", parallel["summary"])
        self.assertEqual(parallel["summary"]["counts"], {"ok": 2})

        # 2) Worker library mismatch & uncalled module mark native_modules incomplete (exit 3 with --verify).
        with _mock_trusted_library(self.lib):
            suite = self.tmp / "suite_inc.json"
            out_inc = self.tmp / "out_inc.json"
            suite.write_text(json.dumps(dict(schema="sim.batch.v1", jobs=jobs)), encoding="utf-8")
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

    def test_armies_and_diagnose_cli_native_options_and_path_redaction(self):
        cfg = self.tmp / "armies.json"
        out = self.tmp / "armies_out.json"
        cfg.write_text(json.dumps(dict(
            schema="sim.armies.v1",
            limit_s=4,
            interval=1,
            seats=[
                dict(id=1, team=1, roster="knight:2"),
                dict(id=2, team=2, roster="pikeman:2"),
            ],
        )), encoding="utf-8")
        with _mock_trusted_library(self.lib):
            with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                armies_cli.main([
                    str(cfg), "--seed", "3",
                    "--native-library", str(self.lib), "--native-modules", "core,combat",
                    "--output", str(out),
                ])
            raw = out.read_text(encoding="utf-8")
            self.assertNotIn(str(self.lib), raw)
            doc = json.loads(raw)
            self.assertEqual(doc["native"]["enabled"], ["core", "combat"])
            self.assertEqual(active_modules(), ())

        # Diagnose CLI rejects --native-modules without --native-library with exit 2.
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            code = studio_diagnose.main(["--list", "--native-modules", "core"])
        self.assertEqual(code, 2)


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
        jobs = [_arena_job(f"a{i}", seed=71 + i) for i in range(2)] + [_match_job(f"m{i}", seed=75 + i) for i in range(2)]
        res = batch.run_batch(jobs, workers=2, native_library=LIBRARY, native_modules="all")
        ref = Context().run(batch.run_batch, jobs, workers=1)
        self.assertTrue(batch.compare(ref, res)["all_match"])
        nm = res["summary"]["native_modules"]
        self.assertEqual(nm["library"]["sourceStatus"], "matched")
        self.assertEqual(len(nm["workers"]), 2)
        self.assertIn("core", nm["called"])
        self.assertIn("command", nm["called"])
        self.assertIn("economy", nm["called"])

    def test_real_studio_room_short_clip_branch_and_python_parity(self):
        with standin.pinned(), TemporaryDirectory() as tmp:
            profiles, scripts = standin.profiles(), {"p": branch_script()}
            host = NativeHost.configure(LIBRARY, modules="all", presets=["core", "core+combat", "all"])
            rooms = {
                "python": Room(profiles, Store(Path(tmp) / "py"), scripts),
                "rust": Room(profiles, Store(Path(tmp) / "rs"), scripts, backend=host),
            }
            checksums = {}
            for key, room in rooms.items():
                room.command(dict(id=1, op="load", config=SCRIPTED))
                for i in range(2, 34):
                    room.command(dict(id=i, op="tick"))
                room.command(dict(id=40, op="view", seat=1))
                room.command(dict(id=41, op="tick"))
                room.command(dict(id=42, op="view", seat=None))
                saved = room.command(dict(id=43, op="save"))
                checksums[key] = saved["frame"]["tick"], room.battle.world.checksum()
                if key == "rust":
                    self.assertEqual(set(saved["backend"]["called"]), set(MODULES))
                branched = room.command(dict(id=44, op="branch", tick=saved["frame"]["tick"]))
                for i in range(45, 55):
                    room.command(dict(id=i, op="tick"))
                checksums[key + "_branch"] = room.battle.world.checksum()
            self.assertEqual(checksums["rust"], checksums["python"])
            self.assertEqual(checksums["rust_branch"], checksums["python_branch"])


if __name__ == "__main__":
    unittest.main()
