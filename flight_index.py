"""Broad-phase AABB candidate index for in-flight projectiles."""
from __future__ import annotations

from collections import defaultdict
from math import floor, isfinite

_EPS = 1e-9
_DIRECT_LIMIT = 32
_MAX_ROW_CELLS = 64


def _finite(value: object, name: str) -> float:
    if type(value) not in (int, float):
        raise ValueError(f"{name} must be a finite number")
    try:
        out = float(value)
    except OverflowError as exc:
        raise ValueError(f"{name} must be a finite number") from exc
    if not isfinite(out):
        raise ValueError(f"{name} must be a finite number")
    return out


def _nonneg(value: object, name: str) -> float:
    out = _finite(value, name)
    if out < 0.0:
        raise ValueError(f"{name} must be >= 0")
    return out


def _point(value: object, name: str) -> tuple[float, float]:
    if isinstance(value, (str, bytes)):
        raise ValueError(f"{name} must be a 2D point")
    try:
        x, y = value
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a 2D point") from exc
    return _finite(x, f"{name}[0]"), _finite(y, f"{name}[1]")


def _aabb(a: tuple[float, float], b: tuple[float, float], pad: float) -> tuple[float, float, float, float]:
    x0 = (a[0] if a[0] < b[0] else b[0]) - pad
    y0 = (a[1] if a[1] < b[1] else b[1]) - pad
    x1 = (a[0] if a[0] > b[0] else b[0]) + pad
    y1 = (a[1] if a[1] > b[1] else b[1]) + pad
    if not (isfinite(x0) and isfinite(y0) and isfinite(x1) and isfinite(y1)):
        raise ValueError("bounding box overflow")
    return x0, y0, x1, y1


class SweepIndex:
    """Sparse-grid AABB candidate filter for swept unit and building boxes."""

    __slots__ = ("_boxes", "_cell_size", "_cells", "_overflow")

    def __init__(self, rows, *, cell_size: float = 4.0) -> None:
        size = _finite(cell_size, "cell_size")
        if size <= 0.0:
            raise ValueError("cell_size must be > 0")
        self._cell_size = size

        boxes: list[tuple[int, float, float, float, float]] = []
        for row in rows:
            if isinstance(row, (str, bytes)):
                raise ValueError("row must be (unit_id, start, end, extent)")
            try:
                uid, start, end, extent = row
            except (TypeError, ValueError) as exc:
                raise ValueError("row must be (unit_id, start, end, extent)") from exc
            if type(uid) is not int:
                raise ValueError(f"unit_id must be int, got {uid!r}")
            boxes.append((uid, *_aabb(_point(start, "start"), _point(end, "end"), _nonneg(extent, "extent"))))

        self._boxes = tuple(boxes)
        self._cells: dict[tuple[int, int], list[tuple[int, float, float, float, float]]] | None = None
        self._overflow: tuple[tuple[int, float, float, float, float], ...] = ()
        if len(self._boxes) <= _DIRECT_LIMIT:
            return

        cells: dict[tuple[int, int], list[tuple[int, float, float, float, float]]] = defaultdict(list)
        overflow: list[tuple[int, float, float, float, float]] = []
        for box in self._boxes:
            span = self._cell_bounds(box[1], box[2], box[3], box[4])
            if span is None or (span[2] - span[0] + 1) * (span[3] - span[1] + 1) > _MAX_ROW_CELLS:
                overflow.append(box)
                continue
            for ix in range(span[0], span[2] + 1):
                for iy in range(span[1], span[3] + 1):
                    cells[(ix, iy)].append(box)
        if cells:
            self._cells = dict(cells)
            self._overflow = tuple(overflow)

    def _cell_bounds(self, x0: float, y0: float, x1: float, y1: float) -> tuple[int, int, int, int] | None:
        s = self._cell_size
        sx0, sy0, sx1, sy1 = x0 / s, y0 / s, x1 / s, y1 / s
        if not (isfinite(sx0) and isfinite(sy0) and isfinite(sx1) and isfinite(sy1)):
            return None
        return floor(sx0), floor(sy0), floor(sx1), floor(sy1)

    def __len__(self) -> int:
        return len(self._boxes)

    def query(self, p0, p1, radius: float) -> tuple[int, ...]:
        qx0, qy0, qx1, qy1 = _aabb(_point(p0, "p0"), _point(p1, "p1"), _nonneg(radius, "radius"))
        if not self._boxes:
            return ()
        ex0, ey0, ex1, ey1 = qx0 - _EPS, qy0 - _EPS, qx1 + _EPS, qy1 + _EPS
        cells = self._cells
        span = None if cells is None else self._cell_bounds(ex0, ey0, ex1, ey1)
        if span is None or (span[2] - span[0] + 1) * (span[3] - span[1] + 1) >= len(self._boxes):
            return tuple(sorted({
                uid for uid, bx0, by0, bx1, by1 in self._boxes
                if bx1 >= ex0 and bx0 <= ex1 and by1 >= ey0 and by0 <= ey1
            }))
        hits: set[int] = set()
        get = cells.get
        for ix in range(span[0], span[2] + 1):
            for iy in range(span[1], span[3] + 1):
                for uid, bx0, by0, bx1, by1 in get((ix, iy), ()):
                    if uid not in hits and bx1 >= ex0 and bx0 <= ex1 and by1 >= ey0 and by0 <= ey1:
                        hits.add(uid)
        for uid, bx0, by0, bx1, by1 in self._overflow:
            if uid not in hits and bx1 >= ex0 and bx0 <= ex1 and by1 >= ey0 and by0 <= ey1:
                hits.add(uid)
        return tuple(sorted(hits))
