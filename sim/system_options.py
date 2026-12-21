"""Pure helpers for loading --systems JSON files and merging them into match openings."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path

from .match import openings


def _reject_constant(token):
    raise ValueError(f"invalid JSON constant in systems: {token}")


def _unique_pairs(pairs):
    data = {}
    for key, value in pairs:
        if key in data:
            raise ValueError(f"duplicate key {key!r} in systems JSON")
        data[key] = value
    return data


def _check_mapping(systems):
    if not isinstance(systems, dict):
        raise ValueError("systems must be a JSON object")
    if any(not isinstance(k, str) for k in systems):
        raise ValueError("system names must be strings")
    if "systems" in systems:
        raise ValueError("systems must map module names directly, not nest under 'systems'")
    return systems


def load(source):
    """Read a JSON object directly mapping system module names to configurations."""
    if source is None:
        return None
    text = Path(source).read_text(encoding="utf8")
    return _check_mapping(
        json.loads(text, parse_constant=_reject_constant, object_pairs_hook=_unique_pairs)
    )


def merge_openings(source, systems):
    """Return a copy of default or custom openings with top-level systems merged without overwrite."""
    if systems is None:
        return source
    extra = _check_mapping(systems)
    base = openings(source)
    if not isinstance(base, dict):
        raise ValueError("openings must contain a JSON object")
    merged = deepcopy(base)
    existing = merged.get("systems")
    if existing is not None and not isinstance(existing, dict):
        raise ValueError("openings systems must be a JSON object or null")
    if not extra:
        return merged
    current = {} if existing is None else existing
    overlap = sorted(set(current) & set(extra), key=str)
    if overlap:
        raise ValueError(f"conflicting systems already set in openings: {overlap}")
    merged["systems"] = {**current, **{k: deepcopy(v) for k, v in extra.items()}}
    return merged
