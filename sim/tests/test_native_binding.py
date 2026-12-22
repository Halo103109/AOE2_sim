"""Mock-based unit tests for sim.native C ABI v1 bindings and context management.

No external shared libraries are loaded or built. All C ABI entry points are
simulated with unittest.mock while exercising real ctypes pointer memory layout,
buffer lengths, counters, validation, caching, and context restoration.
"""
from __future__ import annotations

import array
import contextvars
from copy import deepcopy
import ctypes
import gc
import importlib.util
import math
import os
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch
import weakref

from sim import Slot, World
from sim.map import Grid
import sim.native as native
from sim.native import ABI_VERSION, current, use_native
from sim.rules import Rules


def _fake_path(name: str = "libaoes_test.so") -> str:
    return os.path.abspath(name)


def _read_u8(ptr, count: int) -> list[int]:
    return [ptr[i] for i in range(count)]


def _read_f64(ptr, count: int) -> list[float]:
    return [ptr[i] for i in range(count)]


def _read_u64(ptr, count: int) -> list[int]:
    return [ptr[i] for i in range(count)]


def _make_fake_lib(*, version=1, visible=None, straight=None, route=None, advance=None):
    lib = MagicMock(name="fake_cdll")
    lib.aoes_version = MagicMock(side_effect=lambda: version)
    lib.aoes_visible = MagicMock(side_effect=visible or _default_visible)
    lib.aoes_straight = MagicMock(side_effect=straight or _default_straight)
    lib.aoes_route = MagicMock(side_effect=route or _default_route)
    lib.aoes_advance = MagicMock(side_effect=advance or _default_advance)
    return lib


def _default_visible(watches, nw, points, np, seats, out, no):
    assert nw % 4 == 0 and np % 2 == 0
    n_pts = np // 2
    assert no == seats * n_pts
    w = _read_f64(watches, nw)
    p = _read_f64(points, np)
    for i in range(no):
        out[i] = 0
    for wi in range(0, nw, 4):
        seat = int(w[wi])
        wx, wy, rad = w[wi + 1], w[wi + 2], w[wi + 3]
        if seat < 0 or seat >= seats or rad < 0:
            return -1
        r2 = rad * rad
        base = seat * n_pts
        for pi in range(n_pts):
            dx = p[pi * 2] - wx
            dy = p[pi * 2 + 1] - wy
            if dx * dx + dy * dy <= r2:
                out[base + pi] = 1
    return 1


def _default_straight(mask, nc, width, height, x, y, tx, ty):
    assert nc == width * height
    if not (0.0 <= x < width and 0.0 <= y < height and 0.0 <= tx < width and 0.0 <= ty < height):
        return 0
    sx, sy = math.floor(x), math.floor(y)
    ex, ey = math.floor(tx), math.floor(ty)
    return 1 if (mask[sy * width + sx] and mask[ey * width + ex]) else 0


def _default_route(mask, nc, width, height, x, y, tx, ty, r, facing, out, no):
    assert nc == width * height
    assert no == 2 * (width * height + 1)
    assert facing in (-1, 1)
    if r < 0:
        return -1
    # Write a 2-point synthetic route encoding start cell center and target.
    out[0] = math.floor(x) + 0.5
    out[1] = math.floor(y) + 0.5
    out[2] = tx
    out[3] = ty
    return 2


def _default_advance(ids, n, bodies, nb, hz, sidestep, land, nl, water, nw, width, height, out, no):
    assert nb == n * 9
    assert no == n * 5
    assert nl == width * height and nw == width * height
    assert hz >= 1 and sidestep in (0, 1)
    u_ids = _read_u64(ids, n)
    b = _read_f64(bodies, nb)
    for i in range(n):
        row = b[i * 9 : (i + 1) * 9]
        ox, oy, px, py, _rad, _spd, _facing, has_prop, med = row
        # Echo proposal if has_prop else origin; mark sidestep when enabled & blocked.
        tx, ty = (px, py) if has_prop else (ox, oy)
        mask = water if med == 1.0 else land
        inside = 0.0 <= tx < width and 0.0 <= ty < height
        passable = inside and bool(mask[math.floor(ty) * width + math.floor(tx)])
        stepped = 1.0 if (sidestep and has_prop and not passable) else 0.0
        base = i * 5
        out[base + 0] = tx if passable else ox
        out[base + 1] = ty if passable else oy
        out[base + 2] = stepped
        out[base + 3] = tx if stepped else float(u_ids[i] & 0xFF)
        out[base + 4] = ty if stepped else 0.0
    return 1


class NativeContextTests(unittest.TestCase):
    def test_default_none_and_no_env_or_discovery(self):
        self.assertIsNone(current())
        with patch.object(os, "environ", {**os.environ, "AOES_NATIVE": _fake_path(), "SIM_NATIVE": _fake_path()}):
            self.assertIsNone(current())

    def test_import_has_no_side_effects(self):
        spec = importlib.util.spec_from_file_location("_sim_native_fresh", native.__file__)
        mod = importlib.util.module_from_spec(spec)
        with patch("ctypes.CDLL") as cdll, patch.object(os, "environ", side_effect=AssertionError("env touched")):
            spec.loader.exec_module(mod)
        cdll.assert_not_called()
        self.assertIsNone(mod.current())

    def test_path_validation_rejects_relative_bare_unc_and_invalid(self):
        # Join verbatim: os.path.abspath truncates at NUL on some Windows Pythons (e.g. 3.11.2).
        nul_path = os.path.join(os.getcwd(), "bad\x00lib.so")
        self.assertIn("\x00", nul_path)
        bad_values = [
            "",
            "libaoes.so",
            "./libaoes.so",
            "../libaoes.so",
            "build/aoes.dll",
            "~/libaoes.so",
            "//server/share/libaoes.so",
            "\\\\server\\share\\aoes.dll",
            nul_path,
        ]
        with patch("ctypes.CDLL") as cdll:
            for bad in bad_values:
                with self.subTest(path=bad):
                    with self.assertRaises(ValueError):
                        with use_native(bad):
                            pass
            for bad_type in (None, 123, b"/abs/libaoes.so"):
                with self.subTest(path=bad_type):
                    with self.assertRaises(TypeError):
                        with use_native(bad_type):
                            pass
            cdll.assert_not_called()
            self.assertIsNone(current())

    def test_load_signatures_version_check_and_pathlike(self):
        lib = _make_fake_lib()
        path = Path(_fake_path("aoes_v1.so"))
        with patch("ctypes.CDLL", return_value=lib) as cdll:
            with use_native(path) as api:
                self.assertIs(current(), api)
                self.assertEqual(api.path, str(path))
                cdll.assert_called_once_with(str(path))
                lib.aoes_version.assert_called_once_with()

                self.assertEqual(lib.aoes_version.argtypes, ())
                self.assertIs(lib.aoes_version.restype, ctypes.c_uint32)

                double_p = ctypes.POINTER(ctypes.c_double)
                u8_p = ctypes.POINTER(ctypes.c_uint8)
                u64_p = ctypes.POINTER(ctypes.c_uint64)

                self.assertEqual(
                    lib.aoes_visible.argtypes,
                    (double_p, ctypes.c_size_t, double_p, ctypes.c_size_t,
                     ctypes.c_size_t, u8_p, ctypes.c_size_t),
                )
                self.assertIs(lib.aoes_visible.restype, ctypes.c_int32)

                self.assertEqual(
                    lib.aoes_straight.argtypes,
                    (u8_p, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t,
                     ctypes.c_double, ctypes.c_double, ctypes.c_double, ctypes.c_double),
                )
                self.assertIs(lib.aoes_straight.restype, ctypes.c_int32)

                self.assertEqual(
                    lib.aoes_route.argtypes,
                    (u8_p, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t,
                     ctypes.c_double, ctypes.c_double, ctypes.c_double, ctypes.c_double,
                     ctypes.c_double, ctypes.c_int32, double_p, ctypes.c_size_t),
                )
                self.assertIs(lib.aoes_route.restype, ctypes.c_int32)

                self.assertEqual(
                    lib.aoes_advance.argtypes,
                    (u64_p, ctypes.c_size_t, double_p, ctypes.c_size_t,
                     ctypes.c_uint32, ctypes.c_uint8,
                     u8_p, ctypes.c_size_t, u8_p, ctypes.c_size_t,
                     ctypes.c_size_t, ctypes.c_size_t, double_p, ctypes.c_size_t),
                )
                self.assertIs(lib.aoes_advance.restype, ctypes.c_int32)
            self.assertIsNone(current())

    def test_version_mismatch_and_missing_symbol_abort_cleanly(self):
        for bad_version in (0, 2, ABI_VERSION + 1, True, None):
            lib = _make_fake_lib(version=bad_version)
            with patch("ctypes.CDLL", return_value=lib):
                with self.assertRaises(RuntimeError):
                    with use_native(_fake_path()):
                        pass
            self.assertIsNone(current())

        class MissingAdvance:
            aoes_version = MagicMock(return_value=1)
            aoes_visible = MagicMock()
            aoes_straight = MagicMock()
            aoes_route = MagicMock()

        with patch("ctypes.CDLL", return_value=MissingAdvance()):
            with self.assertRaises(AttributeError):
                with use_native(_fake_path()):
                    pass
        self.assertIsNone(current())

        with patch("ctypes.CDLL", side_effect=OSError("load failed")):
            with self.assertRaises(OSError):
                with use_native(_fake_path()):
                    pass
        self.assertIsNone(current())

    def test_nesting_exception_safety_and_contextvar_isolation(self):
        lib1 = _make_fake_lib()
        lib2 = _make_fake_lib()
        lib_bad = _make_fake_lib(version=99)

        with patch("ctypes.CDLL", side_effect=[lib1, lib2, lib_bad]):
            with use_native(_fake_path("one.so")) as api1:
                self.assertIs(current(), api1)

                # Inner normal nesting + inner exception
                with self.assertRaises(KeyError):
                    with use_native(_fake_path("two.so")) as api2:
                        self.assertIs(current(), api2)
                        self.assertIsNot(api1, api2)
                        raise KeyError("boom inside inner")
                self.assertIs(current(), api1)

                # Inner load/version failure preserves outer binding
                with self.assertRaises(RuntimeError):
                    with use_native(_fake_path("bad.so")):
                        pass
                self.assertIs(current(), api1)

                # Separate ContextVar copy sees current snapshot and isolates changes
                ctx = contextvars.copy_context()
                self.assertIs(ctx.run(current), api1)

            self.assertIsNone(current())

        # Exception in outer body restores None
        with patch("ctypes.CDLL", return_value=_make_fake_lib()):
            with self.assertRaises(ZeroDivisionError):
                with use_native(_fake_path("outer.so")) as api:
                    self.assertIs(current(), api)
                    raise ZeroDivisionError()
            self.assertIsNone(current())


class NativeABICallAndLayoutTests(unittest.TestCase):
    def test_visible_layout_iterables_empty_and_counts(self):
        captured = []

        def fake_visible(watches, nw, points, np, seats, out, no):
            captured.append((
                ctypes.cast(watches, ctypes.c_void_p).value,
                nw,
                ctypes.cast(points, ctypes.c_void_p).value,
                np,
                seats,
                ctypes.cast(out, ctypes.c_void_p).value,
                no,
                _read_f64(watches, nw),
                _read_f64(points, np),
            ))
            return _default_visible(watches, nw, points, np, seats, out, no)

        lib = _make_fake_lib(visible=fake_visible)
        with patch("ctypes.CDLL", return_value=lib):
            with use_native(_fake_path()) as api:
                # Generator inputs: seat 0 watches (1, 1) r=2; seat 1 watches (10, 10) r=1
                watches_gen = (v for v in (0, 1.0, 1.0, 2.0, 1, 10.0, 10.0, 1.0))
                points_gen = (v for v in (2.0, 1.0, 10.5, 10.0, -5.0, -5.0))
                res = api.visible(watches_gen, points_gen, 2)
                self.assertIsInstance(res, bytearray)
                # Seat-major: seat 0 sees pt0 only -> [1, 0, 0]; seat 1 sees pt1 only -> [0, 1, 0]
                self.assertEqual(res, bytearray([1, 0, 0, 0, 1, 0]))
                self.assertEqual(captured[-1][1], 8)
                self.assertEqual(captured[-1][3], 6)
                self.assertEqual(captured[-1][4], 2)
                self.assertEqual(captured[-1][6], 6)
                self.assertEqual(captured[-1][7], [0.0, 1.0, 1.0, 2.0, 1.0, 10.0, 10.0, 1.0])
                self.assertEqual(captured[-1][8], [2.0, 1.0, 10.5, 10.0, -5.0, -5.0])

                # array('d') zero-copy fast path
                w_arr = array.array("d", [0.0, 0.0, 0.0, 5.0])
                p_arr = array.array("d", [3.0, 4.0])
                res2 = api.visible(w_arr, p_arr, 1)
                self.assertEqual(res2, bytearray([1]))
                self.assertEqual(captured[-1][0], w_arr.buffer_info()[0])
                self.assertEqual(captured[-1][2], p_arr.buffer_info()[0])

                # Empty watchers / empty points / zero seats: pointers must stay non-null
                empty_w = api.visible([], [1.0, 2.0], 2)
                self.assertEqual(empty_w, bytearray([0, 0]))
                self.assertTrue(captured[-1][0])

                empty_p = api.visible([0, 0, 0, 3], [], 2)
                self.assertEqual(empty_p, bytearray())
                self.assertTrue(captured[-1][2])
                self.assertTrue(captured[-1][5])

                zero_seats = api.visible([], [1.0, 2.0], 0)
                self.assertEqual(zero_seats, bytearray())
                self.assertTrue(captured[-1][5])

                self.assertEqual(api.calls, {"visible": 5, "straight": 0, "route": 0, "advance": 0})

    def test_straight_mask_row_major_walkable_and_out_of_bounds(self):
        captured = []

        def fake_straight(mask, nc, width, height, x, y, tx, ty):
            captured.append((_read_u8(mask, nc), nc, width, height, x, y, tx, ty))
            return _default_straight(mask, nc, width, height, x, y, tx, ty)

        grid = Grid([
            ".#~",
            "..~",
        ])
        rules = Rules.load()
        grid.place((0.5, 1.5), rules.types["wall"], 101)
        grid.place((1.5, 1.5), rules.types["wall"], 102)
        grid.walkable.add(102)  # tile (1, 1) becomes open again

        lib = _make_fake_lib(straight=fake_straight)
        with patch("ctypes.CDLL", return_value=lib):
            with use_native(_fake_path()) as api:
                ok = api.straight(grid, (0.2, 0.2), (1.5, 1.5), "land")
                self.assertIs(ok, True)
                # Row-major land mask: row 0 = [1, 0, 0], row 1 = [0, 1, 0]
                self.assertEqual(captured[-1][0], [1, 0, 0, 0, 1, 0])
                self.assertEqual(captured[-1][1:4], (6, 3, 2))
                self.assertEqual(captured[-1][4:], (0.2, 0.2, 1.5, 1.5))

                # Water mask: row 0 = [0, 0, 1], row 1 = [0, 0, 1]
                water_ok = api.straight(grid, (2.5, 0.5), (2.5, 1.5), "water")
                self.assertIs(water_ok, True)
                self.assertEqual(captured[-1][0], [0, 0, 1, 0, 0, 1])

                # Out-of-bounds coordinates pass through cleanly to C and return False
                oob = api.straight(grid, (-1.0, 0.5), (5.0, 1.5), "land")
                self.assertIs(oob, False)
                self.assertEqual(captured[-1][4:], (-1.0, 0.5, 5.0, 1.5))

                self.assertEqual(api.calls["straight"], 3)

    def test_route_output_interleaving_facing_oob_and_empty(self):
        captured = []

        def fake_route(mask, nc, width, height, x, y, tx, ty, r, facing, out, no):
            captured.append((_read_u8(mask, nc), nc, width, height, x, y, tx, ty, r, facing, no))
            if tx < -100:
                return 0
            if tx > 100:
                # Fill maximum possible points: width * height + 1
                max_pts = width * height + 1
                for i in range(max_pts):
                    out[i * 2] = float(i)
                    out[i * 2 + 1] = float(i) + 0.25
                return max_pts
            return _default_route(mask, nc, width, height, x, y, tx, ty, r, facing, out, no)

        grid = Grid(["...", ".#."])
        lib = _make_fake_lib(route=fake_route)
        with patch("ctypes.CDLL", return_value=lib):
            with use_native(_fake_path()) as api:
                # Default facing=1 and out-of-bounds end target
                path = api.route(grid, (0.2, 0.3), (10.5, -2.5), "land", 1.5)
                self.assertEqual(path, [(0.5, 0.5), (10.5, -2.5)])
                self.assertTrue(all(type(pt) is tuple and len(pt) == 2 for pt in path))
                self.assertEqual(captured[-1][0], [1, 1, 1, 1, 0, 1])
                self.assertEqual(captured[-1][8:], (1.5, 1, 2 * (6 + 1)))

                # Explicit facing=-1
                path_neg = api.route(grid, [0, 0], [2, 1], "land", 0, facing=-1)
                self.assertEqual(path_neg, [(0.5, 0.5), (2.0, 1.0)])
                self.assertEqual(captured[-1][9], -1)

                # No path (rc == 0)
                self.assertEqual(api.route(grid, (0.5, 0.5), (-200.0, 0.5), "land", 0.0), [])

                # Max points capacity (width * height + 1)
                full = api.route(grid, (0.5, 0.5), (200.0, 0.5), "land", 0.0)
                self.assertEqual(len(full), 7)
                self.assertEqual(full[0], (0.0, 0.25))
                self.assertEqual(full[-1], (6.0, 6.25))

                self.assertEqual(api.calls["route"], 4)

    def test_route_start_outside_map_returns_empty_without_native_call(self):
        grid = Grid(["...", ".#."])
        lib = _make_fake_lib()
        with patch("ctypes.CDLL", return_value=lib):
            with use_native(_fake_path()) as api:
                # Each edge, including the exclusive upper bounds width and height.
                for start in [(-0.001, 0.5), (0.5, -1e-9), (3.0, 0.5), (0.5, 2.0),
                              (3.5, 2.5), (-5, -5), [1e300, 0.5]]:
                    with self.subTest(start=start):
                        path = api.route(grid, start, (1.5, 0.5), "land", 0.0)
                        self.assertEqual(path, [])
                        self.assertIs(type(path), list)
                lib.aoes_route.assert_not_called()
                self.assertEqual(api.calls["route"], 0)

                # Start and target both outside the map: still [], and no mask was built.
                self.assertEqual(api.route(grid, (9.5, 9.5), (10.5, 10.5), "land", 2.0, facing=-1), [])
                lib.aoes_route.assert_not_called()
                self.assertNotIn(grid, api._masks)

                # Argument errors are still raised before the bounds check.
                with self.assertRaises(ValueError):
                    api.route(grid, (-1.0, 0.5), (1.5, 0.5), "land", -0.1)
                with self.assertRaises(ValueError):
                    api.route(grid, (-1.0, 0.5), (1.5, 0.5), "land", 0.0, facing=0)
                with self.assertRaises(ValueError):
                    api.route(grid, (float("nan"), 0.5), (1.5, 0.5), "land", 0.0)

                # The closed lower and open upper edges stay inside and reach the library.
                for start in [(0.0, 0.0), (2.999, 1.999)]:
                    with self.subTest(start=start):
                        self.assertNotEqual(api.route(grid, start, (1.5, 0.5), "land", 0.0), [])
                self.assertEqual(lib.aoes_route.call_count, 2)
                self.assertEqual(api.calls["route"], 2)

    def test_route_buffer_grows_on_demand_and_remembers_size(self):
        need = {"points": 10}
        sizes = []

        def fake_route(mask, nc, width, height, x, y, tx, ty, r, facing, out, no):
            sizes.append(no)
            n = need["points"]
            if no < 2 * n:
                return -2
            for i in range(n):
                out[2 * i] = float(i)
                out[2 * i + 1] = float(i) + 0.5
            return n

        grid = Grid.plain(40, 40)  # up to 1601 points
        lib = _make_fake_lib(route=fake_route)
        with patch("ctypes.CDLL", return_value=lib):
            with use_native(_fake_path()) as api:
                # A short path fits the initial buffer: one call, no full-size allocation.
                path = api.route(grid, (0.5, 0.5), (9.5, 0.5), "land", 0.0)
                self.assertEqual(len(path), 10)
                self.assertEqual(sizes, [2 * 256])
                self.assertEqual(api.calls["route"], 1)

                # A longer path doubles the buffer until it fits; each try is a native call.
                sizes.clear()
                need["points"] = 700
                path = api.route(grid, (0.5, 0.5), (39.5, 39.5), "land", 0.0)
                self.assertEqual(sizes, [512, 1024, 2048])
                self.assertEqual(path, [(float(i), i + 0.5) for i in range(700)])
                self.assertEqual(api.calls["route"], 4)

                # The next call starts at the largest size seen, so it does not retry.
                sizes.clear()
                path = api.route(grid, (0.5, 0.5), (39.5, 39.5), "land", 0.0)
                self.assertEqual(len(path), 700)
                self.assertEqual(sizes, [1400])

                # Growth stops at width * height + 1 points.
                sizes.clear()
                need["points"] = 1601
                path = api.route(grid, (0.5, 0.5), (39.5, 39.5), "land", 0.0)
                self.assertEqual(len(path), 1601)
                self.assertEqual(sizes, [1400, 2800, 3202])

                # A smaller map caps the remembered size at its own maximum.
                sizes.clear()
                need["points"] = 5
                small = Grid.plain(4, 4)
                self.assertEqual(len(api.route(small, (0.5, 0.5), (3.5, 3.5), "land", 0.0)), 5)
                self.assertEqual(sizes, [2 * 17])

                # No path never retries.
                sizes.clear()
                lib.aoes_route.side_effect = lambda *a: (sizes.append(a[11]), 0)[1]
                self.assertEqual(api.route(grid, (0.5, 0.5), (39.5, 39.5), "land", 0.0), [])
                self.assertEqual(sizes, [3202])

    def test_route_minus_2_at_full_capacity_and_overlong_count_raise(self):
        sizes = []

        def always_short(mask, nc, width, height, x, y, tx, ty, r, facing, out, no):
            sizes.append(no)
            return -2

        grid = Grid.plain(30, 30)  # up to 901 points
        with patch("ctypes.CDLL", return_value=_make_fake_lib(route=always_short)):
            with use_native(_fake_path()) as api:
                with self.assertRaisesRegex(RuntimeError, "-2"):
                    api.route(grid, (0.5, 0.5), (29.5, 29.5), "land", 0.0)
                self.assertEqual(sizes, [512, 1024, 1802])
                self.assertEqual(api.calls["route"], 3)

        # A count larger than the buffer offered is rejected, and not remembered.
        with patch("ctypes.CDLL", return_value=_make_fake_lib(route=lambda *a: 257)):
            with use_native(_fake_path()) as api:
                with self.assertRaisesRegex(RuntimeError, "exceeding capacity 256"):
                    api.route(grid, (0.5, 0.5), (29.5, 29.5), "land", 0.0)
                self.assertEqual(api._route_hint, 0)

    def test_advance_layout_u64_oob_empty_and_return_type(self):
        captured = []

        def fake_advance(ids, n, bodies, nb, hz, sidestep, land, nl, water, nw, width, height, out, no):
            captured.append((
                _read_u64(ids, n),
                n,
                _read_f64(bodies, nb),
                nb,
                hz,
                sidestep,
                _read_u8(land, nl),
                _read_u8(water, nw),
                width,
                height,
                no,
                ctypes.cast(ids, ctypes.c_void_p).value,
                ctypes.cast(bodies, ctypes.c_void_p).value,
                ctypes.cast(out, ctypes.c_void_p).value,
            ))
            return _default_advance(ids, n, bodies, nb, hz, sidestep, land, nl, water, nw, width, height, out, no)

        grid = Grid([".~", ".~"])
        lib = _make_fake_lib(advance=fake_advance)
        high_u64 = (1 << 63) + 42
        unit_id_1 = (5 << 32) + 7

        with patch("ctypes.CDLL", return_value=lib):
            with use_native(_fake_path()) as api:
                ids_gen = (u for u in (unit_id_1, high_u64))
                bodies_gen = (
                    v for v in (
                        # Unit 1: land unit proposing out-of-bounds (-0.5, 0.5)
                        0.5, 0.5, -0.5, 0.5, 0.25, 1.2, 1.0, 1.0, 0.0,
                        # Unit 2: water unit proposing passable (1.5, 1.5)
                        1.5, 0.5, 1.5, 1.5, 0.5, 1.5, -1.0, 1.0, 1.0,
                    )
                )
                out = api.advance(grid, ids_gen, bodies_gen, 4, True)
                self.assertIsInstance(out, array.array)
                self.assertEqual(out.typecode, "d")
                self.assertEqual(len(out), 10)
                self.assertEqual(list(out), [
                    0.5, 0.5, 1.0, -0.5, 0.5,
                    1.5, 1.5, 0.0, float(high_u64 & 0xFF), 0.0,
                ])

                rec = captured[-1]
                self.assertEqual(rec[0], [unit_id_1, high_u64])
                self.assertEqual(rec[1], 2)
                self.assertEqual(rec[3], 18)
                self.assertEqual(rec[4], 4)
                self.assertEqual(rec[5], 1)
                self.assertEqual(rec[6], [1, 0, 1, 0])
                self.assertEqual(rec[7], [0, 1, 0, 1])
                self.assertEqual(rec[8:11], (2, 2, 10))

                # sidestep=False / 0 and array fast-path
                ids_arr = array.array("Q", [unit_id_1])
                bodies_arr = array.array("d", [0.5, 0.5, 0.5, 1.5, 0.25, 1.0, 1.0, 1.0, 0.0])
                out2 = api.advance(grid, ids_arr, bodies_arr, 2, 0)
                self.assertEqual(captured[-1][5], 0)
                self.assertEqual(captured[-1][11], ids_arr.buffer_info()[0])
                self.assertEqual(captured[-1][12], bodies_arr.buffer_info()[0])
                self.assertEqual(list(out2), [0.5, 1.5, 0.0, 7.0, 0.0])

                # Empty units (n == 0): non-null pointers, empty array('d')
                out_empty = api.advance(grid, [], [], 4, False)
                self.assertIsInstance(out_empty, array.array)
                self.assertEqual(out_empty.typecode, "d")
                self.assertEqual(len(out_empty), 0)
                self.assertTrue(captured[-1][11])
                self.assertTrue(captured[-1][12])
                self.assertTrue(captured[-1][13])

                self.assertEqual(api.calls["advance"], 3)

    def test_calls_dict_returns_copy(self):
        lib = _make_fake_lib()
        with patch("ctypes.CDLL", return_value=lib):
            with use_native(_fake_path()) as api:
                snap = api.calls
                self.assertEqual(snap, {"visible": 0, "straight": 0, "route": 0, "advance": 0})
                snap["visible"] = 999
                self.assertEqual(api.calls["visible"], 0)


class NativeErrorAndValidationTests(unittest.TestCase):
    def test_c_error_codes_minus_1_and_minus_2_raise_explicitly(self):
        grid = Grid.plain(4, 4)

        lib_m1 = _make_fake_lib(
            visible=lambda *a: -1,
            straight=lambda *a: -1,
            route=lambda *a: -1,
            advance=lambda *a: -1,
        )
        with patch("ctypes.CDLL", return_value=lib_m1):
            with use_native(_fake_path()) as api:
                with self.assertRaisesRegex(RuntimeError, "-1"):
                    api.visible([], [], 1)
                with self.assertRaisesRegex(RuntimeError, "-1"):
                    api.straight(grid, (0.5, 0.5), (1.5, 1.5), "land")
                with self.assertRaisesRegex(RuntimeError, "-1"):
                    api.route(grid, (0.5, 0.5), (1.5, 1.5), "land", 0.0)
                with self.assertRaisesRegex(RuntimeError, "-1"):
                    api.advance(grid, [], [], 4, True)
                self.assertEqual(api.calls, {"visible": 1, "straight": 1, "route": 1, "advance": 1})

        # -2 insufficient route output buffer must raise explicitly
        lib_m2 = _make_fake_lib(route=lambda *a: -2)
        with patch("ctypes.CDLL", return_value=lib_m2):
            with use_native(_fake_path()) as api:
                with self.assertRaisesRegex(RuntimeError, "-2"):
                    api.route(grid, (0.5, 0.5), (2.5, 2.5), "land", 0.0)
                self.assertEqual(api.calls["route"], 1)

        # Out-of-bounds positive route return count or bogus status code
        lib_overflow = _make_fake_lib(route=lambda *a: 100)
        with patch("ctypes.CDLL", return_value=lib_overflow):
            with use_native(_fake_path()) as api:
                with self.assertRaises(RuntimeError):
                    api.route(grid, (0.5, 0.5), (2.5, 2.5), "land", 0.0)

        lib_bogus = _make_fake_lib(
            visible=lambda *a: 0,
            straight=lambda *a: 2,
            route=lambda *a: -3,
            advance=lambda *a: 0,
        )
        with patch("ctypes.CDLL", return_value=lib_bogus):
            with use_native(_fake_path()) as api:
                with self.assertRaises(RuntimeError):
                    api.visible([], [], 0)
                with self.assertRaises(RuntimeError):
                    api.straight(grid, (0.5, 0.5), (1.5, 1.5), "land")
                with self.assertRaises(RuntimeError):
                    api.route(grid, (0.5, 0.5), (1.5, 1.5), "land", 0.0)
                with self.assertRaises(RuntimeError):
                    api.advance(grid, [], [], 4, True)

    def test_no_truncation_or_integer_overflow_and_calls_unchanged(self):
        grid = Grid.plain(4, 4)
        lib = _make_fake_lib()
        size_overflow = 1 << (ctypes.sizeof(ctypes.c_size_t) * 8)

        with patch("ctypes.CDLL", return_value=lib):
            with use_native(_fake_path()) as api:
                # visible validation
                with self.assertRaises(ValueError):
                    api.visible([0, 1, 2], [], 1)  # not multiple of 4
                with self.assertRaises(ValueError):
                    api.visible([], [1.0], 1)  # not multiple of 2
                with self.assertRaises(ValueError):
                    api.visible([], [], -1)
                with self.assertRaises(OverflowError):
                    api.visible([], [], size_overflow)
                with self.assertRaises(TypeError):
                    api.visible([], [], True)
                with self.assertRaises(TypeError):
                    api.visible([], [], 1.5)
                with self.assertRaises(TypeError):
                    api.visible([True, 1.0, 1.0, 1.0], [], 1)
                with self.assertRaises(ValueError):
                    api.visible([0, float("nan"), 1.0, 1.0], [], 1)
                with self.assertRaises(ValueError):
                    api.visible([], [float("inf"), 1.0], 1)
                with self.assertRaises(OverflowError):
                    api.visible([], [10**400, 1.0], 1)
                with self.assertRaises(ValueError):
                    api.visible(array.array("d", [0.0, float("nan"), 0.0, 1.0]), [], 1)

                # straight validation
                with self.assertRaises(ValueError):
                    api.straight(grid, (0.5, 0.5), (1.5, 1.5), "air")
                with self.assertRaises(ValueError):
                    api.straight(grid, (0.5,), (1.5, 1.5), "land")
                with self.assertRaises(TypeError):
                    api.straight(grid, (True, 0.5), (1.5, 1.5), "land")
                with self.assertRaises(ValueError):
                    api.straight(grid, (float("nan"), 0.5), (1.5, 1.5), "land")

                # route validation
                with self.assertRaises(ValueError):
                    api.route(grid, (0.5, 0.5), (1.5, 1.5), "land", -0.1)
                with self.assertRaises(ValueError):
                    api.route(grid, (0.5, 0.5), (1.5, 1.5), "land", float("inf"))
                for bad_facing in (0, 2, -2, 1.0, True, (1 << 32) + 1):
                    with self.assertRaises(ValueError):
                        api.route(grid, (0.5, 0.5), (1.5, 1.5), "land", 0.0, facing=bad_facing)

                # advance validation: uint64 ids, bodies len, uint32 hz, uint8 sidestep
                valid_body = [0.5, 0.5, 1.5, 0.5, 0.25, 1.0, 1.0, 1.0, 0.0]
                with self.assertRaises(OverflowError):
                    api.advance(grid, [-1], valid_body, 4, True)
                with self.assertRaises(OverflowError):
                    api.advance(grid, [1 << 64], valid_body, 4, True)
                with self.assertRaises(TypeError):
                    api.advance(grid, [True], valid_body, 4, True)
                with self.assertRaises(TypeError):
                    api.advance(grid, [1.0], valid_body, 4, True)
                with self.assertRaises(ValueError):
                    api.advance(grid, [1], valid_body[:-1], 4, True)
                with self.assertRaises(ValueError):
                    api.advance(grid, [1], [float("nan")] + valid_body[1:], 4, True)
                with self.assertRaises(TypeError):
                    api.advance(grid, [1], [True] + valid_body[1:], 4, True)
                with self.assertRaises(ValueError):
                    api.advance(grid, [1], valid_body, 0, True)
                with self.assertRaises(ValueError):
                    api.advance(grid, [1], valid_body, -4, True)
                with self.assertRaises(OverflowError):
                    api.advance(grid, [1], valid_body, 1 << 32, True)
                with self.assertRaises(TypeError):
                    api.advance(grid, [1], valid_body, 4.0, True)
                with self.assertRaises(TypeError):
                    api.advance(grid, [1], valid_body, True, True)
                for bad_step in (-1, 2, 256, 1.0, "1"):
                    with self.assertRaises(ValueError):
                        api.advance(grid, [1], valid_body, 4, bad_step)

                # None of these rejected calls reached C
                self.assertEqual(api.calls, {"visible": 0, "straight": 0, "route": 0, "advance": 0})
                lib.aoes_visible.assert_not_called()
                lib.aoes_straight.assert_not_called()
                lib.aoes_route.assert_not_called()
                lib.aoes_advance.assert_not_called()


class NativeMaskCacheTests(unittest.TestCase):
    def test_weak_cache_by_grid_revision_medium_and_no_grid_mutation(self):
        class CountingGrid(Grid):
            def __init__(self, rows):
                super().__init__(rows)
                self.open_calls = 0

            def open(self, x, y, medium):
                self.open_calls += 1
                return super().open(x, y, medium)

        grid = CountingGrid(["..~", "..~"])
        before_keys = set(grid.__dict__.keys())
        rules = Rules.load()

        lib = _make_fake_lib()
        with patch("ctypes.CDLL", return_value=lib):
            with use_native(_fake_path()) as api:
                # First land query builds 3x2 = 6 cells
                api.straight(grid, (0.5, 0.5), (1.5, 0.5), "land")
                self.assertEqual(grid.open_calls, 6)

                # Second straight + route on same (grid, revision, 'land') hit cache
                api.straight(grid, (0.5, 0.5), (1.5, 1.5), "land")
                api.route(grid, (0.5, 0.5), (1.5, 1.5), "land", 0.0)
                self.assertEqual(grid.open_calls, 6)

                # advance needs land (cached) and water (builds 6 cells)
                api.advance(grid, [], [], 4, True)
                self.assertEqual(grid.open_calls, 12)

                # Subsequent advance hits both land and water caches
                api.advance(grid, [], [], 4, False)
                self.assertEqual(grid.open_calls, 12)

                # Grid.__dict__ untouched (no cache stored on Grid)
                self.assertEqual(set(grid.__dict__.keys()), before_keys)

                # Revision bump via place() invalidates cache
                grid.place((0.5, 0.5), rules.types["wall"], 1)
                self.assertEqual(grid.revision, 1)
                after_place = grid.open_calls
                api.straight(grid, (0.5, 0.5), (1.5, 0.5), "land")
                self.assertEqual(grid.open_calls, after_place + 6)
                api.straight(grid, (0.5, 0.5), (1.5, 0.5), "land")
                self.assertEqual(grid.open_calls, after_place + 6)

                # Revision bump via remove() invalidates cache again
                grid.remove((0.5, 0.5), rules.types["wall"])
                self.assertEqual(grid.revision, 2)
                after_remove = grid.open_calls
                api.straight(grid, (0.5, 0.5), (1.5, 0.5), "land")
                self.assertEqual(grid.open_calls, after_remove + 6)
                api.straight(grid, (0.5, 0.5), (1.5, 0.5), "land")
                self.assertEqual(grid.open_calls, after_remove + 6)

    def test_same_revision_distinct_maps_and_deepcopy_never_alias(self):
        seen_masks = []

        def fake_straight(mask, nc, width, height, x, y, tx, ty):
            seen_masks.append(_read_u8(mask, nc))
            return _default_straight(mask, nc, width, height, x, y, tx, ty)

        g1 = Grid(["...", "..."])
        g2 = Grid([".#.", "..."])
        self.assertEqual(g1.revision, g2.revision)

        g1_copy = deepcopy(g1)
        self.assertEqual(g1_copy.revision, g1.revision)
        # Mutate copy's solid tiles even without changing revision to prove isolation
        g1_copy.solid[(1, 0)] = 999

        lib = _make_fake_lib(straight=fake_straight)
        with patch("ctypes.CDLL", return_value=lib):
            with use_native(_fake_path()) as api:
                self.assertTrue(api.straight(g1, (0.5, 0.5), (1.5, 0.5), "land"))
                self.assertFalse(api.straight(g2, (0.5, 0.5), (1.5, 0.5), "land"))
                self.assertFalse(api.straight(g1_copy, (0.5, 0.5), (1.5, 0.5), "land"))

                # Deepcopy AFTER g1 is already cached in api._masks must still isolate cleanly
                g1_post_copy = deepcopy(g1)
                self.assertEqual(g1_post_copy.revision, g1.revision)
                g1_post_copy.solid[(0, 0)] = 888
                self.assertFalse(api.straight(g1_post_copy, (0.5, 0.5), (1.5, 0.5), "land"))

                # Original g1 remains unaffected
                self.assertTrue(api.straight(g1, (0.5, 0.5), (1.5, 0.5), "land"))

                self.assertEqual(seen_masks[0], [1, 1, 1, 1, 1, 1])
                self.assertEqual(seen_masks[1], [1, 0, 1, 1, 1, 1])
                self.assertEqual(seen_masks[2], [1, 0, 1, 1, 1, 1])
                self.assertEqual(seen_masks[3], [0, 1, 1, 1, 1, 1])
                self.assertEqual(seen_masks[4], [1, 1, 1, 1, 1, 1])

    def test_world_and_fork_grids_stay_clean_and_isolated(self):
        seen_masks = []

        def fake_straight(mask, nc, width, height, x, y, tx, ty):
            seen_masks.append(_read_u8(mask, nc))
            return _default_straight(mask, nc, width, height, x, y, tx, ty)

        w = World(Grid.plain(4, 2), [Slot(1), Slot(2)])
        w_keys = set(w.__dict__.keys())
        g_keys = set(w.grid.__dict__.keys())
        r_keys = set(w.routes[1].__dict__.keys())

        lib = _make_fake_lib(straight=fake_straight)
        with patch("ctypes.CDLL", return_value=lib):
            with use_native(_fake_path()) as api:
                self.assertTrue(api.straight(w.grid, (0.5, 0.5), (2.5, 0.5), "land"))
                self.assertTrue(api.straight(w.routes[1], (0.5, 0.5), (2.5, 0.5), "land"))
                forked = w.fork()
                forked.spawn(1, "wall", (2.5, 0.5))
                self.assertFalse(api.straight(forked.grid, (0.5, 0.5), (2.5, 0.5), "land"))
                self.assertTrue(api.straight(w.grid, (0.5, 0.5), (2.5, 0.5), "land"))

                # Neither World nor Grid gets any cache attributes
                self.assertEqual(set(w.__dict__.keys()), w_keys)
                self.assertEqual(set(w.grid.__dict__.keys()), g_keys)
                self.assertEqual(set(w.routes[1].__dict__.keys()), r_keys)
                self.assertEqual(seen_masks[2][2], 0)
                self.assertEqual(seen_masks[3][2], 1)

    def test_size_overflow_guards_and_failed_mask_not_cached(self):
        class HugeGrid:
            width = 1 << 20
            height = 1 << 20
            revision = 0

            def open(self, x, y, medium):
                return True

        class FlakyGrid(Grid):
            def __init__(self, rows):
                super().__init__(rows)
                self.fail = True

            def open(self, x, y, medium):
                if self.fail:
                    raise RuntimeError("transient open error")
                return super().open(x, y, medium)

        lib = _make_fake_lib()
        with patch("ctypes.CDLL", return_value=lib):
            with use_native(_fake_path()) as api:
                # route output capacity exceeds int32_t max points
                with self.assertRaises(OverflowError):
                    api.route(HugeGrid(), (0.5, 0.5), (1.5, 1.5), "land", 0.0)

                # visible output byte count overflows size_t
                half_size = 1 << (ctypes.sizeof(ctypes.c_size_t) * 8 - 1)
                with self.assertRaises(OverflowError):
                    api.visible([], [0.0, 0.0, 1.0, 1.0], half_size)

                # Non-iterable / string / bytes / dict inputs rejected
                for bad in ("1234", b"\x01\x02\x03\x04", bytearray(4), {0: 1, 1: 2, 2: 3, 3: 4}):
                    with self.assertRaises(TypeError):
                        api.visible(bad, [], 1)
                    with self.assertRaises(TypeError):
                        api.advance(Grid.plain(2, 2), bad, [], 4, True)

                # Failed mask build must not poison cache
                flaky = FlakyGrid([".."])
                with self.assertRaises(RuntimeError):
                    api.straight(flaky, (0.5, 0.5), (1.5, 0.5), "land")
                flaky.fail = False
                self.assertTrue(api.straight(flaky, (0.5, 0.5), (1.5, 0.5), "land"))
                self.assertEqual(api.calls["straight"], 1)

    def test_weakref_eviction_on_grid_gc_and_no_dynamic_ctypes_array_types(self):
        lib = _make_fake_lib()
        with patch("ctypes.CDLL", return_value=lib):
            with use_native(_fake_path()) as api:
                temp_grid = Grid.plain(5, 5)
                ref = weakref.ref(temp_grid)
                api.straight(temp_grid, (0.5, 0.5), (2.5, 2.5), "land")
                self.assertEqual(len(api._masks), 1)
                del temp_grid
                gc.collect()
                self.assertIsNone(ref())
                self.assertEqual(len(api._masks), 0)

                # Varying buffer sizes must not proliferate ctypes array classes
                cache_before = len(ctypes._pointer_type_cache)
                for n in range(1, 25):
                    g = Grid.plain(n, 2)
                    api.route(g, (0.5, 0.5), (n - 0.5, 1.5), "land", 0.0)
                    api.visible([0, 0, 0, 1] * n, [0.5, 0.5] * n, 2)
                    api.advance(
                        g,
                        list(range(1, n + 1)),
                        [0.5, 0.5, 0.5, 1.5, 0.25, 1.0, 1.0, 1.0, 0.0] * n,
                        4,
                        True,
                    )
                cache_after = len(ctypes._pointer_type_cache)
                self.assertEqual(cache_before, cache_after)


if __name__ == "__main__":
    unittest.main()
