"""Multi-seat custom-army arena with arbitrary teams, heterogeneous forces, mirror and rotation.

Reuses the shared simulation kernel (World, Grid, Order, Rules, run) with no separate
combat engine. Built-in controllers rely only on public map terrain, public spawn anchors
and each seat's own View.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import nullcontext
from copy import deepcopy
import json
from math import ceil, cos, floor, hypot, isfinite, sin, sqrt, tau
from pathlib import Path
import sys
from typing import NamedTuple

from . import output as cli_output
from .combat import can_target, separation
from .formations import Formation, SHAPES
from .map import Grid
from .model import Order, Slot
from .rules import Rules, digest, integer, number
from .run import run
from .session.codec import Limits, ReplayError
from .settlement import python_path
from .world import World

SCHEMA = "sim.armies.v1"
REPORT_SCHEMA = "sim.armies.report.v1"
TACTICS = ("charge", "focus", "kite", "guard")
TERRAINS = ("auto", "open", "water", "shore", "custom")
VICTORIES = ("last_standing", "conquest", "sandbox")
_MEDIA = ("land", "water")
_Q = 1 << 28
_EDGE = 0.0625  # exact 1/16 tile margin for bit-exact horizontal reflection


class _Pt(NamedTuple):
    x: float
    y: float


def _is_point(value):
    return (
        isinstance(value, (list, tuple))
        and len(value) == 2
        and all(type(v) in (int, float) and isfinite(v) for v in value)
    )


def _point(value, label="point"):
    if not _is_point(value):
        raise ValueError(f"expected [x, y] finite numbers for {label}, got {value!r}")
    return (float(value[0]), float(value[1]))


def _quantize_x(x, width, prefer_sign=1):
    qx = round(x * _Q) / _Q
    if qx.is_integer():
        if qx <= 0:
            qx += 1 / _Q
        elif qx >= width:
            qx -= 1 / _Q
        else:
            qx += (1 if prefer_sign >= 0 else -1) / _Q
    return qx


def _quantize_point(point, width, prefer_sign=1, *, nudge_integer=True):
    x = round(point[0] * _Q) / _Q
    y = round(point[1] * _Q) / _Q
    if nudge_integer and x.is_integer():
        x = _quantize_x(x, width, prefer_sign)
    return (x, y)


def _parse_roster(value):
    """Parse a shorthand string, {kind: count} mapping, or [[kind, count], ...] pairs."""
    if value is None:
        return ()
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return ()
        pairs = []
        for part in text.split(","):
            name, sep, count = part.strip().partition(":")
            name = name.strip()
            if not name:
                raise ValueError("empty unit name in roster")
            if sep:
                raw = count.strip()
                if not raw or not (raw.isascii() and raw.lstrip("+-").isdecimal()):
                    raise ValueError(f"invalid count for {name!r}: {count!r}")
                n = int(raw)
            else:
                n = 1
            pairs.append((name, n))
    elif isinstance(value, dict):
        pairs = list(value.items())
    elif isinstance(value, (list, tuple)):
        pairs = []
        for item in value:
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                raise ValueError("roster list entries must be [kind, count] pairs")
            pairs.append((item[0], item[1]))
    else:
        raise ValueError("roster must be a string, mapping, or list of [kind, count] pairs")
    seen = set()
    out = []
    for name, count in pairs:
        if not isinstance(name, str) or not name:
            raise ValueError(f"invalid unit name {name!r}")
        if name in seen:
            raise ValueError(f"duplicate unit {name!r} in roster")
        seen.add(name)
        out.append((name, integer(count, 1)))
    return tuple(out)


def _parse_seat_pos(value):
    if value is None:
        return None
    if _is_point(value):
        return {"*": _point(value, "seat pos")}
    if isinstance(value, dict) and value and not (set(value) - set(_MEDIA)):
        return {m: _point(p, f"seat pos.{m}") for m, p in value.items()}
    raise ValueError("seat pos must be [x, y] or a non-empty mapping of 'land'/'water' to [x, y]")


def _parse_formation(value):
    if value is None:
        return None
    if isinstance(value, str):
        if value not in SHAPES:
            raise ValueError(f"unknown formation shape {value!r}; expected one of {SHAPES}")
        return dict(shape=value, spacing=1.0)
    if isinstance(value, dict):
        allowed = {"shape", "spacing"}
        unknown = set(value) - allowed
        if unknown:
            raise ValueError(f"unknown formation options: {sorted(unknown)}")
        if not value:
            raise ValueError("formation must specify shape or spacing")
        shape = value.get("shape", "line")
        if not isinstance(shape, str) or shape not in SHAPES:
            raise ValueError(f"unknown formation shape {shape!r}; expected one of {SHAPES}")
        spacing = value.get("spacing", 1.0)
        if type(spacing) not in (int, float) or not isfinite(spacing) or spacing <= 0:
            raise ValueError(f"formation spacing must be a finite number > 0, got {spacing!r}")
        return dict(shape=shape, spacing=float(spacing))
    raise ValueError("formation must be a shape name or {shape, spacing} object")


def _parse_units(rows, rules):
    if rows is None:
        return ()
    if not isinstance(rows, (list, tuple)) or not all(isinstance(r, dict) for r in rows):
        raise ValueError("seat units must be a list of objects")
    allowed = {"kind", "pos", "offset", "hp", "garrison", "foundation", "count"}
    parsed = []
    for row in rows:
        unknown = set(row) - allowed
        if unknown:
            raise ValueError(f"unknown unit fields: {sorted(unknown)}")
        kind = row.get("kind")
        if not isinstance(kind, str) or kind not in rules.types:
            raise ValueError(f"unknown unit type {kind!r}")
        spec = rules.types[kind]
        has_pos = "pos" in row and row["pos"] is not None
        has_offset = "offset" in row and row["offset"] is not None
        if has_pos and has_offset:
            raise ValueError("unit cannot specify both pos and offset")
        pos = _point(row["pos"], f"unit {kind}.pos") if has_pos else None
        offset = _point(row["offset"], f"unit {kind}.offset") if has_offset else None
        count = integer(row.get("count", 1), 1)
        if (has_pos or has_offset) and count != 1:
            raise ValueError("count > 1 is not allowed with fixed pos or offset")
        if spec.footprint and not (has_pos or has_offset):
            raise ValueError(f"structure {kind!r} requires explicit pos or offset")
        hp = row.get("hp")
        if hp is not None:
            number(hp)
            if hp <= 0:
                raise ValueError("unit hp must be > 0")
            hp = float(hp)
        garrison = integer(row.get("garrison", 0))
        if garrison > spec.garrison:
            raise ValueError(f"garrison {garrison} exceeds capacity {spec.garrison} for {kind!r}")
        foundation = row.get("foundation", False)
        if type(foundation) is not bool:
            raise ValueError("foundation must be boolean")
        if foundation and not spec.footprint:
            raise ValueError("only structures can be foundations")
        parsed.append(
            dict(
                kind=kind,
                pos=pos,
                offset=offset,
                hp=hp,
                garrison=garrison,
                foundation=foundation,
                count=count,
            )
        )
    return tuple(parsed)


def load(source):
    """Load an armies config dict from a JSON file path or copy an in-memory dict."""
    if isinstance(source, (str, Path)):
        data = json.loads(Path(source).read_text(encoding="utf8"))
    elif isinstance(source, dict):
        data = deepcopy(source)
    else:
        raise ValueError("expected a config dict or JSON file path")
    if not isinstance(data, dict):
        raise ValueError("armies config must be a JSON object")
    return data


def _parse_config(config, rules, rotation_override=None, limits=None):
    if limits is not None and not isinstance(limits, Limits):
        raise TypeError("limits must be a Limits instance")
    if not isinstance(config, dict):
        raise ValueError("armies config must be a dict")
    allowed = {"schema", "map", "seats", "limit_s", "hz", "interval", "jitter", "rotation", "victory", "systems"}
    unknown = set(config) - allowed
    if unknown:
        raise ValueError(f"unknown config options: {sorted(unknown)}")
    schema = config.get("schema", SCHEMA)
    if schema != SCHEMA:
        raise ValueError(f"expected schema {SCHEMA!r}, got {schema!r}")

    limit_s = number(config.get("limit_s", 180), 0.001)
    hz = integer(config.get("hz", 4), 1)
    if not isfinite(limit_s * hz):
        raise ValueError("limit_s * hz must be finite")
    interval = number(config.get("interval", 1.0), 0.001)
    every = ceil(interval * hz - 1e-10)
    if abs(every / hz - interval) > 1e-8:
        raise ValueError("interval must align with world tick frequency hz")
    jitter = number(config.get("jitter", 0))
    if jitter > 0.45:
        raise ValueError("jitter must be in [0, 0.45]")
    rotation = integer(config.get("rotation", 0) if rotation_override is None else rotation_override)
    victory = config.get("victory", "last_standing")
    if victory not in VICTORIES:
        raise ValueError(f"unknown victory condition {victory!r}")

    raw_seats = config.get("seats")
    if not isinstance(raw_seats, (list, tuple)) or len(raw_seats) < 2:
        raise ValueError("seats must be a list of at least two seat definitions")
    if limits is not None and len(raw_seats) > limits.entities:
        raise ReplayError("armies exceeds entity budget")
    total_entities = len(raw_seats)
    seat_allowed = {"id", "team", "age", "techs", "tactic", "roster", "units", "pos", "formation", "civ"}
    seats = []
    seen_ids = set()
    media = set()
    for row in raw_seats:
        if not isinstance(row, dict):
            raise ValueError("each seat must be an object")
        bad = set(row) - seat_allowed
        if bad:
            raise ValueError(f"unknown seat options: {sorted(bad)}")
        if "id" not in row:
            raise ValueError("each seat requires a positive integer id")
        sid = integer(row["id"], 1)
        if sid in seen_ids:
            raise ValueError(f"duplicate seat id {sid}")
        seen_ids.add(sid)
        team = row.get("team")
        if team is not None:
            team = integer(team)
        age = integer(row.get("age", 4), 1)
        civ = row.get("civ", "")
        if not isinstance(civ, str) or (civ and civ not in rules.civilizations):
            raise ValueError(f"unknown army civilization {civ!r}")
        raw_techs = row.get("techs", ())
        if not isinstance(raw_techs, (list, tuple)) or not all(isinstance(t, str) and t for t in raw_techs):
            raise ValueError("techs must be a list of technology names")
        techs = tuple(raw_techs)
        if len(set(techs)) != len(techs):
            raise ValueError("duplicate technology in seat techs")
        for t in techs:
            if t not in rules.techs:
                raise ValueError(f"unknown technology {t!r}")
            if rules.techs[t].new_age:
                raise ValueError(f"use seat age instead of age-up tech {t!r}")
        tactic = row.get("tactic", "charge")
        if tactic not in TACTICS:
            raise ValueError(f"unknown tactic {tactic!r}")
        raw_roster = row.get("roster")
        if limits is not None:
            if isinstance(raw_roster, str) and raw_roster.count(",") >= limits.entities:
                raise ReplayError("armies exceeds entity budget")
            if isinstance(raw_roster, (dict, list, tuple)) and len(raw_roster) > limits.entities:
                raise ReplayError("armies exceeds entity budget")
        roster = _parse_roster(raw_roster)
        for kind, count in roster:
            if kind not in rules.types:
                raise ValueError(f"unknown unit type {kind!r}")
            if rules.types[kind].footprint:
                raise ValueError(f"expected mobile unit in roster, got structure {kind!r}; use units")
            media.add(rules.types[kind].medium)
            if limits is not None:
                total_entities += count
                if total_entities > limits.entities:
                    raise ReplayError("armies exceeds entity budget")
        raw_units = row.get("units")
        if limits is not None and isinstance(raw_units, (list, tuple)) and len(raw_units) > limits.entities:
            raise ReplayError("armies exceeds entity budget")
        units = _parse_units(raw_units, rules)
        for u in units:
            media.add(rules.types[u["kind"]].medium)
            if limits is not None:
                per_unit = 2 if (not u["foundation"] and u["kind"] in rules.supplies) else 1
                total_entities += u["count"] * per_unit
                if total_entities > limits.entities:
                    raise ReplayError("armies exceeds entity budget")
        if not roster and not units:
            raise ValueError(f"seat {sid} must specify at least one unit in roster or units")
        pos = _parse_seat_pos(row.get("pos"))
        formation = _parse_formation(row.get("formation"))
        seats.append(
            dict(
                id=sid,
                team=team,
                age=age,
                civ=civ,
                techs=techs,
                tactic=tactic,
                roster=roster,
                units=units,
                pos=pos,
                formation=formation,
            )
        )

    sides = {Slot(s["id"], s["team"]).side for s in seats}
    if victory != "sandbox" and len(sides) < 2:
        raise ValueError("competitive modes require at least two distinct sides/teams")

    raw_map = config.get("map", {"terrain": "auto"})
    if isinstance(raw_map, list):
        map_cfg = {"terrain": "custom", "rows": raw_map}
    elif isinstance(raw_map, dict):
        map_cfg = dict(raw_map)
    else:
        raise ValueError("map must be a dict or list of row strings")
    map_allowed = {"terrain", "width", "height", "water_y", "spacing", "rows"}
    bad_map = set(map_cfg) - map_allowed
    if bad_map:
        raise ValueError(f"unknown map options: {sorted(bad_map)}")

    rows = map_cfg.get("rows")
    terrain = map_cfg.get("terrain", "custom" if rows is not None else "auto")
    if terrain not in TERRAINS:
        raise ValueError(f"unknown terrain {terrain!r}")
    if rows is not None:
        if terrain != "custom":
            raise ValueError("rows can only be used with custom terrain")
        if any(k in map_cfg for k in ("width", "height", "water_y")):
            raise ValueError("custom map rows cannot be combined with width, height, or water_y")
        if not isinstance(rows, (list, tuple)) or not rows or not isinstance(rows[0], str) or not rows[0]:
            raise ValueError("map must be rectangular with '.', '~' or '#'")
        if limits is not None:
            limits.grid(len(rows[0]), len(rows))
        grid_preview = Grid(rows)
        rows = grid_preview.rows
        width = height = water_y = None
    else:
        if terrain == "custom":
            raise ValueError("custom terrain requires rows")
        width = integer(map_cfg["width"], 1) if "width" in map_cfg and map_cfg["width"] is not None else None
        height = integer(map_cfg["height"], 1) if "height" in map_cfg and map_cfg["height"] is not None else None
        water_y = (
            integer(map_cfg["water_y"], 1)
            if "water_y" in map_cfg and map_cfg["water_y"] is not None
            else None
        )
        if terrain == "auto":
            terrain = "shore" if len(media) > 1 else ("water" if "water" in media else "open")
        if terrain != "shore" and water_y is not None:
            raise ValueError("water_y is only valid for shore terrain")
        if terrain == "open" and "water" in media:
            raise ValueError("water units cannot spawn on open land map")
        if terrain == "water" and "land" in media:
            raise ValueError("land units cannot spawn on water map")
    spacing = (
        number(map_cfg["spacing"], 1)
        if "spacing" in map_cfg and map_cfg["spacing"] is not None
        else None
    )

    return dict(
        schema=SCHEMA,
        map=dict(
            terrain=terrain,
            rows=rows,
            width=width,
            height=height,
            water_y=water_y,
            spacing=spacing,
        ),
        seats=tuple(seats),
        limit_s=limit_s,
        hz=hz,
        interval=interval,
        jitter=jitter,
        rotation=rotation,
        victory=victory,
        media=frozenset(media),
        systems=config.get("systems"),
    )


def _export_config(parsed):
    m = parsed["map"]
    if m["terrain"] == "custom":
        map_doc = dict(terrain="custom", rows=list(m["rows"]))
    else:
        map_doc = dict(terrain=m["terrain"])
        for k in ("width", "height", "water_y", "spacing"):
            if m[k] is not None:
                map_doc[k] = m[k]
    seats_doc = []
    for s in parsed["seats"]:
        row = dict(
            id=s["id"],
            team=s["team"],
            age=s["age"],
            techs=list(s["techs"]),
            tactic=s["tactic"],
        )
        if s["civ"]:
            row["civ"] = s["civ"]
        if s["roster"]:
            row["roster"] = [[k, n] for k, n in s["roster"]]
        if s["units"]:
            units_doc = []
            for u in s["units"]:
                item = dict(kind=u["kind"])
                if u["pos"] is not None:
                    item["pos"] = list(u["pos"])
                if u["offset"] is not None:
                    item["offset"] = list(u["offset"])
                if u["hp"] is not None:
                    item["hp"] = u["hp"]
                if u["garrison"]:
                    item["garrison"] = u["garrison"]
                if u["foundation"]:
                    item["foundation"] = True
                if u["count"] != 1:
                    item["count"] = u["count"]
                units_doc.append(item)
            row["units"] = units_doc
        if s["pos"] is not None:
            if "*" in s["pos"]:
                row["pos"] = list(s["pos"]["*"])
            else:
                row["pos"] = {k: list(v) for k, v in s["pos"].items()}
        if s["formation"] is not None:
            row["formation"] = dict(s["formation"])
        seats_doc.append(row)
    return dict(
        schema=SCHEMA,
        map=map_doc,
        seats=seats_doc,
        limit_s=parsed["limit_s"],
        hz=parsed["hz"],
        interval=parsed["interval"],
        jitter=parsed["jitter"],
        rotation=parsed["rotation"],
        victory=parsed["victory"],
        **({"systems": deepcopy(parsed["systems"])} if parsed["systems"] is not None else {}),
    )


def _formation_queue(seat, rules):
    """Return auto-placed mobile units grouped by medium, preserving roster order."""
    groups = {"land": [], "water": []}
    for kind, count in seat["roster"]:
        m = rules.types[kind].medium
        groups[m].extend([(kind, None, 0)] * count)
    for u in seat["units"]:
        if u["pos"] is None and u["offset"] is None:
            m = rules.types[u["kind"]].medium
            groups[m].extend([(u["kind"], u["hp"], u["garrison"])] * u["count"])
    return groups


def _formation_metrics_from_stats(count, max_r, jitter):
    if not count:
        return 0.0, 1.1, 1, 0
    step = max(1.1, 2 * max_r + 2 * jitter + 0.06)
    files = max(1, ceil(sqrt(count * 2)))
    depths = ceil(count / files)
    half_x = (depths - 1) * step / 2 + max_r + jitter + 0.6
    half_y = (files - 1) * step / 2 + max_r + jitter + 0.6
    return max(half_x, half_y), step, files, depths


def _formation_metrics(entries, spec_of, jitter):
    if not entries:
        return 0.0, 1.1, 1, 0
    max_r = max(spec_of(k).radius for k, _, _ in entries)
    return _formation_metrics_from_stats(len(entries), max_r, jitter)


def _starting_specs(seat, rules):
    """Resolve kinds as ``World`` will spawn them, before the map (and World) exist."""
    faction = rules.civilizations.get(seat["civ"])
    triggers = dict(faction.on_research) if faction else {}
    ages = sorted((t for t in rules.techs.values() if 0 < t.new_age <= seat["age"]),
                  key=lambda t: (t.new_age, t.name))
    techs = [t.name for t in ages if t.upgrades or t.changes or t.effects or t.rates
             or t.supplies or t.name in triggers]
    types, _, _, _, aliases, _ = rules.profile(seat["civ"], (*techs, *seat["techs"]))
    return lambda kind: types[aliases.get(kind, kind)]


def _seat_medium_stats(seat, rules):
    spec_of = _starting_specs(seat, rules)
    counts = {"land": 0, "water": 0}
    max_r = {"land": 0.0, "water": 0.0}
    for kind, count in seat["roster"]:
        spec = spec_of(kind)
        counts[spec.medium] += count
        max_r[spec.medium] = max(max_r[spec.medium], spec.radius)
    for u in seat["units"]:
        if u["pos"] is None and u["offset"] is None:
            spec = spec_of(u["kind"])
            counts[spec.medium] += u["count"]
            max_r[spec.medium] = max(max_r[spec.medium], spec.radius)
    return counts, max_r


def _nearest_open(grid, point, medium, avoid=frozenset(), facing=1):
    """Find the closest open cell center for medium using mirror-symmetric tie breaks."""
    x0, y0 = point
    best = None
    best_key = None
    for y in range(grid.height):
        for x in range(grid.width):
            if (x, y) in avoid or not grid.open(x, y, medium):
                continue
            cx, cy = x + 0.5, y + 0.5
            key = (hypot(cx - x0, cy - y0), (cx - x0) * facing, cy - y0)
            if best_key is None or key < best_key:
                best_key = key
                best = (cx, cy)
    return best


def _build_grid_and_anchors(parsed, rules, limits=None):
    """Build canonical (un-reversed) Grid and per-seat public anchors (after rotation)."""
    mcfg = parsed["map"]
    seats = parsed["seats"]
    n = len(seats)
    jitter = parsed["jitter"]

    stats = [_seat_medium_stats(s, rules) for s in seats]
    land_r = max(
        (_formation_metrics_from_stats(c["land"], r["land"], jitter)[0] for c, r in stats),
        default=0.0,
    )
    water_r = max(
        (_formation_metrics_from_stats(c["water"], r["water"], jitter)[0] for c, r in stats),
        default=0.0,
    )
    max_r = max(land_r, water_r, 1.5)
    margin = max(6, ceil(max_r) + 3)

    # Track explicit point extents in case auto-sizing needs to enclose fixed coordinates.
    ext_x, ext_y = 0.0, 0.0
    for s in seats:
        if s["pos"]:
            for px, py in s["pos"].values():
                ext_x = max(ext_x, px + margin)
                ext_y = max(ext_y, py + margin)
        for u in s["units"]:
            if u["pos"] is not None:
                pad = max(2.0, rules.types[u["kind"]].footprint / 2 + 1.0)
                ext_x = max(ext_x, u["pos"][0] + pad)
                ext_y = max(ext_y, u["pos"][1] + pad)

    def _ceil_dim(value):
        if not isfinite(value):
            if limits is not None:
                raise ReplayError("map exceeds cell budget")
            raise ValueError("map dimensions overflow")
        return ceil(value)

    terrain = mcfg["terrain"]
    if terrain == "custom":
        if limits is not None:
            limits.grid(len(mcfg["rows"][0]), len(mcfg["rows"]))
        grid0 = Grid(mcfg["rows"])
    elif terrain == "shore":
        default_spacing = max(14, ceil(2 * max_r + 6))
        spacing = mcfg["spacing"] if mcfg["spacing"] is not None else default_spacing
        default_w = max(2 * margin + _ceil_dim((n - 1) * spacing), _ceil_dim(ext_x))
        if default_w % 2:
            default_w += 1
        half_land = max(8, ceil(land_r) + 4)
        half_water = max(8, ceil(water_r) + 4)
        width = mcfg["width"] if mcfg["width"] is not None else default_w
        if mcfg["height"] is not None:
            height = mcfg["height"]
            water_y = mcfg["water_y"] if mcfg["water_y"] is not None else height // 2
        else:
            water_y = mcfg["water_y"] if mcfg["water_y"] is not None else half_land
            height = max(water_y + half_water, _ceil_dim(ext_y))
        if limits is not None:
            limits.grid(width, height)
        if not 1 <= water_y < height:
            raise ValueError("shore terrain requires 1 <= water_y < height")
        grid0 = Grid.plain(width, height, water_y=water_y)
    else:
        default_spacing = max(14, ceil(2 * max_r + 6))
        spacing = mcfg["spacing"] if mcfg["spacing"] is not None else default_spacing
        if n == 2:
            radius = spacing / 2
            auto_w = max(2 * _ceil_dim(radius + margin), _ceil_dim(ext_x))
            auto_h = max(2 * margin + 4, _ceil_dim(ext_y))
        else:
            radius = spacing / (2 * sin(tau / (2 * n)))
            side = max(2 * (_ceil_dim(radius) + margin), _ceil_dim(ext_x), _ceil_dim(ext_y))
            auto_w = auto_h = side
        if auto_w % 2:
            auto_w += 1
        if auto_h % 2:
            auto_h += 1
        width = mcfg["width"] if mcfg["width"] is not None else auto_w
        height = mcfg["height"] if mcfg["height"] is not None else auto_h
        if limits is not None:
            limits.grid(width, height)
        grid0 = Grid.plain(width, height, water_y=0 if terrain == "water" else None)

    queues = [_formation_queue(s, rules) for s in seats]

    W, H = grid0.width, grid0.height
    cx, cy = W / 2, H / 2

    # Generate geometric default slots for each seat index 0..n-1.
    default_slots = []
    if terrain == "shore":
        wy = sum(1 for row in grid0.rows if row[0] == ".")
        land_y = wy / 2
        water_ay = wy + (H - wy) / 2
        if mcfg["spacing"] is not None:
            span = (n - 1) * mcfg["spacing"]
            start_x = cx - span / 2
            xs = [start_x + i * mcfg["spacing"] for i in range(n)]
        else:
            pad = min(margin, max(1.5, W / (n + 1)))
            usable = max(0.0, W - 2 * pad)
            xs = [cx - usable / 2 + usable * i / (n - 1) for i in range(n)]
        for x in xs:
            default_slots.append(
                {
                    "land": _quantize_point((x, land_y), W, 1 if x <= cx else -1),
                    "water": _quantize_point((x, water_ay), W, 1 if x <= cx else -1),
                }
            )
    elif terrain in ("open", "water"):
        medium = "water" if terrain == "water" else "land"
        if mcfg["spacing"] is not None:
            rx = ry = mcfg["spacing"] / 2 if n == 2 else mcfg["spacing"] / (2 * sin(tau / (2 * n)))
        else:
            avail_x = max(1.0, cx - min(margin, max(1.5, W / 5)))
            avail_y = max(1.0, cy - min(margin, max(1.5, H / 5)))
            rx = avail_x
            ry = avail_y if n > 2 else 0.0
        for i in range(n):
            theta = i * tau / n
            px = cx - rx * cos(theta)
            py = cy + ry * sin(theta)
            qpt = _quantize_point((px, py), W, 1 if px <= cx else -1)
            default_slots.append({medium: qpt})
    else:
        # Custom terrain: compute ring candidates snapped to open tiles per medium.
        used_cells = {"land": set(), "water": set()}
        rx = max(1.0, cx * 0.6)
        ry = max(1.0, cy * 0.6)
        for i in range(n):
            theta = i * tau / n
            raw_pt = (cx - rx * cos(theta), cy + ry * sin(theta))
            slot_map = {}
            for medium in _MEDIA:
                snap = _nearest_open(grid0, raw_pt, medium, used_cells[medium], 1 if raw_pt[0] <= cx else -1)
                if snap is not None:
                    slot_map[medium] = snap
                    used_cells[medium].add((floor(snap[0]), floor(snap[1])))
            default_slots.append(slot_map)

    # Resolve each seat's canonical base anchor before rotation.
    base_slots = []
    for i, s in enumerate(seats):
        seat_media = {rules.types[k].medium for k, _ in s["roster"]} | {
            rules.types[u["kind"]].medium for u in s["units"]
        }
        explicit_pos = s["pos"]
        fixed_units = [u for u in s["units"] if u["pos"] is not None]
        if explicit_pos is not None:
            resolved = {}
            if "*" in explicit_pos:
                pt = explicit_pos["*"]
                if not grid0.contains(pt):
                    raise ValueError(f"seat {s['id']} pos {pt} is outside map")
                cell = grid0.rows[floor(pt[1])][floor(pt[0])]
                if cell == "#":
                    raise ValueError(f"seat {s['id']} pos {pt} is on blocked terrain")
                pt_medium = "land" if cell == "." else "water"
                if len(seat_media) == 1 and pt_medium not in seat_media:
                    raise ValueError(f"seat {s['id']} pos {pt} does not match unit medium")
                resolved[pt_medium] = pt
                for m in seat_media:
                    if m not in resolved:
                        snap = _nearest_open(grid0, pt, m, facing=1 if pt[0] <= cx else -1)
                        if snap is None:
                            raise ValueError(f"no {m} terrain available near seat {s['id']} pos")
                        resolved[m] = snap
            else:
                for m, pt in explicit_pos.items():
                    if not grid0.contains(pt) or not grid0.allows(pt, m):
                        raise ValueError(f"seat {s['id']} {m} pos {pt} is not on valid {m} terrain")
                    resolved[m] = pt
                for m in seat_media:
                    if m not in resolved:
                        ref = next(iter(resolved.values()))
                        snap = _nearest_open(grid0, ref, m, facing=1 if ref[0] <= cx else -1)
                        if snap is None:
                            raise ValueError(f"no {m} terrain available for seat {s['id']}")
                        resolved[m] = snap
            base_slots.append(resolved)
        elif not queues[i]["land"] and not queues[i]["water"] and not any(
            u["offset"] is not None for u in s["units"]
        ):
            # Seat has only fixed-position units: derive public anchor from their centroid.
            by_m = {"land": [], "water": []}
            for u in fixed_units:
                by_m[rules.types[u["kind"]].medium].append(u["pos"])
            resolved = {}
            for m, pts in by_m.items():
                if pts:
                    avg = (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))
                    resolved[m] = _quantize_point(avg, W, 1 if avg[0] <= cx else -1)
            base_slots.append(resolved)
        else:
            slot_map = dict(default_slots[i])
            for m in seat_media:
                if m not in slot_map or not grid0.contains(slot_map[m]) or not grid0.allows(slot_map[m], m):
                    raise ValueError(f"cannot find valid default {m} spawn for seat {s['id']}")
            base_slots.append(slot_map)

    # Apply cyclic rotation across seat anchor slots.
    rot = parsed["rotation"] % n
    if rot:
        if any(u["pos"] is not None for s in seats for u in s["units"]):
            raise ValueError("cannot rotate seats that have fixed-position units; use seat pos/offset or roster")
        assigned = [base_slots[(i + rot) % n] for i in range(n)]
    else:
        assigned = base_slots

    anchors = {}
    for s, slot_map in zip(seats, assigned):
        seat_media = {rules.types[k].medium for k, _ in s["roster"]} | {
            rules.types[u["kind"]].medium for u in s["units"]
        }
        resolved = {}
        for m in seat_media:
            if m in slot_map and grid0.contains(slot_map[m]) and grid0.allows(slot_map[m], m):
                resolved[m] = slot_map[m]
            elif slot_map:
                ref = next(iter(slot_map.values()))
                snap = _nearest_open(grid0, ref, m, facing=1 if ref[0] <= cx else -1)
                if snap is None:
                    raise ValueError(f"rotated anchor for seat {s['id']} has no {m} terrain")
                resolved[m] = snap
            else:
                raise ValueError(f"no valid anchor for seat {s['id']}")
        anchors[s["id"]] = resolved

    return grid0, anchors, queues


def _anchor_center_x(slot_map):
    pts = list(slot_map.values())
    return sum(p[0] for p in pts) / len(pts)


def _overlaps_mobile(pos, radius, placed_mobile):
    x, y = pos
    for ox, oy, r in placed_mobile:
        if hypot(x - ox, y - oy) < radius + r - 1e-9:
            return True
    return False


def _place_formation(grid0, seat_id, entries, anchor, facing0, spec_of, jitter, rng, placed_mobile, blocked_tiles):
    """Place mobile units around anchor in canonical frame with exact mirror symmetry and no overlap.

    ``spec_of`` resolves a requested kind to the seat's effective (upgraded) definition.
    """
    if not entries:
        return []
    W = grid0.width
    _, step, files, depths = _formation_metrics(entries, spec_of, jitter)
    ax, ay = anchor
    results = []
    local_placed = list(placed_mobile)
    # Build deterministic mirror-symmetric fallback cell list lazily if needed.
    fallback = None

    def legal(pt, radius, medium):
        if not grid0.contains(pt):
            return False
        cell = (floor(pt[0]), floor(pt[1]))
        if cell in blocked_tiles or not grid0.open(cell[0], cell[1], medium):
            return False
        return not _overlaps_mobile(pt, radius, local_placed)

    for idx, (kind, hp, garrison) in enumerate(entries):
        spec = spec_of(kind)
        medium = spec.medium
        depth, member = divmod(idx, files)
        size = min(files, len(entries) - depth * files)
        dx_local = ((depths - 1) / 2 - depth) * step
        dy_local = (member - (size - 1) / 2) * step
        px = ax + facing0 * dx_local
        py = ay + dy_local
        if jitter:
            px += facing0 * rng.uniform(-jitter, jitter)
            py += rng.uniform(-jitter, jitter)
        candidate = _quantize_point((px, py), W, facing0)
        if not legal(candidate, spec.radius, medium):
            if fallback is None:
                rad = max(6, ceil(sqrt(len(entries)) * step) + 4)
                cells = []
                for y in range(max(0, floor(ay - rad)), min(grid0.height, ceil(ay + rad) + 1)):
                    for x in range(max(0, floor(ax - rad)), min(grid0.width, ceil(ax + rad) + 1)):
                        if (x, y) not in blocked_tiles and grid0.open(x, y, medium):
                            cx, cy = x + 0.5, y + 0.5
                            d = hypot(cx - ax, cy - ay)
                            if d <= rad:
                                cells.append((d, (cx - ax) * facing0, cy - ay, cx, cy))
                cells.sort()
                fallback = [(c[3], c[4]) for c in cells]
            chosen = None
            for fx, fy in fallback:
                cand = _quantize_point((fx, fy), W, facing0)
                if legal(cand, spec.radius, medium):
                    chosen = cand
                    break
            if chosen is None:
                raise ValueError(
                    f"cannot place {kind!r} for seat {seat_id} without overlap or illegal terrain"
                )
            candidate = chosen
        local_placed.append((candidate[0], candidate[1], spec.radius))
        results.append((kind, candidate, hp, garrison, False))
    placed_mobile.extend(local_placed[len(placed_mobile):])
    return results


class _ArmyController:
    """Fog-of-war compliant tactical controller using only public terrain, public anchors, and View."""

    def __init__(self, grid_rows, rules, tactic, waypoints, facing, formation=None):
        self.grid = Grid(grid_rows)
        self.rules = rules
        self.tactic = tactic
        self.waypoints = {m: tuple(pts) for m, pts in waypoints.items()}
        self.facing = facing
        self.formation = None if formation is None else dict(formation)
        self.cursor = {m: 0 for m in _MEDIA}
        self._profile_key = None
        self._own_types = None
        self._formations = {m: None for m in _MEDIA}
        self._march_target = {m: None for m in _MEDIA}
        self._marching = {m: frozenset() for m in _MEDIA}

    def _own_types_for(self, view):
        key = (view.civ, view.techs)
        if key != self._profile_key:
            self._own_types = self.rules.profile(*key)[0]
            self._profile_key = key
        return self._own_types

    def _active_rally(self, medium, own_units, visible_enemies, own_types, waiting=frozenset()):
        pts = self.waypoints.get(medium)
        if not pts:
            return None
        idx = self.cursor[medium] % len(pts)
        target = pts[idx]
        if len(pts) > 1 and not visible_enemies:
            for u in own_units:
                s = own_types[u.kind]
                if s.medium != medium or not s.speed:
                    continue
                d = hypot(u.pos[0] - target[0], u.pos[1] - target[1])
                if d <= max(2.5, s.sight * 0.55) or (
                    u.id not in waiting and u.order.verb == "guard" and d <= max(4.0, s.sight)
                ):
                    idx = (idx + 1) % len(pts)
                    self.cursor[medium] = idx
                    target = pts[idx]
                    break
        return target

    def _kite_point(self, u, nearest, spec):
        dx = u.pos[0] - nearest.pos[0]
        dy = u.pos[1] - nearest.pos[1]
        d = hypot(dx, dy)
        if d <= 0.01:
            return None
        W, H = self.grid.width, self.grid.height
        for dist_step in (2.0, 1.0):
            x = min(W - _EDGE, max(_EDGE, u.pos[0] + dx * dist_step / d))
            y = min(H - _EDGE, max(_EDGE, u.pos[1] + dy * dist_step / d))
            pt = _quantize_point((x, y), W, self.facing)
            if self.grid.contains(pt) and self.grid.allows(pt, spec.medium):
                return pt
        return None

    def _cross_medium_engageable(self, target_pos, spec, target_footprint=0):
        if spec.reach < 1 and not target_footprint:
            return False
        tx, ty = target_pos
        span = spec.reach + (0.0 if spec.footprint else spec.radius) + (
            target_footprint / 2 if target_footprint else 0.5
        ) + 0.5
        x0 = max(0, floor(tx - span) - 1)
        x1 = min(self.grid.width - 1, ceil(tx + span))
        y0 = max(0, floor(ty - span) - 1)
        y1 = min(self.grid.height - 1, ceil(ty + span))
        r2 = span * span
        for gy in range(y0, y1 + 1):
            for gx in range(x0, x1 + 1):
                if self.grid.open(gx, gy, spec.medium):
                    dx = (gx + 0.5) - tx
                    dy = (gy + 0.5) - ty
                    if dx * dx + dy * dy <= r2:
                        return True
        return False

    def _stationary_action(self, u, s, pool):
        public_types = self.rules.types
        action = Order(u.id, "guard")
        if not s.speed and self.tactic in ("focus", "kite") and pool and s.attack:
            # Armed stationary structures may focus-fire an enemy already within weapon range.
            in_range = []
            for c in pool:
                cs = public_types[c.kind]
                d = separation(_Pt(*u.pos), _Pt(*c.pos), s, cs)
                if s.minimum <= d <= s.reach + 1e-8:
                    in_range.append((d, c))
            if in_range:
                _, best = min(
                    in_range,
                    key=lambda item: (
                        0 if (public_types[item[1].kind].attack > 0 or not public_types[item[1].kind].footprint) else 1,
                        item[1].hp,
                        item[0],
                        item[1].id,
                    ),
                )
                action = Order(u.id, "attack", best.id)
        return action

    def _tactical_action(self, u, s, view, pool, mem, rally, *, reset_assault=False):
        public_types = self.rules.types
        if self.tactic != "charge" and pool and s.attack:
            def dist_to(o):
                return hypot(o.pos[0] - u.pos[0], o.pos[1] - u.pos[1])

            def target_key(c):
                cs = public_types[c.kind]
                if s.group == "siege":
                    priority = 0 if cs.footprint else 1
                else:
                    priority = 0 if (cs.attack > 0 or not cs.footprint) else 1
                d = dist_to(c)
                return (priority, max(0.0, d - s.reach - 1.0), c.hp, d, c.id)

            target = min(pool, key=target_key)
            action = Order(u.id, "attack", target.id)
            if self.tactic == "kite" and s.reach > 1 and u.ready > view.tick:
                nearest = min(pool, key=lambda c: (dist_to(c), c.id))
                if 0.01 < dist_to(nearest) < s.reach:
                    retreat = self._kite_point(u, nearest, s)
                    if retreat is not None:
                        action = Order(u.id, "move", point=retreat)
            return action
        if pool:
            if u.order.verb == "assault" and not reset_assault:
                return u.order
            nearest = min(
                pool,
                key=lambda c: (hypot(c.pos[0] - u.pos[0], c.pos[1] - u.pos[1]), c.id),
            )
            dest = nearest.pos
            if not self.grid.allows(dest, s.medium):
                dest = _nearest_open(self.grid, dest, s.medium, facing=self.facing) or rally
            return (
                Order(u.id, "assault", point=_quantize_point(dest, self.grid.width, self.facing))
                if dest is not None
                else Order(u.id, "guard")
            )
        if mem:
            best_mem = min(
                mem,
                key=lambda c: (-c.tick, hypot(c.pos[0] - u.pos[0], c.pos[1] - u.pos[1]), c.id),
            )
            dest = best_mem.pos
            if not self.grid.allows(dest, s.medium):
                dest = _nearest_open(self.grid, dest, s.medium, facing=self.facing) or rally
            return (
                Order(u.id, "assault", point=_quantize_point(dest, self.grid.width, self.facing))
                if dest is not None
                else Order(u.id, "guard")
            )
        if rally is not None:
            return Order(u.id, "assault", point=rally)
        return Order(u.id, "guard")

    def __call__(self, view):
        python_path("controller:armies")
        public_types = self.rules.types
        own_types = self._own_types_for(view)
        enemies = [c for c in view.visible if c.owner not in view.allies]
        remembered = [c for c in view.memory if c.owner not in view.allies]
        pool_cache = {}
        mem_cache = {}

        def target_pools(spec):
            key = (spec.medium, spec.reach >= 1)
            if key not in pool_cache:
                pool_cache[key] = [
                    c for c in enemies if can_target(spec, public_types[c.kind])
                ]
                mem_cache[key] = [
                    c for c in remembered if can_target(spec, public_types[c.kind])
                ]
            return pool_cache[key], mem_cache[key]

        if self.formation is None:
            rally_cache = {}
            for u in view.own:
                if u.inside or not u.finished:
                    continue
                s = own_types[u.kind]
                pool, mem = target_pools(s)

                if self.tactic == "guard" or not s.speed:
                    action = self._stationary_action(u, s, pool)
                    if u.order != action:
                        yield action
                    continue

                if s.medium not in rally_cache:
                    rally_cache[s.medium] = self._active_rally(s.medium, view.own, pool, own_types)
                rally = rally_cache[s.medium]
                action = self._tactical_action(u, s, view, pool, mem, rally)
                if u.order != action:
                    yield action
            return

        # Formation-enabled mode: stationary/guard units keep tactical defense; mobile units
        # march in per-medium Formations and hand off to real tactics on arrival or contact.
        mobile_by_medium = {m: [] for m in _MEDIA}
        unit_pool = {}
        unit_mem = {}
        cross_cache = {}

        def engageable(contact, spec):
            cs = public_types[contact.kind]
            if cs.medium == spec.medium:
                return True
            ckey = (contact.pos, spec.medium, spec.reach, spec.radius, cs.footprint)
            if ckey not in cross_cache:
                cross_cache[ckey] = self._cross_medium_engageable(contact.pos, spec, cs.footprint)
            return cross_cache[ckey]

        for u in view.own:
            if u.inside or not u.finished:
                continue
            s = own_types[u.kind]
            pool, mem = target_pools(s)
            if self.tactic == "guard" or not s.speed:
                action = self._stationary_action(u, s, pool)
                if u.order != action:
                    yield action
                continue
            mobile_by_medium[s.medium].append(u)
            unit_pool[u.id] = [c for c in pool if engageable(c, s)]
            unit_mem[u.id] = [c for c in mem if engageable(c, s)]

        if self.tactic == "guard":
            return

        for medium in _MEDIA:
            group = mobile_by_medium[medium]
            if not group:
                self._formations[medium] = None
                self._march_target[medium] = None
                self._marching[medium] = frozenset()
                continue

            any_visible = any(bool(unit_pool[u.id]) for u in group)
            prev_form = self._formations[medium]
            prev_waiting = prev_form.waiting if prev_form is not None else frozenset()
            rally = self._active_rally(medium, view.own, any_visible, own_types, waiting=prev_waiting)

            if rally is None:
                marching = []
                tactical = list(group)
            else:
                marching = [u for u in group if not unit_pool[u.id] and not unit_mem[u.id]]
                tactical = [u for u in group if unit_pool[u.id] or unit_mem[u.id]]

            prev_marching = self._marching[medium]
            arrived_hold = []

            if marching:
                marching_ids = [u.id for u in marching]
                form = self._formations[medium]
                if (
                    form is not None
                    and self._march_target[medium] == rally
                    and set(form.members) == set(marching_ids)
                    and form.arrived(view)
                ):
                    pts = self.waypoints.get(medium, ())
                    if len(pts) > 1:
                        idx = (self.cursor[medium] + 1) % len(pts)
                        self.cursor[medium] = idx
                        rally = pts[idx]
                        form.set_destination(rally)
                        self._march_target[medium] = rally
                    else:
                        arrived_hold = marching
                        marching = []
                        self._formations[medium] = None
                        self._march_target[medium] = None
                        self._marching[medium] = frozenset()

                if marching:
                    if form is None:
                        form = Formation(
                            self.rules,
                            self.grid.rows,
                            marching_ids,
                            rally,
                            shape=self.formation["shape"],
                            verb="assault",
                            spacing=self.formation["spacing"],
                            facing=self.facing,
                        )
                        self._formations[medium] = form
                        self._march_target[medium] = rally
                    elif self._march_target[medium] != rally:
                        form.set_destination(rally)
                        self._march_target[medium] = rally
                    for cmd in form.update(view, actors=marching_ids):
                        yield cmd
                    self._marching[medium] = frozenset(marching_ids)
            else:
                self._formations[medium] = None
                self._march_target[medium] = None
                self._marching[medium] = frozenset()

            for u in arrived_hold:
                action = Order(u.id, "guard")
                if u.order != action:
                    yield action

            for u in tactical:
                s = own_types[u.kind]
                action = self._tactical_action(
                    u,
                    s,
                    view,
                    unit_pool[u.id],
                    unit_mem[u.id],
                    rally,
                    reset_assault=(u.id in prev_marching),
                )
                if u.order != action:
                    yield action


def _build_waypoints(grid0, anchors0, seats, slots_by_id, facing0_by_id, reverse):
    """Build mirror-symmetric public patrol waypoints per seat from public anchors and map center."""
    W, H = grid0.width, grid0.height
    center = (W / 2, H / 2)
    waypoints_by_seat = {}
    for s in seats:
        sid = s["id"]
        my_side = slots_by_id[sid].side
        my_anchors = anchors0[sid]
        my_center_x = _anchor_center_x(my_anchors)
        my_center_y = sum(p[1] for p in my_anchors.values()) / len(my_anchors)
        f0 = facing0_by_id[sid]

        per_medium = {}
        for medium in _MEDIA:
            home = my_anchors.get(medium, (my_center_x, my_center_y))

            def resolve_pt(anchor_map):
                if medium in anchor_map and grid0.allows(anchor_map[medium], medium):
                    return anchor_map[medium]
                ref = next(iter(anchor_map.values()))
                return _nearest_open(grid0, ref, medium, facing=f0)

            rivals = []
            allies = []
            for other in seats:
                oid = other["id"]
                if oid == sid:
                    continue
                pt = resolve_pt(anchors0[oid])
                if pt is None:
                    continue
                d = hypot(pt[0] - home[0], pt[1] - home[1])
                entry = (d, (pt[0] - home[0]) * f0, pt[1] - home[1], oid, pt)
                if slots_by_id[oid].side != my_side:
                    rivals.append(entry)
                else:
                    allies.append(entry)
            rivals.sort()
            allies.sort()

            ordered = [e[4] for e in rivals] + [e[4] for e in allies]
            mid_pt = center if grid0.allows(center, medium) else _nearest_open(grid0, center, medium, facing=f0)
            if mid_pt is not None:
                ordered.append(mid_pt)
            home_pt = resolve_pt(my_anchors)
            if home_pt is not None:
                ordered.append(home_pt)

            dedup = []
            for pt in ordered:
                qpt = _quantize_point(pt, W, f0)
                final_pt = (W - qpt[0], qpt[1]) if reverse else qpt
                if not dedup or all(hypot(final_pt[0] - q[0], final_pt[1] - q[1]) > 0.5 for q in dedup):
                    dedup.append(final_pt)
            per_medium[medium] = dedup
        waypoints_by_seat[sid] = per_medium
    return waypoints_by_seat


def _setup_internal(
    config, *, seed=0, rules=None, reverse=False, trace=False, rotation=None, limits=None
):
    if type(reverse) is not bool or type(trace) is not bool:
        raise ValueError("reverse and trace must be boolean")
    integer(seed)
    rules = rules or Rules.load()
    parsed = _parse_config(config, rules, rotation_override=rotation, limits=limits)
    grid0, anchors0, queues = _build_grid_and_anchors(parsed, rules, limits=limits)
    W = grid0.width
    cx = W / 2
    seats = parsed["seats"]

    facing0_by_id = {}
    slots = []
    for s in seats:
        sid = s["id"]
        ax = _anchor_center_x(anchors0[sid])
        f0 = 1 if ax <= cx else -1
        facing0_by_id[sid] = f0
        facing = -f0 if reverse else f0
        slots.append(Slot(sid, team=s["team"], age=s["age"], civ=s["civ"],
                          techs=s["techs"], facing=facing))

    grid_rows = tuple(row[::-1] for row in grid0.rows) if reverse else grid0.rows
    world_grid = Grid(grid_rows)
    w = World(
        world_grid,
        slots,
        seed=seed,
        rules=rules,
        hz=parsed["hz"],
        limit_s=parsed["limit_s"],
        victory=parsed["victory"],
        trace=trace,
        systems=parsed["systems"],
    )

    # Plan all spawns in canonical (reverse=False) frame so reverse=True is bit-exact.
    blocked_tiles = set()
    placed_mobile = []
    planned = []  # (seat_id, kind, canonical_pos, hp, garrison, foundation)

    # Phase 1: Structures (footprint > 0) first so mobile units cannot overlap them.
    for s in seats:
        sid = s["id"]
        f0 = facing0_by_id[sid]
        player = w.players[sid]
        p_types = player.types
        for u in s["units"]:
            resolved_kind = player.aliases.get(u["kind"], u["kind"])
            spec = p_types[resolved_kind]
            if not spec.footprint:
                continue
            if u["pos"] is not None:
                cpos = u["pos"]
            else:
                anchor = anchors0[sid][spec.medium]
                cpos = (anchor[0] + f0 * u["offset"][0], anchor[1] + u["offset"][1])
            if not grid0.contains(cpos):
                raise ValueError(f"structure {u['kind']!r} at {cpos} is outside map")
            tiles = grid0.footprint(cpos, spec.dimensions)
            for tx, ty in tiles:
                if (tx, ty) in blocked_tiles or not grid0.open(tx, ty, spec.medium):
                    raise ValueError(f"illegal or overlapping structure {u['kind']!r} at {cpos}")
            if u["hp"] is not None and not 0 < u["hp"] <= spec.hp:
                raise ValueError(f"invalid hp {u['hp']} for {u['kind']!r} (max {spec.hp})")
            blocked_tiles.update(tiles)
            planned.append((sid, u["kind"], cpos, u["hp"], u["garrison"], u["foundation"]))

    # Phase 2: Explicit fixed / offset mobile units.
    for s in seats:
        sid = s["id"]
        f0 = facing0_by_id[sid]
        player = w.players[sid]
        p_types = player.types
        for u in s["units"]:
            resolved_kind = player.aliases.get(u["kind"], u["kind"])
            spec = p_types[resolved_kind]
            if spec.footprint or (u["pos"] is None and u["offset"] is None):
                continue
            if u["pos"] is not None:
                raw_pos = u["pos"]
            else:
                anchor = anchors0[sid][spec.medium]
                raw_pos = (anchor[0] + f0 * u["offset"][0], anchor[1] + u["offset"][1])
            if not grid0.contains(raw_pos):
                raise ValueError(f"unit {u['kind']!r} at {raw_pos} is outside map")
            cpos = _quantize_point(raw_pos, W, 1)
            cell = (floor(cpos[0]), floor(cpos[1]))
            if cell in blocked_tiles or not grid0.open(cell[0], cell[1], spec.medium):
                raise ValueError(f"unit {u['kind']!r} at {raw_pos} is on illegal or occupied terrain")
            if _overlaps_mobile(cpos, spec.radius, placed_mobile):
                raise ValueError(f"overlapping unit position for {u['kind']!r} at {raw_pos}")
            if u["hp"] is not None and not 0 < u["hp"] <= spec.hp:
                raise ValueError(f"invalid hp {u['hp']} for {u['kind']!r} (max {spec.hp})")
            placed_mobile.append((cpos[0], cpos[1], spec.radius))
            planned.append((sid, u["kind"], cpos, u["hp"], u["garrison"], False))

    # Phase 3: Auto-formed roster & unpositioned units per seat and medium.
    for s, q in zip(seats, queues):
        sid = s["id"]
        f0 = facing0_by_id[sid]
        player = w.players[sid]
        p_types = player.types
        spec_of = lambda kind, player=player: player.types[player.aliases.get(kind, kind)]
        rng = w.rng(f"formation:{sid}")
        for medium in _MEDIA:
            entries = q[medium]
            if not entries:
                continue
            for kind, hp, _ in entries:
                spec = spec_of(kind)
                if hp is not None and not 0 < hp <= spec.hp:
                    raise ValueError(f"invalid hp {hp} for {kind!r} (max {spec.hp})")
            formed = _place_formation(
                grid0,
                sid,
                entries,
                anchors0[sid][medium],
                f0,
                spec_of,
                parsed["jitter"],
                rng,
                placed_mobile,
                blocked_tiles,
            )
            for kind, cpos, hp, garrison, foundation in formed:
                planned.append((sid, kind, cpos, hp, garrison, foundation))

    # Materialize all planned units into World, reflecting x if reverse=True.
    initial_counts = {s["id"]: Counter() for s in seats}
    initial_hp = {s["id"]: Counter() for s in seats}
    for sid, kind, cpos, hp, garrison, foundation in planned:
        pos = (W - cpos[0], cpos[1]) if reverse else cpos
        uid = w.spawn(sid, kind, pos, hp=hp, garrison=garrison, foundation=foundation)
        actual_kind = w.units[uid].kind
        initial_counts[sid][actual_kind] += 1
        initial_hp[sid][actual_kind] += w.units[uid].hp

    slots_by_id = {sl.id: sl for sl in slots}
    waypoints_by_seat = _build_waypoints(grid0, anchors0, seats, slots_by_id, facing0_by_id, reverse)
    controllers = {}
    spawns_public = {}
    for s in seats:
        sid = s["id"]
        spawns_public[sid] = {
            m: (W - pt[0], pt[1]) if reverse else pt for m, pt in anchors0[sid].items()
        }
        controllers[sid] = _ArmyController(
            world_grid.rows,
            rules,
            s["tactic"],
            waypoints_by_seat[sid],
            slots_by_id[sid].facing,
            formation=s["formation"],
        )

    meta = dict(
        parsed=parsed,
        exported=_export_config(parsed),
        initial_counts={sid: dict(c) for sid, c in initial_counts.items()},
        initial_hp={sid: {k: round(v, 4) for k, v in c.items()} for sid, c in initial_hp.items()},
        spawns={sid: {m: list(pt) for m, pt in pts.items()} for sid, pts in spawns_public.items()},
        tactics={s["id"]: s["tactic"] for s in seats},
        formations={s["id"]: s["formation"] for s in seats},
        effective_rotation=parsed["rotation"] % len(seats),
    )
    return w, controllers, meta


def setup(config, *, seed=0, rules=None, reverse=False, trace=False, rotation=None, limits=None):
    """Build a fresh World and fog-of-war-safe controllers from a JSON-serializable config dict."""
    w, controllers, _ = _setup_internal(
        config,
        seed=seed,
        rules=rules,
        reverse=reverse,
        trace=trace,
        rotation=rotation,
        limits=limits,
    )
    return w, controllers


def session_factory(limits=None):
    """Return an explicitly registerable Session factory with pre-allocation budget checks."""
    budget = Limits() if limits is None else limits
    if not isinstance(budget, Limits):
        raise TypeError("limits must be a sim.session.Limits instance")

    def create(config, *, seed=0, rules=None, reverse=False):
        if type(config) is not dict:
            raise ReplayError("armies session factory requires an inline config dict")
        if rules is not None and not isinstance(rules, Rules):
            raise ReplayError("armies session factory requires an inline Rules instance")
        w, controllers, _ = _setup_internal(
            config,
            seed=seed,
            rules=rules,
            reverse=reverse,
            trace=True,
            limits=budget,
        )
        return w, controllers

    return create


def _team_summary(w, result, meta):
    winners = set(result["winners"])
    grouped = {}
    for slot_id, p in w.players.items():
        side = p.slot.side
        key = str(p.slot.team) if p.slot.team is not None else f"solo:{slot_id}"
        entry = grouped.setdefault(
            key,
            dict(
                team=p.slot.team,
                side=side,
                seats=[],
                winner=False,
                initial=Counter(),
                initial_hp=Counter(),
                alive=Counter(),
                remaining_hp=Counter(),
                lost=Counter(),
                hp_value=0.0,
                loss_value=0.0,
            ),
        )
        prow = result["players"][str(slot_id)]
        entry["seats"].append(slot_id)
        entry["winner"] = entry["winner"] or (slot_id in winners)
        entry["initial"].update(meta["initial_counts"][slot_id])
        entry["initial_hp"].update(meta["initial_hp"][slot_id])
        entry["alive"].update(prow["alive"])
        entry["remaining_hp"].update(prow["remaining_hp"])
        entry["lost"].update(prow["lost"])
        entry["hp_value"] += prow["hp_value"]
        entry["loss_value"] += prow["loss_value"]

    out = {}
    for key, entry in grouped.items():
        out[key] = dict(
            team=entry["team"],
            seats=entry["seats"],
            winner=entry["winner"],
            initial=dict(entry["initial"]),
            initial_hp={k: round(v, 4) for k, v in entry["initial_hp"].items()},
            alive=dict(entry["alive"]),
            remaining_hp={k: round(v, 4) for k, v in entry["remaining_hp"].items()},
            lost=dict(entry["lost"]),
            hp_value=round(entry["hp_value"], 4),
            loss_value=round(entry["loss_value"], 4),
        )
    return out


def play(
    config,
    *,
    seed=0,
    rules=None,
    reverse=False,
    trace=False,
    rotation=None,
    controllers=None,
    sample=None,
):
    """Run one multi-seat arena match to completion or timeout and return a JSON report."""
    w, active, meta = _setup_internal(
        config, seed=seed, rules=rules, reverse=reverse, trace=trace, rotation=rotation
    )
    tactics = dict(meta["tactics"])
    if controllers is not None:
        if not isinstance(controllers, dict):
            raise ValueError("controllers override must be a mapping of seat id to callable")
        unknown = set(controllers) - set(active)
        if unknown:
            raise ValueError(f"controller override for unknown seat(s): {sorted(unknown)}")
        for sid, fn in controllers.items():
            active[sid] = fn
            tactics[sid] = "external"

    issued_counts = {sid: 0 for sid in active}
    verb_counts = {sid: Counter() for sid in active}

    def wrap(sid, fn):
        def tracked(view):
            orders = tuple(fn(view))
            issued_counts[sid] += len(orders)
            for o in orders:
                verb_counts[sid][o.verb] += 1
            return orders

        return tracked

    tracked_controllers = {sid: wrap(sid, fn) for sid, fn in active.items()}
    result = run(w, tracked_controllers, interval=meta["parsed"]["interval"], sample=sample)

    for sid, p in w.players.items():
        row = result["players"][str(sid)]
        row["tactic"] = tactics[sid]
        if tactics[sid] != "external" and meta["formations"][sid] is not None:
            row["formation"] = dict(meta["formations"][sid])
        row["facing"] = p.slot.facing
        row["spawn"] = meta["spawns"][sid]
        row["initial"] = meta["initial_counts"][sid]
        row["initial_hp"] = meta["initial_hp"][sid]

    cfg_doc = meta["exported"]
    cfg_digest = digest(cfg_doc)
    result.update(
        schema=REPORT_SCHEMA,
        mode="armies",
        reverse=reverse,
        rotation=meta["effective_rotation"],
        map_size=[w.grid.width, w.grid.height],
        config=cfg_doc,
        config_digest=cfg_digest,
        state=w.checksum(),
        teams=_team_summary(w, result, meta),
        commands=dict(
            accepted=w.counts.get("accepted", 0),
            rejected=w.counts.get("rejected", 0),
            by_seat={
                str(sid): dict(issued=issued_counts[sid], verbs=dict(sorted(verb_counts[sid].items())))
                for sid in sorted(active)
            },
            invocation=dict(
                module="sim.armies",
                seed=seed,
                reverse=reverse,
                rotation=meta["effective_rotation"],
                rules=w.rules.label,
                fingerprint=w.rules.fingerprint,
                config_digest=cfg_digest,
            ),
        ),
    )
    if trace:
        result["trace"] = w.events
    return result


def series(
    config,
    *,
    seed=0,
    repeats=1,
    rules=None,
    rotations=False,
    reverse_pairs=True,
    rotation=None,
):
    """Run paired mirrors and/or cyclic seat rotations across consecutive seeds."""
    integer(seed)
    integer(repeats, 1)
    if type(rotations) is not bool or type(reverse_pairs) is not bool:
        raise ValueError("rotations and reverse_pairs must be boolean")
    rules = rules or Rules.load()
    parsed = _parse_config(config, rules, rotation_override=rotation)
    n_seats = len(parsed["seats"])
    rot_values = tuple(range(n_seats)) if rotations else (parsed["rotation"] % n_seats,)
    flips = (False, True) if reverse_pairs else (False,)

    rows = []
    for key in range(seed, seed + repeats):
        for rot in rot_values:
            for flip in flips:
                rows.append(play(config, seed=key, rules=rules, reverse=flip, rotation=rot))

    outcomes = Counter(
        f"win:{','.join(str(x) for x in r['winners'])}" if r["status"] == "win" else r["status"]
        for r in rows
    )
    mismatches = 0
    if reverse_pairs:
        mismatches = sum(
            (a["status"], a["winners"], a["teams"]) != (b["status"], b["winners"], b["teams"])
            for a, b in zip(rows[::2], rows[1::2])
        )
    return dict(
        schema="sim.armies.series.v1",
        mode="armies_series",
        repeats=repeats,
        rotations=list(rot_values),
        reverse_pairs=reverse_pairs,
        games=len(rows),
        counts=dict(outcomes),
        direction_disagreements=mismatches,
        config_digest=rows[0]["config_digest"],
        fingerprint=rows[0]["fingerprint"],
        rows=rows,
    )


def parser():
    cli = argparse.ArgumentParser(
        prog="python -m sim.armies",
        description="Run multi-seat custom-army arena configs on the shared simulation kernel.",
        allow_abbrev=False,
    )
    cli.add_argument("config", type=Path, help="sim.armies.v1 JSON configuration file")
    cli.add_argument("--seed", type=int, default=0, help="base RNG seed (default: 0)")
    cli.add_argument("--rotation", type=int, help="cyclic seat spawn rotation offset")
    cli.add_argument("--reverse", action="store_true", help="mirror map and spawns left-to-right")
    cli.add_argument("--pairs", type=int, help="run N seeds, each in both normal and reversed orientation")
    cli.add_argument("--rotations", action="store_true", help="sweep all cyclic seat rotations 0..N-1")
    cli.add_argument("--rules", type=Path, help="custom sim.rules.v1 JSON profile")
    cli.add_argument("--trace", action="store_true", help="include full event trace for a single run")
    cli.add_argument("--native-library", help="trusted local absolute path to source-matched aoes_native library")
    cli.add_argument(
        "--native-modules",
        help="comma-separated subset of core,command,combat,research,economy,ai, or 'all' (requires --native-library)",
    )
    cli_output.options(cli)
    return cli


def _public_argv(args, actual_argv, chosen_modules=None):
    """Build sanitized CLI argv from parsed options so local native library paths never leak."""
    if args.native_library is None and args.native_modules is None:
        return list(actual_argv)
    out = [str(args.config)]
    if args.seed != 0 or any(tok == "--seed" or tok.startswith("--seed=") for tok in actual_argv):
        out.extend(["--seed", str(args.seed)])
    if args.rotation is not None:
        out.extend(["--rotation", str(args.rotation)])
    if args.reverse:
        out.append("--reverse")
    if args.pairs is not None:
        out.extend(["--pairs", str(args.pairs)])
    if args.rotations:
        out.append("--rotations")
    if args.rules is not None:
        out.extend(["--rules", str(args.rules)])
    if args.trace:
        out.append("--trace")
    if chosen_modules is not None and args.native_modules is not None:
        out.extend(["--native-modules", ",".join(chosen_modules)])
    if args.output is not None:
        out.extend(["--output", str(args.output)])
    if args.data_dir is not None:
        out.extend(["--data-dir", str(args.data_dir)])
    if args.stdout_only:
        out.append("--stdout-only")
    return out


def main(argv=None):
    cli = parser()
    actual_argv = list(sys.argv[1:] if argv is None else argv)
    args = cli.parse_args(actual_argv)
    try:
        if args.output and args.output.exists():
            raise FileExistsError(args.output)
        from .native.runtime import MODULES, NativeScope, parse_modules
        chosen = None
        if args.native_library is None:
            if args.native_modules is not None:
                raise ValueError("--native-modules requires --native-library")
            scope = None
        else:
            chosen = parse_modules(args.native_modules) if args.native_modules is not None else MODULES
            scope = NativeScope.open(args.native_library, chosen, require_source_match=True)
        cfg = load(args.config)
        from .converted import apply_systems, configured
        profile = configured("arena", args)
        if profile:
            cfg = apply_systems(cfg, profile)
        rules = profile.rules if profile else Rules.load(args.rules)
        sweep = args.pairs is not None or args.rotations
        public_argv = _public_argv(args, actual_argv, chosen_modules=chosen)
        with (scope.activate() if scope is not None else nullcontext()):
            if sweep:
                if args.trace:
                    raise ValueError("use --trace for a single run")
                if args.reverse:
                    raise ValueError("--reverse cannot be combined with --pairs or --rotations")
                if args.rotations and args.rotation is not None:
                    raise ValueError("--rotation cannot be combined with --rotations")
                result = series(
                    cfg,
                    seed=args.seed,
                    repeats=args.pairs if args.pairs is not None else 1,
                    rules=rules,
                    rotations=args.rotations,
                    reverse_pairs=args.pairs is not None,
                    rotation=args.rotation,
                )
                result["cli"] = dict(config=str(args.config), argv=public_argv)
            else:
                result = play(
                    cfg,
                    seed=args.seed,
                    rules=rules,
                    reverse=args.reverse,
                    trace=args.trace,
                    rotation=args.rotation,
                )
                result["commands"]["invocation"]["config_file"] = str(args.config)
                result["commands"]["invocation"]["argv"] = public_argv
        if scope is not None:
            result["native"] = scope.report(started=True)

        out = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)
        cli_output.emit(args, "armies", out)
    except (ValueError, KeyError, TypeError, OSError, AttributeError, RuntimeError) as exc:
        cli.error(str(exc))


if __name__ == "__main__":
    main()
