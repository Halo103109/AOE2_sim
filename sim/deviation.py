"""Pure directional scatter helpers for optional finer combat.

Turns two caller-supplied unit draws in ``[0, 1)`` into a point uniformly spread over a
disk around an aim point. Nothing here draws randomness, touches ``World.rng``, reads
future target positions or game data; the caller owns the random stream and decides
what (if anything) a deviated shot hits.

The disk is laid out in the shot's own frame: the first local axis runs along
``origin -> aim`` and the second is its left-hand normal times ``facing``. Mirroring the
whole scene left-right (``x -> c - x``) and negating ``facing`` mirrors the result, so
two sides of a symmetric layout see mirror-image scatter from identical draws. When
``origin == aim`` the along axis falls back to ``(facing, 0)``, which keeps that case
both reproducible and mirror-consistent.

Invalid input raises ``ValueError``: booleans, non-numbers, NaN or infinities, a
negative radius or spread, draws outside ``[0, 1)`` and ``facing`` other than ``1``/``-1``.
"""
from __future__ import annotations

from math import cos, hypot, isfinite, pi, sin, sqrt

__all__ = ["scatter", "miss_point"]

Point = tuple[float, float]


def _real(value, name):
    if type(value) not in (int, float) or not isfinite(value):
        raise ValueError(f"{name} must be a finite number, got {value!r}")
    return float(value)


def _point(value, name):
    if not isinstance(value, (tuple, list)) or len(value) != 2:
        raise ValueError(f"{name} must be an (x, y) pair, got {value!r}")
    return _real(value[0], f"{name}[0]"), _real(value[1], f"{name}[1]")


def _unit(value, name):
    value = _real(value, name)
    if not 0.0 <= value < 1.0:
        raise ValueError(f"{name} must lie in [0, 1), got {value!r}")
    return value


def _nonnegative(value, name):
    value = _real(value, name)
    if value < 0.0:
        raise ValueError(f"{name} must be >= 0, got {value!r}")
    return value


def _facing(value):
    if type(value) is not int or value not in (1, -1):
        raise ValueError(f"facing must be 1 or -1, got {value!r}")
    return value


def _offset(origin, aim, radius, angle, radial, facing):
    dx, dy = aim[0] - origin[0], aim[1] - origin[1]
    length = hypot(dx, dy)
    if not isfinite(length):
        raise ValueError("origin and aim are too far apart to orient the scatter")
    ax, ay = (dx / length, dy / length) if length > 0.0 else (float(facing), 0.0)
    nx, ny = -facing * ay, facing * ax
    r = radius * sqrt(radial)
    theta = 2.0 * pi * angle
    u, v = r * cos(theta), r * sin(theta)
    x, y = aim[0] + (u * ax + v * nx), aim[1] + (u * ay + v * ny)
    if not (isfinite(x) and isfinite(y)):
        raise ValueError("scatter result is not finite")
    return x, y


def scatter(origin, aim, *, radius, angle, radial, facing=1) -> Point:
    """Return a point uniformly distributed over the disk of ``radius`` around ``aim``.

    ``angle`` picks the bearing and ``radial`` the area fraction (``r = radius*sqrt``),
    both caller-supplied draws in ``[0, 1)``. ``radius == 0`` returns ``aim`` exactly.
    """
    origin = _point(origin, "origin")
    aim = _point(aim, "aim")
    radius = _nonnegative(radius, "radius")
    angle = _unit(angle, "angle")
    radial = _unit(radial, "radial")
    facing = _facing(facing)
    return _offset(origin, aim, radius, angle, radial, facing)


def miss_point(origin, aim, *, spread, angle, radial, facing=1) -> Point:
    """Scatter around ``aim`` with radius ``distance(origin, aim) * spread``.

    ``spread`` is a non-negative ratio; a point-blank shot (``origin == aim``) or
    ``spread == 0`` lands exactly on ``aim``. Whether the point hits anything is the
    caller's decision.
    """
    origin = _point(origin, "origin")
    aim = _point(aim, "aim")
    spread = _nonnegative(spread, "spread")
    angle = _unit(angle, "angle")
    radial = _unit(radial, "radial")
    facing = _facing(facing)
    distance = hypot(aim[0] - origin[0], aim[1] - origin[1])
    radius = distance * spread
    if not isfinite(radius):
        raise ValueError("miss radius is not finite")
    return _offset(origin, aim, radius, angle, radial, facing)
