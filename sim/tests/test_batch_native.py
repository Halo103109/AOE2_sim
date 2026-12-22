"""Tests for optional local C ABI v1 native kernel execution in sim.batch.

No native toolchain or external dynamic library is built or downloaded.
C ABI loading and kernel calls are mocked while exercising real Path/str
validation, ContextVar scoping/restoration, pickle boundaries, CLI --verify /
--output checks, and real Python spawn multiprocessing isolation.
"""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from contextlib import redirect_stderr, redirect_stdout
from contextvars import Context
from io import StringIO
import json
from multiprocessing import get_context
import os
from pathlib import Path
import pickle
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

import sim.batch as batch
from sim.batch import compare, main, run_batch
from sim.map import Grid
import sim.native as native
from sim.native import current, use_native
from sim.run import run as sim_run


def _fake_path(name: str = "libaoes_test.so") -> str:
    return os.path.abspath(name)


def _arena_job(name: str = "arena-1", **changes) -> dict:
    item = dict(
        id=name,
        mode="arena",
        config=dict(left="archer:2", right="militia:2", jitter=0.15, limit_s=8, hz=4),
        seed=73,
        reverse=False,
    )
    item.update(changes)
    return item


def _match_job(name: str = "match-1", **changes) -> dict:
    item = dict(
        id=name,
        mode="match",
        config=dict(teams=[1, 2], strategies=["rush", "balanced"],
                    terrain="open", limit_s=12, hz=2, interval=3),
        seed=75,
        reverse=False,
    )
    item.update(changes)
    return item


def _scenario_job(name: str = "scen-1", **changes) -> dict:
    item = dict(
        id=name,
        mode="scenario",
        config=dict(
            schema="sim.scenario.v1",
            map=dict(width=16, height=12),
            slots=[dict(id=1), dict(id=2)],
            limit_s=4,
            units=[
                dict(label="a", owner=1, kind="knight", pos=[3, 6]),
                dict(label="b", owner=2, kind="villager", pos=[6, 6]),
            ],
            orders=[dict(owner=1, actor="a", verb="attack", target="b")],
        ),
        seed=79,
    )
    item.update(changes)
    return item


class _UnpickleableFakeLib:
    """Fake ctypes.CDLL with C ABI v1 symbols that refuses pickling."""

    def __init__(self, *, version=1, missing=()):
        self._version = version
        if "aoes_version" not in missing:
            self.aoes_version = MagicMock(side_effect=lambda: self._version)
        if "aoes_visible" not in missing:
            self.aoes_visible = MagicMock(side_effect=self._visible)
        if "aoes_straight" not in missing:
            self.aoes_straight = MagicMock(side_effect=self._straight)
        if "aoes_route" not in missing:
            self.aoes_route = MagicMock(side_effect=self._route)
        if "aoes_advance" not in missing:
            self.aoes_advance = MagicMock(side_effect=self._advance)

    def __reduce__(self):
        raise TypeError("native dynamic library handle cannot be pickled")

    @staticmethod
    def _visible(watches, nw, points, np, seats, out, no):
        for i in range(no):
            out[i] = 1
        return 1

    @staticmethod
    def _straight(mask, nc, width, height, x, y, tx, ty):
        return 1

    @staticmethod
    def _route(mask, nc, width, height, x, y, tx, ty, r, facing, out, no):
        out[0], out[1] = x, y
        out[2], out[3] = tx, ty
        return 2

    @staticmethod
    def _advance(ids, n, bodies, nb, hz, sidestep, land, nl, water, nw, width, height, out, no):
        for i in range(n):
            out[i * 5 + 0] = bodies[i * 9 + 0]
            out[i * 5 + 1] = bodies[i * 9 + 1]
            out[i * 5 + 2] = 0.0
            out[i * 5 + 3] = 0.0
            out[i * 5 + 4] = 0.0
        return 1


class _IsolatedWorkerPool:
    """Simulated multi-worker ProcessPoolExecutor that pickles payloads and isolates ContextVars."""

    def __init__(self, max_workers, mp_context=None, initializer=None, initargs=()):
        self.max_workers = max_workers
        self.mp_context = mp_context
        self.initializer = initializer
        self.initargs = initargs
        self.seen_initargs = None

    def __enter__(self):
        # Enforce the same spawn pickle boundary as real ProcessPoolExecutor.
        self.seen_initargs = pickle.loads(pickle.dumps(self.initargs))
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def map(self, fn, iterable, chunksize=1):
        items = [pickle.loads(pickle.dumps(item)) for item in iterable]
        worker_count = min(self.max_workers, max(1, len(items)))
        buckets = [[] for _ in range(worker_count)]
        for idx, item in enumerate(items):
            buckets[idx % worker_count].append((idx, item))

        outputs = [None] * len(items)
        for bucket in buckets:
            ctx = Context()
            try:
                if self.initializer is not None:
                    args = pickle.loads(pickle.dumps(self.seen_initargs))
                    ctx.run(self.initializer, *args)
                for idx, item in bucket:
                    res = ctx.run(fn, item)
                    outputs[idx] = pickle.loads(pickle.dumps(res))
            finally:
                ctx.run(batch._close_worker_native)
        return iter(outputs)


def _init_worker_missing_native(sources, native_path):
    with patch("sim.native.ctypes.CDLL", side_effect=FileNotFoundError(native_path)):
        batch._init_worker(sources, native_path)


def _exercise_all_native_ops(api):
    grid = Grid.plain(8, 8)
    api.visible([0.0, 1.0, 1.0, 4.0], [2.0, 1.0], 1)
    api.straight(grid, (1.5, 1.5), (4.5, 1.5), "land")
    api.route(grid, (1.5, 1.5), (4.5, 1.5), "land", 0.25)
    api.advance(grid, [1], [1.5, 1.5, 2.0, 1.5, 0.25, 1.0, 1.0, 1.0, 0.0], 4, True)


class _BatchNativeTestCase(unittest.TestCase):
    def setUp(self):
        super().setUp()
        for module in ("sim.map", "sim.combat", "sim.world"):
            self.enterContext(patch(f"{module}.accelerator", return_value=None, create=True))


class BatchNativeCompatibilityTests(_BatchNativeTestCase):
    def test_default_omitted_keeps_exact_format_and_ignores_env(self):
        jobs = [_arena_job(), _match_job()]
        env = {
            "AOE_NATIVE_LIBRARY": _fake_path("env.so"),
            "SIM_NATIVE_LIBRARY": _fake_path("env2.so"),
        }
        with patch.object(os, "environ", {**os.environ, **env}), patch("sim.native.ctypes.CDLL") as cdll:
            serial = run_batch(jobs)
            parallel = run_batch(jobs, workers=2)
        cdll.assert_not_called()
        self.assertNotIn("native_calls", serial["summary"])
        self.assertNotIn("native_calls", parallel["summary"])
        self.assertTrue(compare(serial, parallel)["all_match"])
        self.assertIsNone(current())

    def test_job_json_and_suite_json_cannot_specify_native_library(self):
        fake = _fake_path("from_json.so")
        with patch("sim.native.ctypes.CDLL") as cdll:
            res = run_batch([_arena_job("bad", native_library=fake), _arena_job("ok")])
        cdll.assert_not_called()
        self.assertEqual(res["summary"]["counts"], {"unsupported": 1, "ok": 1})
        self.assertIn("native_library", res["rows"][0]["error"])

        with TemporaryDirectory() as folder, redirect_stderr(StringIO()), redirect_stdout(StringIO()):
            suite = Path(folder) / "suite.json"
            suite.write_text(
                json.dumps(dict(schema="sim.batch.v1", native_library=fake, jobs=[_arena_job()])),
                encoding="utf8",
            )
            with patch("sim.native.ctypes.CDLL") as cdll:
                with self.assertRaises(SystemExit) as exited:
                    main([str(suite)])
            self.assertEqual(exited.exception.code, 2)
            cdll.assert_not_called()

    def test_scenario_and_config_cannot_specify_native_library(self):
        fake = _fake_path("from_cfg.so")
        scen = _scenario_job("bad-scen")
        scen["config"] = dict(scen["config"], native_library=fake)
        arena = _arena_job("bad-arena")
        arena["config"] = dict(arena["config"], native_library=fake)
        match = _match_job("bad-match")
        match["config"] = dict(match["config"], native_library=fake)
        with patch("sim.native.ctypes.CDLL") as cdll:
            res = run_batch([scen, arena, match])
        cdll.assert_not_called()
        self.assertEqual(res["summary"]["counts"], {"unsupported": 3})


class BatchNativeSingleProcessTests(_BatchNativeTestCase):
    def test_workers_one_loads_once_restores_outer_context_and_counts_calls(self):
        outer_path = _fake_path("outer.so")
        inner_path = _fake_path("inner.so")
        seen_apis = []

        def fake_run(world, controllers, **kwargs):
            api = current()
            self.assertIsNotNone(api)
            seen_apis.append(api)
            _exercise_all_native_ops(api)
            return sim_run(world, controllers, **kwargs)

        with patch("sim.native.ctypes.CDLL", side_effect=lambda p: _UnpickleableFakeLib()) as cdll:
            with use_native(outer_path) as outer_api:
                self.assertEqual(cdll.call_count, 1)
                with patch("sim.batch.run", side_effect=fake_run):
                    jobs = [_arena_job("a1"), _match_job("m1"), _scenario_job("s1")]
                    report = run_batch(jobs, workers=1, native_library=Path(inner_path))
                # Outer context restored after run_batch finishes.
                self.assertIs(current(), outer_api)
                self.assertEqual(outer_api.calls, {"visible": 0, "straight": 0, "route": 0, "advance": 0})
            self.assertIsNone(current())

        # Loaded once for outer + once for inner across all 3 jobs.
        self.assertEqual(cdll.call_count, 2)
        self.assertEqual(len(seen_apis), 3)
        self.assertIs(seen_apis[0], seen_apis[1])
        self.assertIs(seen_apis[1], seen_apis[2])
        self.assertEqual(seen_apis[0].path, inner_path)
        self.assertEqual(
            report["summary"]["native_calls"],
            {"visible": 3, "straight": 3, "route": 3, "advance": 3},
        )
        # Comparing against pure Python matches completely despite native_calls in summary.
        pure = run_batch([_arena_job("a1"), _match_job("m1"), _scenario_job("s1")], workers=1)
        self.assertNotIn("native_calls", pure["summary"])
        self.assertTrue(compare(pure, report)["all_match"])

    def test_workers_one_restores_outer_context_on_load_error_and_isolates_job_errors(self):
        outer_path = _fake_path("outer.so")
        inner_path = _fake_path("inner.so")
        bad_path = _fake_path("bad_abi.so")

        def cdll_factory(path):
            if path == bad_path:
                return _UnpickleableFakeLib(version=2)
            return _UnpickleableFakeLib(version=1)

        with patch("sim.native.ctypes.CDLL", side_effect=cdll_factory):
            with use_native(outer_path) as outer_api:
                with self.assertRaises(RuntimeError):
                    run_batch([_arena_job()], workers=1, native_library=bad_path)
                self.assertIs(current(), outer_api)

                # Job 1 makes native calls, pollutes ContextVar without reset, and fails;
                # Job 2 must still see the intact batch native API and succeed cleanly.
                step = 0
                seen = []

                def failing_first(world, controllers, **kwargs):
                    nonlocal step
                    step += 1
                    api = current()
                    seen.append(api)
                    _exercise_all_native_ops(api)
                    if step == 1:
                        # Leak a nested context token inside this job's Context copy.
                        native._CURRENT.set(None)
                        raise RuntimeError("simulated kernel failure")
                    return sim_run(world, controllers, **kwargs)

                with patch("sim.batch.run", side_effect=failing_first):
                    out = run_batch([_arena_job("j1"), _arena_job("j2")], workers=1, native_library=inner_path)
                self.assertIs(current(), outer_api)

        self.assertEqual(out["summary"]["counts"], {"error": 1, "ok": 1})
        self.assertIn("simulated kernel failure", out["rows"][0]["error"])
        self.assertEqual(out["rows"][1]["status"], "ok")
        self.assertEqual(len(seen), 2)
        self.assertIsNotNone(seen[0])
        self.assertIs(seen[0], seen[1])
        self.assertEqual(
            out["summary"]["native_calls"],
            {"visible": 2, "straight": 2, "route": 2, "advance": 2},
        )


class BatchNativeMultiprocessTests(_BatchNativeTestCase):
    def test_workers_gt_one_preflights_pickles_path_only_loads_once_per_worker_and_aggregates(self):
        outer_path = _fake_path("outer.so")
        inner_path = _fake_path("worker_lib.so")
        created_pools = []

        def pool_factory(*args, **kwargs):
            pool = _IsolatedWorkerPool(*args, **kwargs)
            created_pools.append(pool)
            return pool

        def fake_run(world, controllers, **kwargs):
            api = current()
            self.assertIsNotNone(api)
            self.assertEqual(api.path, inner_path)
            _exercise_all_native_ops(api)
            return sim_run(world, controllers, **kwargs)

        jobs = [_arena_job(f"a{i}", seed=70 + i) for i in range(4)] + [_match_job("m0"), _scenario_job("s0")]

        with patch("sim.native.ctypes.CDLL", side_effect=lambda p: _UnpickleableFakeLib()) as cdll:
            with use_native(outer_path) as outer_api:
                with patch("sim.batch.ProcessPoolExecutor", side_effect=pool_factory), \
                     patch("sim.batch.run", side_effect=fake_run):
                    report = run_batch(jobs, workers=2, native_library=Path(inner_path))
                # Parent's outer context untouched by preflight or pool run.
                self.assertIs(current(), outer_api)
            self.assertIsNone(current())

        # CDLL load count: 1 outer + 1 parent preflight + 2 worker initializations = 4 (NOT 6 per job!).
        self.assertEqual(cdll.call_count, 4)
        self.assertEqual(len(created_pools), 1)
        init_sources, init_native_path = created_pools[0].seen_initargs
        self.assertIsInstance(init_sources, dict)
        self.assertEqual(init_native_path, inner_path)
        self.assertIs(type(init_native_path), str)
        self.assertEqual(report["summary"]["counts"], {"ok": len(jobs)})
        self.assertEqual(
            report["summary"]["native_calls"],
            {"visible": 6, "straight": 6, "route": 6, "advance": 6},
        )

        # Pure Python reference matches every row identically.
        pure = run_batch(jobs, workers=1)
        self.assertTrue(compare(pure, report)["all_match"])

    def test_workers_gt_one_isolates_job_errors_and_recovers_after_failed_batch(self):
        inner_path = _fake_path("worker_err.so")
        seen_by_job = {}

        def failing_second(world, controllers, **kwargs):
            api = current()
            self.assertIsNotNone(api)
            _exercise_all_native_ops(api)
            # Fail deterministically on seed 71 (j1) and pollute ContextVar copy.
            if world.seed == 71:
                seen_by_job["j1"] = api.path
                native._CURRENT.set(None)
                raise RuntimeError("worker job failure")
            seen_by_job[world.seed] = api.path
            return sim_run(world, controllers, **kwargs)

        jobs = [
            _arena_job("j0", seed=70),
            _arena_job("j1", seed=71),
            _arena_job("j2", seed=72),
            _arena_job("j3", seed=73),
        ]
        with patch("sim.native.ctypes.CDLL", side_effect=lambda p: _UnpickleableFakeLib()), \
             patch("sim.batch.ProcessPoolExecutor", side_effect=_IsolatedWorkerPool), \
             patch("sim.batch.run", side_effect=failing_second):
            out = run_batch(jobs, workers=2, native_library=inner_path)

        self.assertEqual(out["summary"]["counts"], {"ok": 3, "error": 1})
        self.assertEqual(out["rows"][1]["status"], "error")
        self.assertEqual(out["rows"][3]["status"], "ok")
        self.assertEqual(
            out["summary"]["native_calls"],
            {"visible": 4, "straight": 4, "route": 4, "advance": 4},
        )
        self.assertEqual(seen_by_job, {"j1": inner_path, 70: inner_path, 72: inner_path, 73: inner_path})

        # A failed native batch must not leave error state for a subsequent batch.
        with patch("sim.native.ctypes.CDLL") as cdll:
            with self.assertRaises(ValueError):
                run_batch([_arena_job()], workers=2, native_library="relative.so")
            cdll.assert_not_called()
        self.assertIsNone(current())
        clean = run_batch([_arena_job()], workers=1)
        self.assertEqual(clean["summary"]["counts"], {"ok": 1})
        self.assertNotIn("native_calls", clean["summary"])

    def test_invalid_library_fails_early_in_parent_without_spawning_workers(self):
        jobs = [_arena_job()]
        # Join verbatim: os.path.abspath truncates at NUL on some Windows Pythons (e.g. 3.11.2).
        nul_path = os.path.join(os.getcwd(), "bad\x00.so")
        self.assertIn("\x00", nul_path)
        for bad in ("", "libaoes.so", "./libaoes.so", "//server/share/lib.so", "\\\\server\\share\\lib.dll",
                    nul_path):
            with patch("sim.native.ctypes.CDLL") as cdll, \
                 patch("sim.batch.ProcessPoolExecutor") as pool_cls:
                with self.assertRaises(ValueError):
                    run_batch(jobs, workers=2, native_library=bad)
                cdll.assert_not_called()
                pool_cls.assert_not_called()

        for bad_type in (b"/abs/libaoes.so", 123, False):
            with patch("sim.native.ctypes.CDLL") as cdll, \
                 patch("sim.batch.ProcessPoolExecutor") as pool_cls:
                with self.assertRaises(TypeError):
                    run_batch(jobs, workers=2, native_library=bad_type)
                cdll.assert_not_called()
                pool_cls.assert_not_called()

        # Loader failures (missing file or bad image) fail in parent before spawning workers,
        # without invoking the real OS library loader on invalid files.
        for path_arg, error in (
            (Path(_fake_path("does_not_exist.so")), FileNotFoundError("no such library")),
            (_fake_path("bad_image.dll"), OSError("bad image")),
        ):
            expected_path = os.fspath(path_arg)
            self.assertTrue(os.path.isabs(expected_path))
            with patch("sim.native.ctypes.CDLL", side_effect=error) as cdll, \
                 patch("sim.batch.ProcessPoolExecutor") as pool_cls:
                with self.assertRaises(type(error)) as raised:
                    run_batch(jobs, workers=2, native_library=path_arg)
                self.assertIs(raised.exception, error)
                cdll.assert_called_once_with(expected_path)
                pool_cls.assert_not_called()

        # Wrong ABI version and missing symbol fail in parent before spawning workers.
        with patch("sim.native.ctypes.CDLL", return_value=_UnpickleableFakeLib(version=99)), \
             patch("sim.batch.ProcessPoolExecutor") as pool_cls:
            with self.assertRaises(RuntimeError):
                run_batch(jobs, workers=2, native_library=_fake_path("v99.so"))
            pool_cls.assert_not_called()

        with patch("sim.native.ctypes.CDLL", return_value=_UnpickleableFakeLib(missing=("aoes_route",))), \
             patch("sim.batch.ProcessPoolExecutor") as pool_cls:
            with self.assertRaises(AttributeError):
                run_batch(jobs, workers=2, native_library=_fake_path("missing_sym.so"))
            pool_cls.assert_not_called()

    def test_real_spawn_workers_do_not_inherit_parent_context_and_abort_on_init_failure(self):
        # 1) Real spawn isolation: parent ContextVar is NOT inherited by child workers.
        jobs = [_arena_job("a1"), _match_job("m1")]
        with patch("sim.native.ctypes.CDLL", side_effect=lambda p: _UnpickleableFakeLib()):
            with use_native(_fake_path("parent_only.so")) as parent_api:
                parallel = run_batch(jobs, workers=2)
                self.assertIs(current(), parent_api)
                self.assertEqual(parent_api.calls, {"visible": 0, "straight": 0, "route": 0, "advance": 0})
            self.assertIsNone(current())

        self.assertNotIn("native_calls", parallel["summary"])
        self.assertEqual(parallel["summary"]["counts"], {"ok": 2})

        # 2) Real spawn worker initializer failure aborts promptly via BrokenProcessPool,
        # never looping, invoking the real OS loader, or silently falling back to pure Python.
        missing = _fake_path("vanished.so")
        sources = batch._profiles(None, {})
        with self.assertRaises(BrokenProcessPool):
            with ProcessPoolExecutor(
                max_workers=2,
                mp_context=get_context("spawn"),
                initializer=_init_worker_missing_native,
                initargs=(sources, missing),
            ) as pool:
                list(pool.map(batch._worker, jobs, chunksize=1))


class BatchNativeCliTests(_BatchNativeTestCase):
    def test_cli_verify_keeps_python_reference_independent_and_omits_path_from_output(self):
        outer_path = _fake_path("outer_cli.so")
        candidate_path = _fake_path("candidate_cli.so")
        contexts_seen = []

        def fake_run(world, controllers, **kwargs):
            api = current()
            contexts_seen.append(None if api is None else api.path)
            if api is not None:
                _exercise_all_native_ops(api)
            return sim_run(world, controllers, **kwargs)

        with TemporaryDirectory() as folder:
            suite = Path(folder) / "suite.json"
            target = Path(folder) / "out.json"
            suite.write_text(
                json.dumps(dict(schema="sim.batch.v1", jobs=[_arena_job("a1"), _match_job("m1")])),
                encoding="utf8",
            )
            stdout = StringIO()
            stderr = StringIO()
            with patch("sim.native.ctypes.CDLL", side_effect=lambda p: _UnpickleableFakeLib()), \
                 patch("sim.batch.run", side_effect=fake_run), \
                 redirect_stdout(stdout), redirect_stderr(stderr):
                with use_native(outer_path) as outer_api:
                    main([str(suite), "--workers", "1", "--verify",
                          "--native-library", candidate_path, "--output", str(target)])
                    self.assertIs(current(), outer_api)

            saved_text = target.read_text(encoding="utf8")
            stdout_text = stdout.getvalue()
            # Never leak local native library path into output archives or printed summaries.
            self.assertNotIn(candidate_path, saved_text)
            self.assertNotIn(outer_path, saved_text)
            self.assertNotIn(candidate_path, stdout_text)

            saved = json.loads(saved_text)
            self.assertEqual(saved["summary"]["native_calls"],
                             {"visible": 2, "straight": 2, "route": 2, "advance": 2})
            self.assertNotIn("native_calls", saved["reference"])
            self.assertTrue(saved["comparison"]["all_match"])
            # Candidate ran with candidate_path; serial Python reference ran with None.
            self.assertEqual(contexts_seen, [candidate_path, candidate_path, None, None])

            # Explicit --output refuses to overwrite an existing file.
            before_bytes = target.read_bytes()
            with patch("sim.native.ctypes.CDLL") as cdll, \
                 redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                with self.assertRaises(SystemExit) as exists:
                    main([str(suite), "--native-library", candidate_path, "--output", str(target)])
            self.assertEqual(exists.exception.code, 2)
            cdll.assert_not_called()
            self.assertEqual(target.read_bytes(), before_bytes)

            # --verify with --workers 2 also keeps serial reference pure Python.
            target2 = Path(folder) / "out2.json"
            contexts_seen.clear()
            stdout2 = StringIO()
            with patch("sim.native.ctypes.CDLL", side_effect=lambda p: _UnpickleableFakeLib()), \
                 patch("sim.batch.ProcessPoolExecutor", side_effect=_IsolatedWorkerPool), \
                 patch("sim.batch.run", side_effect=fake_run), \
                 redirect_stdout(stdout2), redirect_stderr(StringIO()):
                main([str(suite), "--workers", "2", "--verify",
                      "--native-library", candidate_path, "--output", str(target2)])
            saved2_text = target2.read_text(encoding="utf8")
            self.assertNotIn(candidate_path, saved2_text)
            saved2 = json.loads(saved2_text)
            self.assertEqual(saved2["summary"]["workers"], 2)
            self.assertEqual(saved2["summary"]["native_calls"],
                             {"visible": 2, "straight": 2, "route": 2, "advance": 2})
            self.assertEqual(saved2["reference"]["workers"], 1)
            self.assertNotIn("native_calls", saved2["reference"])
            self.assertTrue(saved2["comparison"]["all_match"])
            self.assertEqual(contexts_seen, [candidate_path, candidate_path, None, None])

    def test_cli_verify_fails_early_on_invalid_library_and_does_not_create_output(self):
        with TemporaryDirectory() as folder:
            suite = Path(folder) / "suite.json"
            target = Path(folder) / "should_not_exist.json"
            missing = _fake_path("missing.so")
            suite.write_text(
                json.dumps(dict(schema="sim.batch.v1", jobs=[_arena_job()])),
                encoding="utf8",
            )
            stderr = StringIO()
            with patch("sim.native.ctypes.CDLL", side_effect=FileNotFoundError(missing)) as cdll, \
                 patch("sim.batch.ProcessPoolExecutor") as pool_cls, \
                 patch("sim.batch.run") as run_mock, \
                 redirect_stdout(StringIO()), redirect_stderr(stderr):
                with self.assertRaises(SystemExit) as exited:
                    main([str(suite), "--workers", "2", "--verify",
                          "--native-library", missing, "--output", str(target)])
            self.assertEqual(exited.exception.code, 2)
            cdll.assert_called_once_with(missing)
            pool_cls.assert_not_called()
            run_mock.assert_not_called()
            self.assertFalse(target.exists())
            self.assertTrue(stderr.getvalue().strip())

            # Bad ABI version also exits cleanly with code 2.
            stderr2 = StringIO()
            with patch("sim.native.ctypes.CDLL", return_value=_UnpickleableFakeLib(version=3)), \
                 patch("sim.batch.run") as run_mock, \
                 redirect_stdout(StringIO()), redirect_stderr(stderr2):
                with self.assertRaises(SystemExit) as exited2:
                    main([str(suite), "--verify", "--native-library", _fake_path("v3.so"),
                          "--output", str(target)])
            self.assertEqual(exited2.exception.code, 2)
            run_mock.assert_not_called()
            self.assertFalse(target.exists())
            self.assertIn("ABI version", stderr2.getvalue())


if __name__ == "__main__":
    unittest.main()
