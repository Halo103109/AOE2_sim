"""Target category filtering and distance mode helpers for area splash damage.

Pure, stateless helpers designed for integration into ``Battlefield.splash`` without
altering existing simulation behavior when unconfigured. Uses only the Python standard
library.
"""
from __future__ import annotations

from math import hypot, isfinite

SPECIAL_GROUPS = ("structures", "mobile", "water", "land")
DISTANCE_MODES = ("edge", "center")

__all__ = (
    "DISTANCE_MODES",
    "SPECIAL_GROUPS",
    "allows",
    "center_or_edge",
    "validate_groups",
)

_MEDIA = frozenset(("land", "water"))


def _non_negative_finite(value, name: str):
    if type(value) not in (int, float) or not isfinite(value) or value < 0:
        raise ValueError(f"{name} must be a finite number >= 0, got {value!r}")
    return value


def _point(value, name: str):
    if not isinstance(value, (tuple, list)) or len(value) != 2:
        raise ValueError(f"{name} must be a 2-element (x, y) sequence, got {value!r}")
    x, y = value
    if (
        type(x) not in (int, float)
        or type(y) not in (int, float)
        or not (isfinite(x) and isfinite(y))
    ):
        raise ValueError(f"{name} coordinates must be finite numbers, got {value!r}")
    return x, y


def _target_fields(spec):
    if spec is None:
        raise ValueError("spec must not be None")
    try:
        name = spec.name
        group = spec.group
        footprint = spec.footprint
        medium = spec.medium
    except AttributeError as exc:
        raise ValueError(
            "spec must provide name, group, footprint, and medium attributes"
        ) from exc
    if type(name) is not str:
        raise ValueError(f"spec.name must be a string, got {name!r}")
    if type(group) is not str:
        raise ValueError(f"spec.group must be a string, got {group!r}")
    _non_negative_finite(footprint, "spec.footprint")
    if type(medium) is not str or medium not in _MEDIA:
        raise ValueError(f"spec.medium must be 'land' or 'water', got {medium!r}")
    return name, group, footprint, medium


def _geometry_fields(spec):
    if spec is None:
        raise ValueError("spec must not be None")
    try:
        footprint = spec.footprint
        radius = spec.radius
    except AttributeError as exc:
        raise ValueError("spec must provide footprint and radius attributes") from exc
    _non_negative_finite(footprint, "spec.footprint")
    _non_negative_finite(radius, "spec.radius")
    return footprint, radius


def validate_groups(value=None) -> tuple[str, ...]:
    """Validate a JSON group list into a unique, ordered tuple of non-empty strings.

    ``None`` or an empty sequence returns ``()`` (no target restriction). Rejects
    non-list/tuple containers, non-string items, blank or whitespace-padded strings,
    and duplicate entries.
    """
    if value is None:
        return ()
    if not isinstance(value, (list, tuple)):
        raise ValueError(
            f"groups must be a list/tuple of strings or None, got {type(value).__name__}"
        )
    seen: set[str] = set()
    out: list[str] = []
    for item in value:
        if type(item) is not str or not item or item != item.strip():
            raise ValueError(
                "group entries must be non-empty strings without surrounding whitespace, "
                f"got {item!r}"
            )
        if item in seen:
            raise ValueError(f"duplicate group entry: {item!r}")
        seen.add(item)
        out.append(item)
    return tuple(out)


def allows(spec, groups: tuple[str, ...]) -> bool:
    """Return True if ``spec`` is allowed by ``groups`` (empty/None means unrestricted).

    Special tokens:
    - ``"structures"``: matches only ``spec.footprint > 0``.
    - ``"mobile"``: matches only ``spec.footprint == 0``.
    - ``"water"`` / ``"land"``: matches ``spec.medium``.
    Any other token matches ``spec.group`` or ``spec.name``.
    """
    name, group, footprint, medium = _target_fields(spec)
    tokens = validate_groups(groups)
    if not tokens:
        return True
    for token in tokens:
        if token == "structures":
            if footprint > 0:
                return True
        elif token == "mobile":
            if footprint == 0:
                return True
        elif token == "water":
            if medium == "water":
                return True
        elif token == "land":
            if medium == "land":
                return True
        elif token == group or token == name:
            return True
    return False


def center_or_edge(aim, position, spec, *, mode: str = "edge") -> float:
    """Distance from ``aim`` to the target's boundary (``"edge"``) or center (``"center"``).

    When ``mode == "edge"``, the arithmetic order matches ``sim.battlefield._aim_distance``
    exactly: square structures use ``spec.footprint / 2.0`` and mobile circles use
    ``spec.radius``.
    """
    if type(mode) is not str or mode not in DISTANCE_MODES:
        raise ValueError(f"mode must be one of {DISTANCE_MODES}, got {mode!r}")
    ax, ay = _point(aim, "aim")
    px, py = _point(position, "position")
    footprint, radius = _geometry_fields(spec)
    dx = abs(px - ax)
    dy = abs(py - ay)
    if mode == "center":
        return hypot(dx, dy)
    if footprint:
        half = footprint / 2.0
        return hypot(max(0.0, dx - half), max(0.0, dy - half))
    return max(0.0, hypot(dx, dy) - radius)
