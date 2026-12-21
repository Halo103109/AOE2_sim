"""Continuous relative-motion geometry for projectiles: first contact and lead.

Pure 2D geometry in tiles and seconds; no World, randomness or game state.
Points are ``(x, y)`` float tuples.  Everything is solved in closed form on the
relative motion of the projectile against the target centre, so results do not
depend on any sampling step and are identical on every call.

``TOUCH`` is the only tolerance: a clearance of at most ``TOUCH`` tiles counts as
contact, so a grazing pass that floating-point rounding would push a hair
outside still registers.  Reported times are the exact entry times.
"""
from __future__ import annotations

from math import isfinite, sqrt
from numbers import Real

TOUCH = 1e-9


def _num(value, name, *, low=None):
    if isinstance(value, bool) or not isinstance(value, Real) or not isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    value = float(value)
    if low is not None and value < low:
        raise ValueError(f"{name} must be >= {low}")
    return value


def _point(value, name):
    try:
        x, y = value
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be an (x, y) pair") from None
    return _num(x, name + ".x"), _num(y, name + ".y")


def _circle(d, v, r):
    """First t in [0, 1] with |d + v t| <= r, for d already outside."""
    a = v[0] * v[0] + v[1] * v[1]
    b = d[0] * v[0] + d[1] * v[1]
    c = d[0] * d[0] + d[1] * d[1] - r * r
    slack = TOUCH * (2.0 * r + TOUCH)       # |d| <= r + TOUCH  <=>  c <= slack
    if c <= slack:
        return 0.0
    if a == 0.0 or b >= 0.0:                # relatively still, or not closing
        return None
    disc = b * b - a * c                    # = a * (r^2 - closest_line_distance^2)
    if disc < -a * slack:
        return None
    t = c / (-b + sqrt(max(disc, 0.0)))     # smaller root, cancellation-free
    return t if t <= 1.0 else None


def _box(d, v, hx, hy):
    """First t in [0, 1] with |dx + vx t| <= hx and |dy + vy t| <= hy (slabs)."""
    lo, hi = 0.0, 1.0
    for p, s, h in ((d[0], v[0], hx), (d[1], v[1], hy)):
        if s == 0.0:
            if abs(p) > h + TOUCH:
                return None
            continue
        enter, leave = sorted(((-h - p) / s, (h - p) / s))
        lo, hi = max(lo, enter), min(hi, leave)
    return lo if lo <= hi else None


def first_hit(p0, p1, c0, c1, *, radius, half_side=0.0):
    """Earliest fraction in [0, 1] at which the projectile touches the target.

    Projectile moves p0 -> p1 and target centre c0 -> c1, both uniformly over
    the same interval.  ``half_side == 0``: the target is a disc of ``radius``
    (projectile size already included).  ``half_side > 0``: an axis-aligned
    square of that half side grown by ``radius`` (a rounded rectangle, i.e. the
    points within ``radius`` of the square).  Returns 0.0 when already touching,
    None when there is no contact; grazing counts as contact.
    """
    p0, p1, c0, c1 = (_point(q, n) for q, n in ((p0, "p0"), (p1, "p1"), (c0, "c0"), (c1, "c1")))
    r = _num(radius, "radius", low=0.0)
    h = _num(half_side, "half_side", low=0.0)
    d = (p0[0] - c0[0], p0[1] - c0[1])
    v = (p1[0] - p0[0] - (c1[0] - c0[0]), p1[1] - p0[1] - (c1[1] - c0[1]))
    if h == 0.0:
        return _circle(d, v, r)
    ex, ey = max(abs(d[0]) - h, 0.0), max(abs(d[1]) - h, 0.0)
    if ex * ex + ey * ey <= (r + TOUCH) ** 2:
        return 0.0
    # Convex shape = union of two crossed boxes and four corner discs; its first
    # entry is the earliest entry into any piece.
    hits = [_box(d, v, h + r, h), _box(d, v, h, h + r)]
    hits += [_circle((d[0] - sx * h, d[1] - sy * h), v, r) for sx in (-1, 1) for sy in (-1, 1)]
    hits = [t for t in hits if t is not None]
    return min(hits) if hits else None


def lead(origin, at, velocity, speed, max_seconds):
    """Aim point for a projectile of ``speed`` fired from ``origin``.

    The target is at ``at`` and moves with constant ``velocity`` (tiles/s).
    Returns the target position at the earliest interception time t >= 0, or
    None when interception is impossible or needs more than ``max_seconds``.
    """
    o, q, w = _point(origin, "origin"), _point(at, "at"), _point(velocity, "velocity")
    s = _num(speed, "speed", low=0.0)
    if s == 0.0:
        raise ValueError("speed must be > 0 to lead a target")
    limit = _num(max_seconds, "max_seconds", low=0.0)
    d = (q[0] - o[0], q[1] - o[1])
    # |d + w t| = s t  ->  a t^2 + 2 b t + c = 0
    a = w[0] * w[0] + w[1] * w[1] - s * s
    b = d[0] * w[0] + d[1] * w[1]
    c = d[0] * d[0] + d[1] * d[1]
    if c == 0.0:
        return q
    disc = b * b - a * c
    if disc < 0.0:
        return None
    k = -(b + (sqrt(disc) if b >= 0.0 else -sqrt(disc)))   # stable root pair: k/a, c/k
    roots = [c / k] if k != 0.0 else []
    if a != 0.0:
        roots.append(k / a)
    roots = [t for t in roots if t >= 0.0]
    if not roots or min(roots) > limit:
        return None
    t = min(roots)
    return (q[0] + w[0] * t, q[1] + w[1] * t)
