"""Standalone Python ctypes binding and scoped context for the C ABI v1 native kernel.

No library discovery, environment variable lookup, or import-time side effects.
Callers opt in explicitly with a trusted local absolute library path via
``with use_native(path) as api:``.
"""
from __future__ import annotations

import array
from contextlib import contextmanager
from contextvars import ContextVar
import ctypes
from math import isfinite
import os
from pathlib import Path
from weakref import WeakKeyDictionary

__all__ = ("ABI_VERSION", "NativeAPI", "current", "use_native")

ABI_VERSION = 1

_DOUBLE_P = ctypes.POINTER(ctypes.c_double)
_UINT8_P = ctypes.POINTER(ctypes.c_uint8)
_UINT64_P = ctypes.POINTER(ctypes.c_uint64)

_EMPTY_DOUBLE = ctypes.pointer(ctypes.c_double(0.0))
_EMPTY_UINT8 = ctypes.pointer(ctypes.c_uint8(0))
_EMPTY_UINT64 = ctypes.pointer(ctypes.c_uint64(0))

_ZERO_DOUBLE = array.array("d", (0.0,))
_U64_TYPE = next(code for code in ("Q", "L") if array.array(code).itemsize == 8)
_MEDIA = frozenset(("land", "water"))

_SIZE_MAX = (1 << (ctypes.sizeof(ctypes.c_size_t) * 8)) - 1
_U64_MAX = (1 << 64) - 1
_U32_MAX = (1 << 32) - 1
_I32_MAX = (1 << 31) - 1

# Route output starts with room for this many points and doubles on -2, up to
# the width * height + 1 points the C ABI can return.
_ROUTE_INITIAL_POINTS = 256

_SIGNATURES = {
    "aoes_visible": (
        (_DOUBLE_P, ctypes.c_size_t, _DOUBLE_P, ctypes.c_size_t,
         ctypes.c_size_t, _UINT8_P, ctypes.c_size_t),
        ctypes.c_int32,
    ),
    "aoes_straight": (
        (_UINT8_P, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t,
         ctypes.c_double, ctypes.c_double, ctypes.c_double, ctypes.c_double),
        ctypes.c_int32,
    ),
    "aoes_route": (
        (_UINT8_P, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t,
         ctypes.c_double, ctypes.c_double, ctypes.c_double, ctypes.c_double,
         ctypes.c_double, ctypes.c_int32, _DOUBLE_P, ctypes.c_size_t),
        ctypes.c_int32,
    ),
    "aoes_advance": (
        (_UINT64_P, ctypes.c_size_t, _DOUBLE_P, ctypes.c_size_t,
         ctypes.c_uint32, ctypes.c_uint8,
         _UINT8_P, ctypes.c_size_t, _UINT8_P, ctypes.c_size_t,
         ctypes.c_size_t, ctypes.c_size_t, _DOUBLE_P, ctypes.c_size_t),
        ctypes.c_int32,
    ),
}

_CURRENT: ContextVar[NativeAPI | None] = ContextVar("sim_native_api", default=None)


def current() -> NativeAPI | None:
    """Return the active NativeAPI in the current context, or None."""
    return _CURRENT.get()


def _validate_path(path) -> str:
    if isinstance(path, bytes):
        raise TypeError("native library path must be str or PathLike[str], not bytes")
    try:
        raw = os.fspath(path)
    except TypeError as exc:
        raise TypeError("native library path must be str or PathLike[str]") from exc
    if not isinstance(raw, str):
        raise TypeError("native library path must be str or PathLike[str]")
    if not raw or "\x00" in raw:
        raise ValueError("native library path must be a non-empty local path")
    if raw.startswith("\\\\") or raw.startswith("//"):
        raise ValueError("native library path must be a local path, not a network path")
    if not Path(raw).is_absolute():
        raise ValueError(f"native library path must be absolute, got {raw!r}")
    return raw


def _size(value, name: str, minimum: int = 0) -> int:
    if type(value) is not int:
        raise TypeError(f"{name} must be an int, got {value!r}")
    if value < minimum:
        raise ValueError(f"{name} must be >= {minimum}, got {value!r}")
    if value > _SIZE_MAX:
        raise OverflowError(f"{name} exceeds size_t range: {value!r}")
    return value


def _u32(value, name: str, minimum: int = 1) -> int:
    if type(value) is not int:
        raise TypeError(f"{name} must be an int, got {value!r}")
    if value < minimum:
        raise ValueError(f"{name} must be >= {minimum}, got {value!r}")
    if value > _U32_MAX:
        raise OverflowError(f"{name} exceeds uint32 range: {value!r}")
    return value


def _finite(value, name: str) -> float:
    tv = type(value)
    if tv is float:
        if not isfinite(value):
            raise ValueError(f"{name} must be finite, got {value!r}")
        return value
    if tv is int:
        result = float(value)
        if not isfinite(result):
            raise ValueError(f"{name} must be finite, got {value!r}")
        return result
    raise TypeError(f"{name} must be a finite int or float, got {value!r}")


def _point(value, name: str) -> tuple[float, float]:
    if not isinstance(value, (tuple, list)) or len(value) != 2:
        raise ValueError(f"{name} must be a 2-element (x, y) point, got {value!r}")
    return _finite(value[0], f"{name}[0]"), _finite(value[1], f"{name}[1]")


def _double_array(values, name: str) -> array.array:
    if isinstance(values, array.array) and values.typecode == "d":
        if not all(map(isfinite, values)):
            raise ValueError(f"{name} contains non-finite values")
        return values
    if isinstance(values, (str, bytes, bytearray, dict)):
        raise TypeError(f"{name} must be a flat iterable of finite numbers")
    buf = []
    for v in values:
        tv = type(v)
        if tv is float:
            if not isfinite(v):
                raise ValueError(f"{name} contains non-finite value {v!r}")
            buf.append(v)
        elif tv is int:
            f = float(v)
            if not isfinite(f):
                raise ValueError(f"{name} contains non-finite value {v!r}")
            buf.append(f)
        else:
            raise TypeError(f"{name} must contain finite int or float values, got {v!r}")
    return array.array("d", buf)


def _u64_array(values, name: str) -> array.array:
    if isinstance(values, array.array) and values.typecode == _U64_TYPE:
        return values
    if isinstance(values, (str, bytes, bytearray, dict)):
        raise TypeError(f"{name} must be a flat iterable of uint64 integers")
    buf = []
    for v in values:
        if type(v) is not int:
            raise TypeError(f"{name} must contain int values, got {v!r}")
        if v < 0 or v > _U64_MAX:
            raise OverflowError(f"{name} element out of uint64 range: {v!r}")
        buf.append(v)
    return array.array(_U64_TYPE, buf)


def _double_ptr(buf: array.array):
    return ctypes.pointer(ctypes.c_double.from_buffer(buf)) if buf else _EMPTY_DOUBLE


def _u64_ptr(buf: array.array):
    return ctypes.pointer(ctypes.c_uint64.from_buffer(buf)) if buf else _EMPTY_UINT64


def _u8_ptr(buf: bytearray):
    return ctypes.pointer(ctypes.c_uint8.from_buffer(buf)) if buf else _EMPTY_UINT8


class NativeAPI:
    """Bound C ABI v1 handle with call counters and weak per-Grid mask cache."""

    __slots__ = (
        "_path",
        "_lib",
        "_visible",
        "_straight",
        "_route",
        "_advance",
        "_calls",
        "_completed",
        "_retries",
        "_fallbacks",
        "_masks",
        "_route_hint",
    )

    def __init__(self, path: str, lib, fns: dict):
        self._path = path
        self._lib = lib
        self._visible = fns["aoes_visible"]
        self._straight = fns["aoes_straight"]
        self._route = fns["aoes_route"]
        self._advance = fns["aoes_advance"]
        self._calls = {"visible": 0, "straight": 0, "route": 0, "advance": 0}
        self._completed = dict(self._calls)
        # Route calls repeated with a larger buffer: neither completed nor failed.
        self._retries = {"route": 0}
        # Checks that map.Grid answered in Python although this library is active.
        self._fallbacks = {"straight_short": 0, "straight_outside": 0, "route_outside": 0}
        self._masks: WeakKeyDictionary = WeakKeyDictionary()
        # Largest route returned so far, in points: the next call starts there.
        self._route_hint = 0

    @property
    def path(self) -> str:
        return self._path

    @property
    def calls(self) -> dict[str, int]:
        return dict(self._calls)

    @property
    def build(self) -> str | None:
        """Build identity reported by the library, or None if it predates aoes_build."""
        fn = getattr(self._lib, "aoes_build", None)
        if fn is None:
            return None
        fn.argtypes = ()
        fn.restype = ctypes.c_char_p
        text = fn()
        return text.decode("ascii", "replace") if type(text) is bytes else None

    def fell_back(self, reason: str) -> None:
        """Count a check that Python answered instead of this library."""
        self._fallbacks[reason] += 1

    def stats(self) -> dict[str, dict[str, int]]:
        """Copy every counter. A failed call is one that neither completed nor was retried."""
        failed = {k: n - self._completed[k] - self._retries.get(k, 0) for k, n in self._calls.items()}
        return dict(calls=dict(self._calls), completed=dict(self._completed),
                    retries=dict(self._retries), failed=failed, fallbacks=dict(self._fallbacks))

    def _mask(self, grid, medium: str):
        if type(medium) is not str or medium not in _MEDIA:
            raise ValueError(f"medium must be 'land' or 'water', got {medium!r}")
        width = _size(grid.width, "grid.width", 1)
        height = _size(grid.height, "grid.height", 1)
        nc = width * height
        if nc > _SIZE_MAX:
            raise OverflowError(f"grid cell count {nc} exceeds size_t range")
        revision = grid.revision
        if type(revision) is not int:
            raise TypeError(f"grid.revision must be int, got {revision!r}")
        key = (revision, width, height)
        entry = self._masks.get(grid)
        if entry is None or entry[0] != key:
            entry = (key, {})
            self._masks[grid] = entry
        cached = entry[1].get(medium)
        if cached is None:
            from ..map import Grid
            if type(grid) is Grid and "open" not in vars(grid):
                mask = grid.navigation_mask(medium)
            else:
                # Custom maps may override the terrain rules.
                mask = bytearray(grid.open(x, y, medium)
                                 for y in range(height) for x in range(width))
            cached = (mask, _u8_ptr(mask), nc, width, height)
            entry[1][medium] = cached
        return cached

    def visible(self, watches, points, seats: int) -> bytearray:
        seat_count = _size(seats, "seats", 0)
        watches_arr = _double_array(watches, "watches")
        points_arr = _double_array(points, "points")
        nw = len(watches_arr)
        np = len(points_arr)
        if nw % 4 != 0:
            raise ValueError(f"watches length {nw} must be a multiple of 4")
        if np % 2 != 0:
            raise ValueError(f"points length {np} must be a multiple of 2")
        if nw > _SIZE_MAX or np > _SIZE_MAX:
            raise OverflowError("input buffer length exceeds size_t range")
        no = seat_count * (np // 2)
        if no > _SIZE_MAX:
            raise OverflowError(f"visibility output size {no} exceeds size_t range")
        out = bytearray(no)
        w_ptr = _double_ptr(watches_arr)
        p_ptr = _double_ptr(points_arr)
        o_ptr = _u8_ptr(out)
        self._calls["visible"] += 1
        rc = self._visible(w_ptr, nw, p_ptr, np, seat_count, o_ptr, no)
        if type(rc) is int and rc == 1:
            self._completed["visible"] += 1
            return out
        if type(rc) is int and rc == -1:
            raise RuntimeError("aoes_visible failed (error code -1)")
        raise RuntimeError(f"aoes_visible returned unexpected status {rc!r}")

    def straight(self, grid, a, b, medium: str) -> bool:
        ax, ay = _point(a, "a")
        bx, by = _point(b, "b")
        _buf, mask_ptr, nc, width, height = self._mask(grid, medium)
        self._calls["straight"] += 1
        rc = self._straight(mask_ptr, nc, width, height, ax, ay, bx, by)
        if type(rc) is int and rc in (0, 1):
            self._completed["straight"] += 1
            return rc == 1
        if type(rc) is int and rc == -1:
            raise RuntimeError("aoes_straight failed (error code -1)")
        raise RuntimeError(f"aoes_straight returned unexpected status {rc!r}")

    def route(self, grid, start, end, medium: str, radius, facing: int = 1) -> list[tuple[float, float]]:
        sx, sy = _point(start, "start")
        ex, ey = _point(end, "end")
        rad = _finite(radius, "radius")
        if rad < 0.0:
            raise ValueError(f"radius must be >= 0, got {radius!r}")
        if type(facing) is not int or facing not in (-1, 1):
            raise ValueError(f"facing must be -1 or 1, got {facing!r}")
        width = _size(grid.width, "grid.width", 1)
        height = _size(grid.height, "grid.height", 1)
        max_points = width * height + 1
        no = max_points * 2
        if max_points > _I32_MAX or no > _SIZE_MAX:
            raise OverflowError(f"route buffer size {no} exceeds C ABI limits")
        # The C ABI rejects a start outside the map with -1. Treat it as "no
        # path" here, without building a mask or calling the native library.
        if not (0.0 <= sx < width and 0.0 <= sy < height):
            self.fell_back("route_outside")
            return []
        _buf, mask_ptr, nc, width, height = self._mask(grid, medium)
        # Grow on demand: each call owns its buffer (ctypes releases the GIL, so
        # a shared one could race), and only a path longer than any seen before
        # costs a retry. The native search is pure, so retrying is safe.
        capacity = min(max_points, max(_ROUTE_INITIAL_POINTS, self._route_hint))
        while True:
            no = capacity * 2
            out = _ZERO_DOUBLE * no
            out_ptr = _double_ptr(out)
            self._calls["route"] += 1
            rc = self._route(mask_ptr, nc, width, height, sx, sy, ex, ey, rad, facing, out_ptr, no)
            if type(rc) is not int:
                break
            if rc == -2 and capacity < max_points:
                capacity = min(max_points, capacity * 2)
                self._retries["route"] += 1
                continue
            if rc == 0:
                self._completed["route"] += 1
                return []
            if rc > 0:
                if rc > capacity:
                    raise RuntimeError(f"aoes_route returned {rc} points exceeding capacity {capacity}")
                if rc > self._route_hint:
                    self._route_hint = rc
                self._completed["route"] += 1
                return [(out[i], out[i + 1]) for i in range(0, rc * 2, 2)]
            if rc == -2:
                raise RuntimeError(
                    f"aoes_route output buffer insufficient at full capacity {max_points} (error code -2)")
            if rc == -1:
                raise RuntimeError("aoes_route failed (error code -1)")
            break
        raise RuntimeError(f"aoes_route returned unexpected status {rc!r}")

    def advance(self, grid, ids, bodies, hz: int, sidestep=True) -> array.array:
        ids_arr = _u64_array(ids, "ids")
        bodies_arr = _double_array(bodies, "bodies")
        n = len(ids_arr)
        nb = len(bodies_arr)
        if nb != n * 9:
            raise ValueError(f"bodies length {nb} must equal 9 * len(ids) ({n * 9})")
        hz_u32 = _u32(hz, "hz", 1)
        if type(sidestep) is bool:
            step_flag = 1 if sidestep else 0
        elif type(sidestep) is int and sidestep in (0, 1):
            step_flag = sidestep
        else:
            raise ValueError(f"sidestep must be bool or 0/1, got {sidestep!r}")
        no = n * 5
        if n > _SIZE_MAX or nb > _SIZE_MAX or no > _SIZE_MAX:
            raise OverflowError("advance buffer length exceeds size_t range")
        _lbuf, land_ptr, nl, width, height = self._mask(grid, "land")
        _wbuf, water_ptr, nw, width2, height2 = self._mask(grid, "water")
        if width != width2 or height != height2 or nl != nw:
            raise RuntimeError("grid dimensions changed during mask extraction")
        out = _ZERO_DOUBLE * no if no else array.array("d")
        ids_ptr = _u64_ptr(ids_arr)
        bodies_ptr = _double_ptr(bodies_arr)
        out_ptr = _double_ptr(out)
        self._calls["advance"] += 1
        rc = self._advance(
            ids_ptr, n, bodies_ptr, nb, hz_u32, step_flag,
            land_ptr, nl, water_ptr, nw, width, height, out_ptr, no,
        )
        if type(rc) is int and rc == 1:
            self._completed["advance"] += 1
            return out
        if type(rc) is int and rc == -1:
            raise RuntimeError("aoes_advance failed (error code -1)")
        raise RuntimeError(f"aoes_advance returned unexpected status {rc!r}")


def _load_native(path) -> NativeAPI:
    path_str = _validate_path(path)
    lib = ctypes.CDLL(path_str)
    version_fn = lib.aoes_version
    version_fn.argtypes = ()
    version_fn.restype = ctypes.c_uint32
    version = version_fn()
    if type(version) is not int or version != ABI_VERSION:
        raise RuntimeError(f"unsupported native ABI version: expected {ABI_VERSION}, got {version!r}")
    fns = {}
    for name, (argtypes, restype) in _SIGNATURES.items():
        fn = getattr(lib, name)
        fn.argtypes = argtypes
        fn.restype = restype
        fns[name] = fn
    return NativeAPI(path_str, lib, fns)


@contextmanager
def use_native(path):
    """Load a trusted local absolute native library for the duration of the block."""
    api = _load_native(path)
    token = _CURRENT.set(api)
    try:
        yield api
    finally:
        _CURRENT.reset(token)
