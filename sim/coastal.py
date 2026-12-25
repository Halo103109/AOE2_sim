"""Reproducible coastal blockade, shore-lure, and amphibious landing scenarios.

Uses only public Rules, World, Order, Session, and sim.scenario.v1 interfaces.
All parameters are uncalibrated research proxies; do not interpret outcomes as
live-game win rates or training results.
"""
from __future__ import annotations

from collections import Counter, defaultdict, deque
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, replace
from math import dist, floor, hypot

from .islands import component
from .map import CARDINAL, Grid
from .model import Order, View
from .rules import Rules, integer, number
from .run import report
from .scenario import reset as reset_scenario
from .session import Limits, ReplayError, Session, Step
from .settlement import python_path
from .world import World

SCENARIO_KINDS = ("lure", "blockade", "landing")
TERRAINS = ("default", "straight", "cove", "strait")


def _pair(value, name):
    if value is None:
        return None
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ValueError(f"{name} must be a 2-element coordinate")
    return (float(number(value[0], 0)), float(number(value[1], 0)))


def _seats(values, name):
    if not isinstance(values, (list, tuple)) or not values:
        raise ValueError(f"{name} must be a non-empty sequence of positive seat IDs")
    out = tuple(integer(v, 1) for v in values)
    if len(set(out)) != len(out):
        raise ValueError(f"{name} contains duplicate seat IDs")
    return out


def _names(values, name):
    if not isinstance(values, (list, tuple)) or not all(isinstance(v, str) and v for v in values):
        raise ValueError(f"{name} must be a sequence of non-empty strings")
    return tuple(values)


@dataclass(frozen=True)
class CoastalConfig:
    """Declarative parameters for reproducible coastal scenarios."""

    kind: str
    offense: tuple[int, ...] = (2,)
    defense: tuple[int, ...] = (7,)
    reverse: bool = False
    threat: bool = True
    seed: int = 41
    hz: int = 4
    limit_s: float = 0.0
    interval_s: float = 1.0
    victory: str = "sandbox"
    terrain: str = "default"
    map_rows: tuple[str, ...] | None = None
    width: int = 0
    height: int = 0
    water_y: int = 0
    offense_ship: str = ""
    defense_ship: str = ""
    transport_kind: str = "transport"
    landing_unit: str = "knight"
    shore_army: str = "pikeman"
    fort_kind: str = ""
    fort_pos: tuple[float, float] | None = None
    fort_garrison: int = 0
    dock_pos: tuple[float, float] | None = None
    train_count: int = 2
    offense_count: int = 0
    defense_count: int = 0
    offense_techs: tuple[str, ...] = ()
    defense_techs: tuple[str, ...] = ()
    exit_radius: float = 6.0

    def __post_init__(self):
        if self.kind not in SCENARIO_KINDS:
            raise ValueError(f"kind must be one of {SCENARIO_KINDS}")
        offense = _seats(self.offense, "offense")
        defense = _seats(self.defense, "defense")
        if set(offense) & set(defense):
            raise ValueError("offense and defense seats must be disjoint")
        object.__setattr__(self, "offense", offense)
        object.__setattr__(self, "defense", defense)
        if type(self.reverse) is not bool or type(self.threat) is not bool:
            raise ValueError("reverse and threat must be booleans")
        integer(self.seed)
        integer(self.hz, 1)
        number(self.limit_s, 0)
        number(self.interval_s, 0.001)
        if self.victory not in ("sandbox", "last_standing", "conquest"):
            raise ValueError("unknown victory condition")
        if self.terrain not in TERRAINS:
            raise ValueError(f"terrain must be one of {TERRAINS}")
        if self.map_rows is not None:
            if not isinstance(self.map_rows, (list, tuple)) or not all(
                isinstance(row, str) for row in self.map_rows
            ):
                raise ValueError("map_rows must be a sequence of strings")
            object.__setattr__(self, "map_rows", tuple(self.map_rows))
        integer(self.width, 0)
        integer(self.height, 0)
        integer(self.water_y, 0)
        for field_name in (
            "offense_ship",
            "defense_ship",
            "transport_kind",
            "landing_unit",
            "shore_army",
            "fort_kind",
        ):
            if not isinstance(getattr(self, field_name), str):
                raise ValueError(f"{field_name} must be a string")
        object.__setattr__(self, "fort_pos", _pair(self.fort_pos, "fort_pos"))
        object.__setattr__(self, "dock_pos", _pair(self.dock_pos, "dock_pos"))
        integer(self.fort_garrison, 0)
        integer(self.train_count, 0)
        integer(self.offense_count, 0)
        integer(self.defense_count, 0)
        object.__setattr__(self, "offense_techs", _names(self.offense_techs, "offense_techs"))
        object.__setattr__(self, "defense_techs", _names(self.defense_techs, "defense_techs"))
        number(self.exit_radius, 1.0)

    def to_dict(self) -> dict:
        data = asdict(self)
        for key in ("offense", "defense", "offense_techs", "defense_techs"):
            data[key] = list(data[key])
        if data["map_rows"] is not None:
            data["map_rows"] = list(data["map_rows"])
        for key in ("fort_pos", "dock_pos"):
            if data[key] is not None:
                data[key] = list(data[key])
        return data

    @classmethod
    def from_dict(cls, data: Mapping) -> CoastalConfig:
        if isinstance(data, cls):
            return data
        if not isinstance(data, Mapping):
            raise TypeError("expected a CoastalConfig or mapping")
        return cls(**dict(data))


def preset(kind: str, **overrides) -> CoastalConfig:
    """Return a validated default CoastalConfig for one of the three archetypes."""
    defaults = {
        "lure": dict(
            kind="lure",
            seed=41,
            limit_s=60.0,
            width=52,
            height=32,
            water_y=16,
            offense_ship="galley",
            defense_ship="galley",
            fort_kind="castle",
            offense_count=2,
            defense_count=1,
        ),
        "blockade": dict(
            kind="blockade",
            seed=53,
            limit_s=115.0,
            width=52,
            height=34,
            water_y=16,
            offense_ship="galley",
            defense_ship="galley",
            train_count=2,
            offense_count=3,
            defense_count=1,
        ),
        "landing": dict(
            kind="landing",
            seed=67,
            limit_s=90.0,
            width=56,
            height=36,
            water_y=16,
            offense_ship="cannon_galleon",
            defense_ship="galley",
            transport_kind="transport",
            landing_unit="knight",
            shore_army="pikeman",
            fort_kind="tower",
            offense_count=3,
            defense_count=3,
        ),
    }
    if kind not in defaults:
        raise ValueError(f"unknown coastal preset: {kind}")
    params = defaults[kind]
    params.update(overrides)
    return CoastalConfig(**params)


def adjust_rules(
    rules: Rules | None = None,
    *,
    fort_kind: str = "castle",
    fort_reach: float | None = None,
    fort_sight: float | None = None,
    overrides: Mapping[str, Mapping[str, object]] | None = None,
    label: str | None = None,
) -> Rules:
    """Create a modified Rules copy using only the public Rules export/import API."""
    base = rules or Rules.load()
    data = base.export()
    if overrides:
        for unit_kind, changes in overrides.items():
            if unit_kind not in data["types"]:
                raise ValueError(f"unknown rule type: {unit_kind}")
            data["types"][unit_kind].update(changes)
    if fort_reach is not None or fort_sight is not None:
        if fort_kind not in data["types"]:
            raise ValueError(f"unknown fortification type: {fort_kind}")
        entry = data["types"][fort_kind]
        if fort_reach is not None:
            reach = float(number(fort_reach, 0.5))
            if reach < entry.get("minimum", 0):
                raise ValueError("fort_reach cannot be smaller than minimum range")
            entry["reach"] = reach
            if fort_sight is None and entry.get("sight", 0) < reach + 1:
                entry["sight"] = reach + 1
        if fort_sight is not None:
            entry["sight"] = float(number(fort_sight, 1.0))
    if label:
        data["label"] = label
    elif fort_reach is not None or fort_sight is not None or overrides:
        data["label"] = f"{base.label} [coastal-adjusted]"
    return Rules.from_dict(data)


def _resolve_config(config: CoastalConfig | Mapping) -> CoastalConfig:
    cfg = CoastalConfig.from_dict(config)
    base = preset(cfg.kind)
    return replace(
        cfg,
        limit_s=cfg.limit_s or base.limit_s,
        width=cfg.width or base.width,
        height=cfg.height or base.height,
        water_y=cfg.water_y or base.water_y,
        offense_ship=cfg.offense_ship or base.offense_ship,
        defense_ship=cfg.defense_ship or base.defense_ship,
        fort_kind=cfg.fort_kind or base.fort_kind,
        offense_count=cfg.offense_count or base.offense_count,
        defense_count=cfg.defense_count or base.defense_count,
    )


def _mirror_x(x: float, width: int, reverse: bool) -> float:
    return round(width - x, 6) if reverse else round(x, 6)


def _mirror_point(point: tuple[float, float], width: int, reverse: bool) -> tuple[float, float]:
    return (_mirror_x(point[0], width, reverse), round(point[1], 6))


def _build_rows(cfg: CoastalConfig) -> tuple[str, ...]:
    if cfg.map_rows is not None:
        grid = Grid(cfg.map_rows)
        rows = grid.rows
    else:
        w, h, wy = cfg.width, cfg.height, cfg.water_y
        if not (6 <= wy <= h - 6) or w < 24:
            raise ValueError("map dimensions leave too little land or water")
        canvas = [["."] * w if y < wy else ["~"] * w for y in range(h)]
        mode = cfg.terrain
        if mode == "default":
            mode = "strait" if cfg.kind == "landing" else "straight"
        if mode == "cove":
            # Indented coastal bay / headland without blocking normal coastal lines.
            if cfg.kind == "lure":
                for y in range(wy, min(h - 4, wy + 2)):
                    for x in range(max(4, w // 2 + 2), min(w - 4, w // 2 + 10)):
                        canvas[y][x] = "."
            elif cfg.kind == "blockade":
                for y in range(max(4, wy - 2), wy):
                    for x in range(max(4, w // 4 - 2), min(w - 6, w // 4 + 8)):
                        canvas[y][x] = "~"
            elif cfg.kind == "landing":
                for y in range(max(4, wy - 2), wy):
                    for x in range(max(12, w - 24), min(w - 6, w - 14)):
                        canvas[y][x] = "~"
                for y in range(min(h - 6, wy + 9), min(h - 2, wy + 14)):
                    for x in range(4, min(w - 8, 12)):
                        canvas[y][x] = "."
        elif mode == "strait":
            if wy + 12 >= h:
                raise ValueError("strait terrain needs height >= water_y + 13 for staging island")
            for y in range(wy + 9, wy + 15):
                for x in range(4, min(12, w - 12)):
                    canvas[y][x] = "."
        elif mode == "straight" and cfg.kind == "landing":
            # Separate staging shore on the west from defender shore on the east via a ridge.
            wall_x = min(13, w // 4)
            for y in range(0, wy):
                canvas[y][wall_x] = "#"
        rows = tuple("".join(row) for row in canvas)
    if cfg.reverse:
        rows = tuple(row[::-1] for row in rows)
    return rows


def _require_spec(rules: Rules, kind: str, *, medium: str | None = None, structure: bool | None = None):
    spec = rules.types.get(kind)
    if spec is None:
        raise ValueError(f"unknown type in rules: {kind}")
    if medium is not None and spec.medium != medium:
        raise ValueError(f"{kind} must be a {medium} type")
    if structure is True and not spec.footprint:
        raise ValueError(f"{kind} must be a structure")
    if structure is False and spec.footprint:
        raise ValueError(f"{kind} must be a mobile unit")
    return spec


def _blockade_houses(train_count: int, house_spec) -> int:
    return max(1, (train_count + 4) // max(1, house_spec.housing))


def _landing_party_size(offense_count: int, trans_spec) -> int:
    return min(max(1, offense_count), trans_spec.transport)


def _prepare_config(config: CoastalConfig | Mapping, limits: Limits) -> CoastalConfig:
    if not isinstance(limits, Limits):
        raise TypeError("limits must be a Limits instance")
    if isinstance(config, CoastalConfig):
        cfg = _resolve_config(config)
    elif isinstance(config, Mapping):
        raw = dict(config)
        offense = raw.get("offense")
        defense = raw.get("defense")
        if isinstance(offense, (list, tuple)) and len(offense) > limits.entities:
            raise ReplayError("coastal offense seats exceed entity budget")
        if isinstance(defense, (list, tuple)) and len(defense) > limits.entities:
            raise ReplayError("coastal defense seats exceed entity budget")
        if (
            isinstance(offense, (list, tuple))
            and isinstance(defense, (list, tuple))
            and len(offense) + len(defense) > limits.entities
        ):
            raise ReplayError("coastal slots exceed entity budget")
        rows = raw.get("map_rows")
        if isinstance(rows, (list, tuple)):
            if len(rows) > limits.cells:
                raise ReplayError("map exceeds cell budget")
            if rows and isinstance(rows[0], str) and rows[0]:
                limits.grid(len(rows[0]), len(rows))
        cfg = _resolve_config(CoastalConfig.from_dict(raw))
    else:
        raise TypeError("expected a CoastalConfig or mapping")

    if cfg.map_rows is not None:
        height = len(cfg.map_rows)
        width = len(cfg.map_rows[0]) if height else 0
        if not height or not width:
            raise ValueError("map must be rectangular with '.', '~', '#' or '='")
        limits.grid(width, height)
        for row in cfg.map_rows:
            if len(row) != width:
                raise ValueError("map must be rectangular with '.', '~', '#' or '='")
    else:
        limits.grid(cfg.width, cfg.height)

    slots = len(cfg.offense) + len(cfg.defense)
    if slots > limits.entities:
        raise ReplayError("coastal slots exceed entity budget")
    if (
        cfg.offense_count > limits.entities
        or cfg.defense_count > limits.entities
        or cfg.train_count > limits.entities
    ):
        raise ReplayError("coastal group count exceeds entity budget")
    return cfg


def check_limits(
    config: CoastalConfig | Mapping,
    *,
    rules: Rules | None = None,
    limits: Limits = Limits(),
) -> CoastalConfig:
    """Validate conservative map, entity, and initial-order upper bounds before expansion."""
    cfg = _prepare_config(config, limits)
    active_rules = Rules.load() if rules is None else rules
    n_off = len(cfg.offense)
    n_def = len(cfg.defense)
    slots = n_off + n_def

    if cfg.kind == "lure":
        total_def = max(cfg.defense_count, n_def)
        total_off = max(cfg.offense_count, n_off)
        fort = 1 if cfg.threat else 0
        nodes = 1 if (cfg.threat and cfg.fort_kind in active_rules.supplies) else 0
        entities = slots + fort + nodes + total_def + total_off
        orders = total_def + total_off
    elif cfg.kind == "blockade":
        house_spec = _require_spec(active_rules, "house", medium="land", structure=True)
        houses_per_seat = _blockade_houses(cfg.train_count, house_spec)
        per_def_nodes = (1 if "dock" in active_rules.supplies else 0) + (
            houses_per_seat if "house" in active_rules.supplies else 0
        )
        per_def_total = 1 + houses_per_seat + per_def_nodes + cfg.train_count
        if per_def_total > limits.entities:
            raise ReplayError("coastal per-seat blockade count exceeds entity budget")
        total_off = max(cfg.offense_count, n_off) if cfg.threat else 0
        entities = slots + n_def * per_def_total + total_off
        orders = (n_def if cfg.train_count >= 1 else 0) + total_off
    else:  # landing
        trans_spec = _require_spec(active_rules, cfg.transport_kind, medium="water", structure=False)
        if trans_spec.transport < 1:
            raise ValueError(f"{cfg.transport_kind} must have transport capacity >= 1")
        total_def = max(cfg.defense_count, n_def)
        party_size = _landing_party_size(cfg.offense_count, trans_spec)
        bombard = 1 if cfg.threat else 0
        escorts = n_off - 1
        nodes = (1 if cfg.fort_kind in active_rules.supplies else 0) + (
            2 if "house" in active_rules.supplies else 0
        )
        entities = slots + 3 + nodes + total_def + 1 + party_size + bombard + escorts
        orders = total_def + party_size + bombard + escorts

    if entities > limits.entities:
        raise ReplayError("coastal scenario exceeds entity budget")
    if orders > limits.orders:
        raise ReplayError("coastal initial orders exceed order budget")
    return cfg


def _check_techs(rules: Rules, techs: tuple[str, ...]):
    if len(techs) > len(rules.techs):
        raise ValueError("too many starting upgrade techs")
    for name in techs:
        tech = rules.techs.get(name)
        if tech is None or tech.new_age:
            raise ValueError(f"invalid starting upgrade tech: {name}")


def _validate_structure_pos(grid: Grid, spec, pos: tuple[float, float], occupied: set[tuple[int, int]],
                            *, require_shore: bool = False):
    if not grid.contains(pos):
        raise ValueError(f"structure {spec.name} out of bounds at {pos}")
    tiles = set(grid.footprint(pos, spec.dimensions))
    if not tiles.isdisjoint(occupied):
        raise ValueError(f"structure {spec.name} overlaps another placement at {pos}")
    if not all(grid.open(x, y, spec.medium) for x, y in tiles):
        raise ValueError(f"structure {spec.name} sits on illegal terrain at {pos}")
    if require_shore and spec.medium == "water":
        if not any(grid.open(x + dx, y + dy, "land") for x, y in tiles for dx, dy in CARDINAL):
            raise ValueError(f"dock at {pos} must touch land along at least one edge")
    occupied.update(tiles)


def _validate_unit_pos(grid: Grid, spec, pos: tuple[float, float], occupied: set[tuple[int, int]]):
    if not grid.contains(pos):
        raise ValueError(f"unit {spec.name} out of bounds at {pos}")
    cell = (floor(pos[0]), floor(pos[1]))
    if cell in occupied or not grid.open(cell[0], cell[1], spec.medium):
        raise ValueError(f"unit {spec.name} cannot be placed at {pos}")


def _align_pos(pos: tuple[float, float], footprint: int) -> tuple[float, float]:
    """Ensure integer center for even footprint and .5 center for odd footprint."""
    offset = 0.5 if footprint % 2 else 0.0
    return (floor(pos[0]) + offset, floor(pos[1]) + offset)


def _min_age(rules: Rules, kinds: list[str], techs: tuple[str, ...]) -> int:
    age = 1
    for kind in kinds:
        if kind in rules.types:
            age = max(age, rules.types[kind].age)
    for name in techs:
        if name in rules.techs:
            age = max(age, rules.techs[name].age)
    return age


def _plan(config: CoastalConfig | Mapping, rules: Rules | None = None, *, limits: Limits = Limits()):
    """Build both the sim.scenario.v1 document and strictly public per-seat briefs."""
    rules = Rules.load() if rules is None else rules
    cfg = check_limits(config, rules=rules, limits=limits)
    _check_techs(rules, cfg.offense_techs)
    _check_techs(rules, cfg.defense_techs)

    rows = _build_rows(cfg)
    grid = Grid(rows)
    w, h = grid.width, grid.height
    wy = cfg.water_y
    if cfg.map_rows is not None and not (1 <= wy < h):
        wy = next((y for y, row in enumerate(rows) if "~" in row), h // 2)

    occupied: set[tuple[int, int]] = set()
    units: list[dict] = []
    orders: list[dict] = []
    briefs: dict[int, dict] = {}
    stock_by_seat: dict[int, list[int]] = {s: [0, 0, 0, 0] for s in (*cfg.offense, *cfg.defense)}
    offense_kinds: list[str] = []
    defense_kinds: list[str] = []

    def mpt(pt):
        return _mirror_point(pt, w, cfg.reverse)

    def add_structure(label, owner, kind, raw_pos, *, garrison=0, require_shore=False):
        spec = _require_spec(rules, kind, structure=True)
        pos = mpt(raw_pos)
        _validate_structure_pos(grid, spec, pos, occupied, require_shore=require_shore)
        if garrison > spec.garrison:
            raise ValueError(f"garrison {garrison} exceeds capacity for {kind}")
        row = {"label": label, "owner": owner, "kind": kind, "pos": [pos[0], pos[1]]}
        if garrison:
            row["garrison"] = garrison
        units.append(row)
        return pos

    def add_unit(label, owner, kind, raw_pos):
        spec = _require_spec(rules, kind, structure=False)
        pos = mpt(raw_pos)
        _validate_unit_pos(grid, spec, pos, occupied)
        units.append({"label": label, "owner": owner, "kind": kind, "pos": [pos[0], pos[1]]})
        return pos

    if cfg.kind == "lure":
        _require_spec(rules, cfg.offense_ship, medium="water", structure=False)
        _require_spec(rules, cfg.defense_ship, medium="water", structure=False)
        fort_spec = _require_spec(rules, cfg.fort_kind, medium="land", structure=True)
        offense_kinds.append(cfg.offense_ship)
        defense_kinds.extend([cfg.defense_ship, cfg.fort_kind])

        default_fort = _align_pos((32.0, float(wy - 3)), fort_spec.footprint)
        fort_raw = cfg.fort_pos if cfg.fort_pos is not None else default_fort
        # If the user supplied fort_pos in unmirrored coordinates, validate and mirror cleanly.
        if cfg.threat:
            add_structure("fort", cfg.defense[0], cfg.fort_kind, fort_raw, garrison=cfg.fort_garrison)

        # Keep the lure water lane just seaward of any headland in cove terrain.
        lane_y = float(wy + 3.5 if cfg.terrain == "cove" else wy + 1.5)
        lure_dest_raw = (fort_raw[0] + 1.5, lane_y)
        lure_start_raw = (max(10.5, fort_raw[0] - 9.5), lane_y)
        add_unit("lure_0", cfg.defense[0], cfg.defense_ship, lure_start_raw)
        orders.append(
            {
                "owner": cfg.defense[0],
                "actor": "lure_0",
                "verb": "move",
                "point": list(mpt(lure_dest_raw)),
            }
        )
        # Extra defense seats or count get supporting lure ships.
        total_def = max(cfg.defense_count, len(cfg.defense))
        for idx in range(1, total_def):
            seat = cfg.defense[idx % len(cfg.defense)]
            pos_raw = (lure_start_raw[0] + 2.0 + 1.5 * (idx - 1), lane_y + 2.0)
            label = f"lure_{idx}"
            add_unit(label, seat, cfg.defense_ship, pos_raw)
            orders.append(
                {
                    "owner": seat,
                    "actor": label,
                    "verb": "move",
                    "point": list(mpt((lure_dest_raw[0], lane_y + 1.5))),
                }
            )

        total_off = max(cfg.offense_count, len(cfg.offense))
        for idx in range(total_off):
            seat = cfg.offense[idx % len(cfg.offense)]
            pos_raw = (max(4.5, lure_start_raw[0] - 6.0 - 1.2 * (idx // 2)), lane_y + 2.0 * (idx % 2))
            label = f"raider_{idx}"
            add_unit(label, seat, cfg.offense_ship, pos_raw)
            if idx == 0:
                orders.append({"owner": seat, "actor": label, "verb": "attack", "target": "lure_0"})
            else:
                orders.append(
                    {
                        "owner": seat,
                        "actor": label,
                        "verb": "assault",
                        "point": list(mpt(lure_dest_raw)),
                    }
                )

        lure_dest = mpt(lure_dest_raw)
        patrol_dest = mpt((min(w - 4.5, fort_raw[0] + 2.5), lane_y))
        for seat in cfg.defense:
            briefs[seat] = {
                "kind": "lure",
                "role": "lure_defender",
                "rows": rows,
                "rally_point": lure_dest,
            }
        for seat in cfg.offense:
            briefs[seat] = {
                "kind": "lure",
                "role": "raider",
                "rows": rows,
                "patrol_point": patrol_dest,
            }

    elif cfg.kind == "blockade":
        _require_spec(rules, cfg.offense_ship, medium="water", structure=False)
        train_spec = _require_spec(rules, cfg.defense_ship, medium="water", structure=False)
        dock_spec = _require_spec(rules, "dock", medium="water", structure=True)
        house_spec = _require_spec(rules, "house", medium="land", structure=True)
        if train_spec.producer != "dock" and "dock" not in train_spec.producers:
            raise ValueError(f"{cfg.defense_ship} cannot be trained at a dock")
        offense_kinds.append(cfg.offense_ship)
        defense_kinds.extend(["dock", "house", cfg.defense_ship])

        default_dock = _align_pos((16.5, float(wy + 1.5)), dock_spec.footprint)
        dock_raw = cfg.dock_pos if cfg.dock_pos is not None else default_dock
        if cfg.terrain == "cove" and cfg.dock_pos is None:
            dock_raw = _align_pos((16.5, float(wy - 0.5)), dock_spec.footprint)

        for d_idx, seat in enumerate(cfg.defense):
            offset_x = -5.0 * d_idx
            d_pos_raw = (dock_raw[0] + offset_x, dock_raw[1])
            dock_label = f"dock_{d_idx}"
            add_structure(dock_label, seat, "dock", d_pos_raw, require_shore=True)
            houses_needed = _blockade_houses(cfg.train_count, house_spec)
            for h_idx in range(houses_needed):
                h_raw = _align_pos((max(3.0, d_pos_raw[0] - 2.0 + 3.0 * h_idx), max(4.0, wy - 6.0)),
                                   house_spec.footprint)
                add_structure(f"house_{d_idx}_{h_idx}", seat, "house", h_raw)
            # Supply exact resource budget plus small margin for training requested ships.
            quota = max(1, cfg.train_count)
            stock_by_seat[seat] = [c * (quota + 1) for c in train_spec.cost]
            if cfg.train_count >= 1:
                orders.append({"owner": seat, "actor": dock_label, "verb": "train", "item": cfg.defense_ship})

        harbor_exit_raw = (min(w - 5.5, dock_raw[0] + 12.0), min(h - 4.5, dock_raw[1] + 5.0))
        blockade_station_raw = (min(w - 8.5, dock_raw[0] + 6.0), min(h - 6.5, dock_raw[1] + 3.5))
        if cfg.threat:
            total_off = max(cfg.offense_count, len(cfg.offense))
            offsets = [(0.0, -1.0), (0.0, 1.0), (-2.0, 2.5), (2.0, 0.0), (-1.5, 4.0)]
            for idx in range(total_off):
                seat = cfg.offense[idx % len(cfg.offense)]
                dx, dy = offsets[idx % len(offsets)]
                pos_raw = (
                    min(w - 2.5, max(2.5, blockade_station_raw[0] + dx + 1.5 * (idx // len(offsets)))),
                    min(h - 2.5, max(float(wy + 0.5), blockade_station_raw[1] + dy)),
                )
                label = f"blockader_{idx}"
                add_unit(label, seat, cfg.offense_ship, pos_raw)
                orders.append({"owner": seat, "actor": label, "verb": "guard"})

        harbor_exit = mpt(harbor_exit_raw)
        blockade_station = mpt(blockade_station_raw)
        for seat in cfg.defense:
            briefs[seat] = {
                "kind": "blockade",
                "role": "port_defender",
                "rows": rows,
                "train_kind": cfg.defense_ship,
                "train_quota": cfg.train_count,
                "harbor_exit": harbor_exit,
            }
        for seat in cfg.offense:
            briefs[seat] = {
                "kind": "blockade",
                "role": "blockader",
                "rows": rows,
                "station_point": blockade_station,
            }

    else:  # landing
        bombard_spec = _require_spec(rules, cfg.offense_ship, medium="water", structure=False)
        escort_spec = _require_spec(rules, cfg.defense_ship, medium="water", structure=False)
        trans_spec = _require_spec(rules, cfg.transport_kind, medium="water", structure=False)
        if trans_spec.transport < 1:
            raise ValueError(f"{cfg.transport_kind} must have transport capacity >= 1")
        _require_spec(rules, cfg.landing_unit, medium="land", structure=False)
        _require_spec(rules, cfg.shore_army, medium="land", structure=False)
        fort_spec = _require_spec(rules, cfg.fort_kind, medium="land", structure=True)
        house_spec = _require_spec(rules, "house", medium="land", structure=True)

        offense_kinds.extend([cfg.offense_ship, cfg.transport_kind, cfg.landing_unit, cfg.defense_ship])
        defense_kinds.extend([cfg.fort_kind, "house", cfg.shore_army])

        fort_raw = cfg.fort_pos if cfg.fort_pos is not None else _align_pos((20.0, float(wy - 2)), fort_spec.footprint)
        add_structure("shore_fort", cfg.defense[0], cfg.fort_kind, fort_raw, garrison=cfg.fort_garrison)
        add_structure(
            "shore_depot",
            cfg.defense[0],
            "house",
            _align_pos((24.0, float(wy - 3)), house_spec.footprint),
        )

        # Choose landing beach along open mainland shore east of the coastal fort.
        landing_y = float(wy - 2.5 if cfg.terrain == "cove" else wy - 0.5)
        landing_beach_raw = (min(w - 8.5, 36.5), landing_y)
        landing_wet_raw = (landing_beach_raw[0], landing_beach_raw[1] + 1.0)
        watch_raw = _align_pos((landing_beach_raw[0] - 1.5, max(3.0, landing_beach_raw[1] - 2.5)), house_spec.footprint)
        add_structure("coast_watch", cfg.defense[0], "house", watch_raw)

        # Defender mobile land army begins near central shore, ready to be pulled by landing.
        total_def = max(cfg.defense_count, len(cfg.defense))
        for idx in range(total_def):
            seat = cfg.defense[idx % len(cfg.defense)]
            pos_raw = (24.5 + 1.5 * idx, max(3.5, float(wy - 5.5)))
            label = f"defender_{idx}"
            add_unit(label, seat, cfg.shore_army, pos_raw)
            orders.append({"owner": seat, "actor": label, "verb": "guard"})

        # Staging beach for embarkation (on island in strait/cove, or west of ridge in straight).
        if cfg.terrain == "straight":
            staging_beach_raw = (7.5, float(wy - 0.5))
            staging_wet_raw = (7.5, float(wy + 0.5))
        else:
            staging_beach_raw = (7.5, float(wy + 9.5))
            staging_wet_raw = (7.5, float(wy + 8.5))

        transport_seat = cfg.offense[0]
        add_unit("transport_0", transport_seat, cfg.transport_kind, staging_wet_raw)
        party_size = _landing_party_size(cfg.offense_count, trans_spec)
        for idx in range(party_size):
            px = staging_beach_raw[0] - 1.0 + idx * 1.0
            py = staging_beach_raw[1]
            label = f"raider_land_{idx}"
            add_unit(label, transport_seat, cfg.landing_unit, (px, py))
            orders.append({"owner": transport_seat, "actor": label, "verb": "board", "target": "transport_0"})

        # Coastal bombardment ship stands off the shore fort when threat=True.
        standoff = min(bombard_spec.reach - 1.5, max(bombard_spec.minimum + 2.0, fort_spec.reach + 2.0))
        bombard_y = min(h - 3.5, max(float(wy + 1.5), fort_raw[1] + fort_spec.footprint / 2 + standoff))
        bombard_raw = (fort_raw[0] + 0.5, bombard_y)
        if cfg.threat:
            add_unit("bombard_0", cfg.offense[0], cfg.offense_ship, bombard_raw)
            orders.append({"owner": cfg.offense[0], "actor": "bombard_0", "verb": "guard"})

        # Extra offense seats receive coastal escort ships (active in both threat=True and threat=False).
        for e_idx, seat in enumerate(cfg.offense[1:], 1):
            escort_raw = (min(w - 4.5, bombard_raw[0] + 6.0 + 2.0 * e_idx), min(h - 3.5, float(wy + 6.5)))
            label = f"escort_{e_idx}"
            add_unit(label, seat, escort_spec.name, escort_raw)
            orders.append(
                {
                    "owner": seat,
                    "actor": label,
                    "verb": "assault",
                    "point": list(mpt((landing_wet_raw[0], landing_wet_raw[1] + 2.5))),
                }
            )

        staging_beach = mpt(staging_beach_raw)
        staging_wet = mpt(staging_wet_raw)
        landing_beach = mpt(landing_beach_raw)
        landing_wet = mpt(landing_wet_raw)
        inland_target = mpt((fort_raw[0] + 3.0, max(3.5, float(wy - 3.5))))
        bombard_point = mpt(bombard_raw)
        shore_post = mpt((25.5, max(3.5, float(wy - 5.5))))

        for seat in cfg.offense:
            briefs[seat] = {
                "kind": "landing",
                "role": "amphibious_offense",
                "rows": rows,
                "transport_kind": cfg.transport_kind,
                "party_size": party_size,
                "staging_beach": staging_beach,
                "staging_wet": staging_wet,
                "landing_beach": landing_beach,
                "landing_wet": landing_wet,
                "inland_target": inland_target,
                "bombard_point": bombard_point,
                "facing": -1 if cfg.reverse else 1,
            }
        for seat in cfg.defense:
            briefs[seat] = {
                "kind": "landing",
                "role": "shore_army_defender",
                "rows": rows,
                "shore_post": shore_post,
                "patrol_points": (shore_post, mpt((landing_beach_raw[0] - 2.0, max(3.5, landing_beach_raw[1] - 2.0)))),
            }

    off_age = max(2, _min_age(rules, offense_kinds, cfg.offense_techs))
    def_age = max(2, _min_age(rules, defense_kinds, cfg.defense_techs))
    off_facing = -1 if cfg.reverse else 1
    def_facing = -off_facing

    slots = []
    for seat in cfg.offense:
        slot = {"id": seat, "team": 1, "age": off_age, "facing": off_facing}
        if any(stock_by_seat[seat]):
            slot["stock"] = stock_by_seat[seat]
        if cfg.offense_techs:
            slot["techs"] = list(cfg.offense_techs)
        slots.append(slot)
    for seat in cfg.defense:
        slot = {"id": seat, "team": 2, "age": def_age, "facing": def_facing}
        if any(stock_by_seat[seat]):
            slot["stock"] = stock_by_seat[seat]
        if cfg.defense_techs:
            slot["techs"] = list(cfg.defense_techs)
        slots.append(slot)
    slots.sort(key=lambda row: row["id"])

    # Use compact plain-map encoding when terrain is a pure straight split without obstacles.
    plain_ok = (
        cfg.map_rows is None
        and all(row == "." * w for row in rows[:wy])
        and all(row == "~" * w for row in rows[wy:])
    )
    layout = {"width": w, "height": h, "water_y": wy} if plain_ok else list(rows)
    scenario = {
        "schema": "sim.scenario.v1",
        "map": layout,
        "slots": slots,
        "seed": cfg.seed,
        "hz": cfg.hz,
        "victory": cfg.victory,
        "limit_s": cfg.limit_s,
        "units": units,
        "orders": orders,
    }
    return scenario, briefs


def build_scenario(
    config: CoastalConfig | Mapping, *, rules: Rules | None = None, limits: Limits = Limits()
) -> dict:
    """Return a valid sim.scenario.v1 dictionary ready for scenario.reset or Session.scenario."""
    scenario, _ = _plan(config, rules=rules, limits=limits)
    return scenario


# ---- Strictly view-isolated controllers ----
# Every controller receives ONLY (rules, public_brief) and its own immutable View.


def _hostiles(view: View):
    allies = set(view.allies)
    return [c for c in view.visible if c.owner not in allies]


class CoastalPolicy:
    """View-only controller driven solely by own View, public Rules, and agreed public points."""

    def __init__(self, rules: Rules, brief: Mapping):
        self.rules = rules
        self.brief = dict(brief)
        self.grid = Grid(self.brief["rows"])
        self.role = self.brief["role"]
        self.initialized = False
        self.queued_ships = 0
        self.phase = "board"
        self.unload_attempts = 0
        self.wait_ticks = 0
        self.landing_comp = None
        self.staging_comp = None
        if self.role == "amphibious_offense":
            sb = self.brief["staging_beach"]
            lb = self.brief["landing_beach"]
            self.staging_comp = component(self.grid, sb)
            self.landing_comp = component(self.grid, lb)

    def __call__(self, view: View) -> tuple[Order, ...]:
        python_path("controller:coastal")
        orders: dict[int, Order] = {}
        hostiles = _hostiles(view)
        types = self.rules.types

        def emit(u, verb, target=0, point=None, item=""):
            order = Order(u.id, verb, target, point, item)
            if verb in ("train", "unload") or order != u.order:
                orders[u.id] = order

        def pick_target(u, *, prefer_structures=False, prefer_ships=False, medium_only=None):
            spec = types[u.kind]
            if not spec.attack:
                return None
            candidates = []
            for foe in hostiles:
                fspec = types[foe.kind]
                if medium_only and fspec.medium != medium_only:
                    continue
                if spec.medium != fspec.medium and spec.reach < 1 and not fspec.footprint:
                    continue
                d = dist(u.pos, foe.pos)
                if prefer_structures:
                    rank = (not fspec.footprint, d, foe.hp, foe.id)
                elif prefer_ships:
                    rank = (fspec.medium != "water" or bool(fspec.footprint), bool(fspec.footprint), d, foe.hp, foe.id)
                else:
                    rank = (bool(fspec.footprint), d, foe.hp, foe.id)
                candidates.append((rank, foe))
            return min(candidates, key=lambda row: row[0])[1] if candidates else None

        if self.role == "lure_defender":
            rally = self.brief["rally_point"]
            for u in view.own:
                if u.inside:
                    continue
                spec = types[u.kind]
                if spec.footprint:
                    emit(u, "guard")
                elif dist(u.pos, rally) > 1.2:
                    emit(u, "move", point=rally)
                else:
                    foe = pick_target(u)
                    if foe is not None:
                        emit(u, "attack", foe.id)
                    else:
                        emit(u, "guard")

        elif self.role == "raider":
            patrol = self.brief["patrol_point"]
            for u in view.own:
                if u.inside:
                    continue
                foe = pick_target(u, prefer_ships=True)
                if foe is not None:
                    emit(u, "attack", foe.id)
                elif dist(u.pos, patrol) > 1.5:
                    emit(u, "assault", point=patrol)
                else:
                    emit(u, "guard")

        elif self.role == "port_defender":
            train_kind = self.brief["train_kind"]
            train_quota = self.brief["train_quota"]
            harbor_exit = self.brief["harbor_exit"]
            docks = [u for u in view.own if u.finished and u.kind == "dock"]
            if not self.initialized:
                self.queued_ships = sum(len(d.queue) for d in docks)
                self.initialized = True
            ship_spec = types[train_kind]
            stock = list(view.stock)
            reserved = sum(types[item].pop for d in view.own for item in d.queue if item in types)
            for dock in docks:
                if (
                    self.queued_ships < train_quota
                    and not dock.queue
                    and view.pop + reserved + ship_spec.pop <= view.limit
                    and all(stock[i] >= ship_spec.cost[i] for i in range(4))
                ):
                    emit(dock, "train", item=train_kind)
                    self.queued_ships += 1
                    reserved += ship_spec.pop
                    for i in range(4):
                        stock[i] -= ship_spec.cost[i]
            for u in view.own:
                if u.inside:
                    continue
                spec = types[u.kind]
                if spec.footprint or spec.medium != "water" or not spec.speed:
                    continue
                foe = pick_target(u, prefer_ships=True)
                if foe is not None and dist(u.pos, foe.pos) <= max(spec.reach + 1.5, 4.0):
                    emit(u, "attack", foe.id)
                elif dist(u.pos, harbor_exit) > 0.25 and u.order.verb != "assault":
                    emit(u, "assault", point=harbor_exit)

        elif self.role == "blockader":
            station = self.brief["station_point"]
            for u in view.own:
                if u.inside or types[u.kind].footprint:
                    continue
                foe = pick_target(u, prefer_ships=True)
                if foe is not None and (
                    types[foe.kind].medium == "water" and not types[foe.kind].footprint
                ):
                    emit(u, "attack", foe.id)
                elif dist(u.pos, station) > 4.0:
                    emit(u, "assault", point=station)
                else:
                    emit(u, "guard")

        elif self.role == "amphibious_offense":
            trans_kind = self.brief["transport_kind"]
            party_size = self.brief["party_size"]
            staging_beach = self.brief["staging_beach"]
            staging_wet = self.brief["staging_wet"]
            landing_beach = self.brief["landing_beach"]
            landing_wet = self.brief["landing_wet"]
            inland_target = self.brief["inland_target"]
            bombard_point = self.brief["bombard_point"]
            facing = self.brief["facing"]

            boats = [u for u in view.own if u.kind == trans_kind and not u.inside]
            boat = boats[0] if boats else None
            land_units = [
                u for u in view.own if not u.inside and types[u.kind].medium == "land" and types[u.kind].speed
            ]
            warships = [
                u for u in view.own if not u.inside and types[u.kind].medium == "water" and u.kind != trans_kind
            ]

            for ship in warships:
                spec = types[ship.kind]
                foe = pick_target(ship, prefer_structures=(spec.reach >= 10))
                if foe is not None:
                    emit(ship, "attack", foe.id)
                elif dist(ship.pos, bombard_point) > 2.5:
                    emit(ship, "assault", point=bombard_point)
                else:
                    emit(ship, "guard")

            same_island = self.staging_comp == self.landing_comp
            staging_troops = []
            landed_troops = []
            for soldier in land_units:
                cell = (floor(soldier.pos[0]), floor(soldier.pos[1]))
                if same_island:
                    on_staging = self.phase == "board" and dist(soldier.pos, staging_beach) < dist(
                        soldier.pos, landing_beach
                    )
                else:
                    on_staging = cell in self.staging_comp
                if on_staging:
                    staging_troops.append(soldier)
                else:
                    landed_troops.append(soldier)

            if boat is not None:
                if self.phase == "board":
                    if boat.capacity_used >= party_size or (
                        boat.capacity_used > 0 and (not staging_troops or self.wait_ticks >= 12)
                    ):
                        self.phase = "deliver"
                        self.wait_ticks = 0
                    else:
                        self.wait_ticks += 1
                        if dist(boat.pos, staging_wet) > 0.25:
                            emit(boat, "move", point=staging_wet)
                        else:
                            emit(boat, "guard")
                            for soldier in staging_troops[: max(0, party_size - boat.capacity_used)]:
                                if dist(soldier.pos, staging_beach) > 1.2:
                                    emit(soldier, "move", point=staging_beach)
                                else:
                                    emit(soldier, "board", boat.id)

                if self.phase == "deliver":
                    if boat.capacity_used == 0:
                        self.phase = "done"
                        emit(boat, "guard")
                    else:
                        shift = (0, 2, -2, 4, -4)[self.unload_attempts % 5] * facing
                        tx = min(self.grid.width - 2.5, max(1.5, landing_beach[0] + shift))
                        target_land = (tx, landing_beach[1])
                        target_wet = (tx, landing_wet[1])
                        if dist(boat.pos, target_wet) > 0.45:
                            emit(boat, "move", point=target_wet)
                        else:
                            emit(boat, "unload", point=target_land)
                            self.unload_attempts += 1

            for soldier in landed_troops:
                foe = pick_target(soldier, medium_only="land")
                if foe is not None:
                    emit(soldier, "attack", foe.id)
                elif dist(soldier.pos, inland_target) > 1.5:
                    emit(soldier, "assault", point=inland_target)
                else:
                    emit(soldier, "guard")

        elif self.role == "shore_army_defender":
            shore_post = self.brief["shore_post"]
            allies = set(view.allies)
            land_hostiles = [c for c in hostiles if types[c.kind].medium == "land" and not types[c.kind].footprint]
            remembered_land = [
                c
                for c in view.memory
                if c.owner not in allies and types[c.kind].medium == "land" and not types[c.kind].footprint
            ]
            for u in view.own:
                if u.inside:
                    continue
                spec = types[u.kind]
                if spec.footprint:
                    emit(u, "guard")
                elif land_hostiles:
                    foe = min(land_hostiles, key=lambda c: (dist(u.pos, c.pos), c.hp, c.id))
                    emit(u, "attack", foe.id)
                elif remembered_land:
                    target = min(remembered_land, key=lambda c: (dist(u.pos, c.pos), c.id)).pos
                    emit(u, "assault", point=target)
                elif dist(u.pos, shore_post) > 1.5:
                    emit(u, "assault", point=shore_post)
                else:
                    emit(u, "guard")

        return tuple(orders.values())


def controllers(
    config: CoastalConfig | Mapping, *, rules: Rules | None = None, limits: Limits = Limits()
) -> dict[int, CoastalPolicy]:
    """Build strictly isolated per-seat controllers using only public rules and public briefs."""
    rules = Rules.load() if rules is None else rules
    _, briefs = _plan(config, rules=rules, limits=limits)
    return {seat: CoastalPolicy(rules, brief) for seat, brief in sorted(briefs.items())}


def setup(
    config: CoastalConfig | Mapping,
    *,
    rules: Rules | None = None,
    trace: bool = True,
    limits: Limits = Limits(),
    systems: dict | None = None,
) -> tuple[World, dict[int, CoastalPolicy]]:
    """Construct a fresh World and isolated seat controllers for a coastal scenario."""
    rules = Rules.load() if rules is None else rules
    scenario, briefs = _plan(config, rules=rules, limits=limits)
    if systems is not None:
        scenario = dict(scenario, systems=systems)
    world = reset_scenario(scenario, rules=rules, trace=trace)
    bots = {seat: CoastalPolicy(rules, brief) for seat, brief in sorted(briefs.items())}
    return world, bots


def make_factory(limits: Limits = Limits()):
    """Return a Session factory for mode='coastal-v1' enforcing the given Limits."""
    if not isinstance(limits, Limits):
        raise TypeError("limits must be a Limits instance")

    def _factory(
        cfg: dict, *, seed: int, rules: Rules, reverse: bool
    ) -> tuple[World, dict[int, CoastalPolicy]]:
        config = replace(check_limits(cfg, rules=rules, limits=limits), seed=seed, reverse=reverse)
        return setup(config, rules=rules, trace=True, limits=limits)

    return _factory


def factories(limits: Limits = Limits()) -> dict[str, Callable]:
    """Return a Session factory registry for mode='coastal-v1' enforcing the given Limits."""
    return {"coastal-v1": make_factory(limits)}


def factory(cfg: dict, *, seed: int, rules: Rules, reverse: bool) -> tuple[World, dict[int, CoastalPolicy]]:
    """Declarative Session factory for mode='coastal-v1' using default Limits()."""
    limits = Limits()
    config = replace(check_limits(cfg, rules=rules, limits=limits), seed=seed, reverse=reverse)
    return setup(config, rules=rules, trace=True, limits=limits)


FACTORIES = {"coastal-v1": factory}


def session(
    config: CoastalConfig | Mapping,
    *,
    manual=None,
    policies=None,
    rules: Rules | None = None,
    limits: Limits = Limits(),
) -> Session:
    """Create a Session for a coastal scenario with native policies and optional manual takeover."""
    cfg = _prepare_config(config, limits)
    return Session.create(
        "coastal-v1",
        cfg.to_dict(),
        manual=manual,
        policies=policies,
        seed=cfg.seed,
        reverse=cfg.reverse,
        interval=cfg.interval_s,
        rules=rules,
        factories=factories(limits),
        limits=limits,
    )


def advance(
    game: Session,
    *,
    steps: int | None = None,
    until: float | None = None,
    orders: Mapping[int, object] | Callable[[Session], Mapping[int, object]] | None = None,
    ticks: int | None = None,
) -> Step:
    """Small reusable runner that steps a Session for bounded turns or until a target time."""
    if steps is not None:
        integer(steps, 0)
    target_tick = None
    if until is not None:
        target_tick = round(number(until, 0) * game.hz)
        if abs(target_tick / game.hz - until) > 1e-8:
            raise ValueError("until must align with session ticks")
    count = 0
    while not game.done:
        if steps is not None and count >= steps:
            break
        if target_tick is not None and game.tick >= target_tick:
            break
        step_ticks = game.interval_ticks if ticks is None else integer(ticks, 1)
        if target_tick is not None:
            step_ticks = min(step_ticks, target_tick - game.tick)
            if step_ticks <= 0:
                break
        if callable(orders):
            batch = orders(game)
        elif orders is not None:
            batch = orders
        else:
            batch = {seat: () for seat in game.required}
        game.step(batch, ticks=step_ticks)
        count += 1
    return game.turn


# ---- Verifiable end-of-scenario metrics ----


def _mean_or_none(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 4) if values else None


def summarize(source: World | Session, *, rules: Rules | None = None, exit_radius: float = 6.0) -> dict:
    """Compute verifiable coastal metrics from engine events and report.

    Missing/empty series are reported as None (JSON null). Timeouts are never
    counted as wins and are flagged with unfinished=True.
    """
    number(exit_radius, 0.5)
    if isinstance(source, Session):
        events = source.referee_events()
        rep = source.referee_report()
        hz = source.hz
        active_rules = rules or Rules.load()
        live_positions = {
            u.id: u.pos
            for seat in source.seats
            for u in source.observe(seat).own
            if not u.inside
        }
    elif isinstance(source, World):
        events = tuple(source.events)
        rep = report(source)
        hz = source.hz
        active_rules = rules or source.rules
        live_positions = {uid: u.pos for uid, u in source.units.items() if not u.inside}
    else:
        raise TypeError("summarize expects a World or Session")

    types = active_rules.types
    status = rep["status"]
    winners = list(rep["winners"]) if status == "win" else []
    unfinished = status in ("running", "timeout")

    # Map every spawned actor to its metadata from authoritative spawn events.
    actors: dict[int, dict] = {}
    dock_queues: dict[int, deque] = defaultdict(deque)
    dock_busy_until: dict[int, int] = {}
    trained_ships: dict[int, dict] = {}

    train_times_s: list[float] = []
    train_delays_s: list[float] = []
    launch_delays_s: list[float] = []
    exit_delays_s: list[float] = []
    ships_queued = 0
    ships_trained = 0
    ships_cancelled = 0
    ships_interrupted = 0
    sunk_before_exit = 0
    first_trained_s: float | None = None
    first_exit_s: float | None = None

    shots_by_kind: Counter = Counter()
    damage_by_kind: defaultdict[str, float] = defaultdict(float)
    damage_by_seat: defaultdict[str, float] = defaultdict(float)
    damage_by_seat_kind: defaultdict[str, defaultdict[str, float]] = defaultdict(lambda: defaultdict(float))
    kills_by_kind: Counter = Counter()
    fort_damage = 0.0
    ship_damage = 0.0
    land_damage = 0.0
    total_damage = 0.0

    ship_to_land_total = 0.0
    ship_to_land_structures = 0.0
    ship_to_land_units = 0.0
    ship_to_land_hits = 0
    ship_to_land_by_weapon: defaultdict[str, float] = defaultdict(float)
    first_ship_to_land_s: float | None = None

    boarded_total = 0
    unloaded_total = 0
    lost_at_sea_total = 0
    first_board_s: float | None = None
    first_unload_s: float | None = None
    board_tick_by_unit: dict[int, int] = {}
    transit_delays_s: list[float] = []
    landing_positions: list[list[float]] = []
    amphibious_by_seat: defaultdict[str, Counter] = defaultdict(Counter)

    losses_by_seat: defaultdict[str, Counter] = defaultdict(Counter)
    losses_by_kind: Counter = Counter()
    ship_losses_by_seat: Counter = Counter()
    land_losses_by_seat: Counter = Counter()
    structure_losses_by_seat: Counter = Counter()

    def _check_exit(uid: int, pos: tuple[float, float], tick: int):
        nonlocal first_exit_s
        rec = trained_ships.get(uid)
        if not rec or rec["exited_tick"] is not None or rec["dead"]:
            return
        if hypot(pos[0] - rec["dock_pos"][0], pos[1] - rec["dock_pos"][1]) >= exit_radius:
            rec["exited_tick"] = tick
            delay_s = (tick - rec["trained_tick"]) / hz
            exit_delays_s.append(delay_s)
            if first_exit_s is None:
                first_exit_s = round(tick / hz, 4)

    for ev in events:
        kind = ev["event"]
        tick = ev["tick"]
        actor = ev["actor"]

        if kind == "spawn":
            actors[actor] = {
                "owner": ev["owner"],
                "kind": ev["kind_name"],
                "pos": tuple(ev["pos"]),
                "spawn_tick": tick,
            }

        elif kind == "queued":
            item = ev["item"]
            spec = types.get(item)
            if spec and spec.medium == "water" and not spec.footprint:
                ships_queued += 1
                nominal = max(1, round(spec.seconds * hz))
                dock_queues[actor].append((tick, item, nominal))

        elif kind == "cancelled":
            item = ev["item"]
            spec = types.get(item)
            if spec and spec.medium == "water" and not spec.footprint:
                ships_cancelled += 1
                if dock_queues[actor]:
                    dock_queues[actor].popleft()

        elif kind == "interrupted":
            item = ev["item"]
            spec = types.get(item)
            if spec and spec.medium == "water" and not spec.footprint:
                ships_interrupted += 1
                if dock_queues[actor]:
                    dock_queues[actor].popleft()

        elif kind == "trained":
            item = ev["kind_name"]
            spec = types.get(item)
            if spec and spec.medium == "water" and not spec.footprint:
                ships_trained += 1
                if first_trained_s is None:
                    first_trained_s = round(tick / hz, 4)
                dock_info = actors.get(actor)
                dock_pos = dock_info["pos"] if dock_info else (0.0, 0.0)
                if dock_queues[actor]:
                    q_tick, _, nominal = dock_queues[actor].popleft()
                    start_tick = max(q_tick, dock_busy_until.get(actor, q_tick))
                    expected = start_tick + nominal
                    dock_busy_until[actor] = tick
                    train_times_s.append((tick - q_tick) / hz)
                    train_delays_s.append(max(0.0, (tick - expected) / hz))
                trained_ships[ev["target"]] = {
                    "dock_pos": dock_pos,
                    "trained_tick": tick,
                    "start_tick": None,
                    "exited_tick": None,
                    "dead": False,
                }

        elif kind == "start":
            rec = trained_ships.get(actor)
            if rec and rec["start_tick"] is None:
                rec["start_tick"] = tick
                launch_delays_s.append((tick - rec["trained_tick"]) / hz)
            if "pos" in ev:
                _check_exit(actor, ev["pos"], tick)

        elif kind in ("arrive", "sidestep", "blocked"):
            if "pos" in ev:
                _check_exit(actor, ev["pos"], tick)

        elif kind == "fire":
            src = actors.get(actor)
            if src:
                shots_by_kind[src["kind"]] += ev["shots"]

        elif kind == "damage":
            amt = float(ev["damage"])
            total_damage += amt
            weapon = ev["weapon"]
            src = actors.get(actor)
            victim = actors.get(ev["target"])
            damage_by_kind[weapon] += amt
            if src:
                owner_key = str(src["owner"])
                damage_by_seat[owner_key] += amt
                damage_by_seat_kind[owner_key][weapon] += amt
            src_spec = types.get(weapon)
            if src_spec:
                if src_spec.footprint:
                    fort_damage += amt
                elif src_spec.medium == "water":
                    ship_damage += amt
                else:
                    land_damage += amt
            if src_spec and src_spec.medium == "water" and not src_spec.footprint and victim:
                v_spec = types.get(victim["kind"])
                if v_spec and v_spec.medium == "land":
                    ship_to_land_total += amt
                    ship_to_land_hits += 1
                    ship_to_land_by_weapon[weapon] += amt
                    if v_spec.footprint:
                        ship_to_land_structures += amt
                    else:
                        ship_to_land_units += amt
                    if first_ship_to_land_s is None:
                        first_ship_to_land_s = round(tick / hz, 4)

        elif kind == "death":
            owner_key = str(ev["owner"])
            vkind = ev["kind_name"]
            losses_by_seat[owner_key][vkind] += 1
            losses_by_kind[vkind] += 1
            v_spec = types.get(vkind)
            if v_spec:
                if v_spec.footprint:
                    structure_losses_by_seat[owner_key] += 1
                elif v_spec.medium == "water":
                    ship_losses_by_seat[owner_key] += 1
                else:
                    land_losses_by_seat[owner_key] += 1
            killer = actors.get(ev.get("source", 0))
            if killer:
                kills_by_kind[killer["kind"]] += 1
            if "pos" in ev:
                _check_exit(actor, ev["pos"], tick)
            rec = trained_ships.get(actor)
            if rec:
                rec["dead"] = True
                if rec["exited_tick"] is None:
                    sunk_before_exit += 1
            if ev.get("reason") == "carrier_lost":
                lost_at_sea_total += 1
                amphibious_by_seat[owner_key]["lost_at_sea"] += 1

        elif kind == "boarded":
            carrier = actors.get(ev["carrier"])
            c_spec = types.get(carrier["kind"]) if carrier else None
            if c_spec and c_spec.transport:
                boarded_total += 1
                board_tick_by_unit[actor] = tick
                if first_board_s is None:
                    first_board_s = round(tick / hz, 4)
                passenger = actors.get(actor)
                if passenger:
                    amphibious_by_seat[str(passenger["owner"])]["boarded"] += 1

        elif kind == "unloaded":
            carrier = actors.get(ev["carrier"])
            c_spec = types.get(carrier["kind"]) if carrier else None
            if c_spec and c_spec.transport:
                unloaded_total += 1
                if first_unload_s is None:
                    first_unload_s = round(tick / hz, 4)
                if actor in board_tick_by_unit:
                    transit_delays_s.append((tick - board_tick_by_unit.pop(actor)) / hz)
                landing_positions.append([round(ev["pos"][0], 4), round(ev["pos"][1], 4)])
                passenger = actors.get(actor)
                if passenger:
                    amphibious_by_seat[str(passenger["owner"])]["unloaded"] += 1

    # Also check final live positions when a live World was provided.
    for uid, pos in live_positions.items():
        _check_exit(uid, pos, rep["tick"])

    seat_keys = sorted(rep["players"], key=int)
    return {
        "status": status,
        "winners": winners,
        "unfinished": unfinished,
        "timed_out": status == "timeout",
        "time_s": rep["time"],
        "tick": rep["tick"],
        "hz": hz,
        "seed": rep["seed"],
        "rules": rep["rules"],
        "fingerprint": rep["fingerprint"],
        "losses": {
            "total": sum(losses_by_kind.values()),
            "by_kind": dict(sorted(losses_by_kind.items())),
            "by_seat": {k: dict(sorted(losses_by_seat[k].items())) for k in seat_keys},
            "loss_value_by_seat": {k: rep["players"][k]["loss_value"] for k in seat_keys},
            "ship_losses_by_seat": {k: ship_losses_by_seat[k] for k in seat_keys},
            "land_losses_by_seat": {k: land_losses_by_seat[k] for k in seat_keys},
            "structure_losses_by_seat": {k: structure_losses_by_seat[k] for k in seat_keys},
        },
        "shipbuilding": {
            "ships_queued": ships_queued,
            "ships_trained": ships_trained,
            "ships_cancelled": ships_cancelled,
            "ships_interrupted": ships_interrupted,
            "ships_exited": len(exit_delays_s),
            "sunk_before_exit": sunk_before_exit,
            "exit_radius": exit_radius,
            "first_ship_trained_s": first_trained_s,
            "first_ship_exit_s": first_exit_s,
            "mean_train_time_s": _mean_or_none(train_times_s),
            "mean_train_delay_s": _mean_or_none(train_delays_s),
            "mean_launch_delay_s": _mean_or_none(launch_delays_s),
            "mean_exit_delay_s": _mean_or_none(exit_delays_s),
        },
        "fire_sources": {
            "total_damage": round(total_damage, 4),
            "fort_damage": round(fort_damage, 4),
            "ship_damage": round(ship_damage, 4),
            "land_damage": round(land_damage, 4),
            "shots_by_kind": dict(sorted(shots_by_kind.items())),
            "damage_by_kind": {k: round(v, 4) for k, v in sorted(damage_by_kind.items())},
            "damage_by_seat": {k: round(damage_by_seat[k], 4) for k in seat_keys},
            "damage_by_seat_kind": {
                k: {wk: round(val, 4) for wk, val in sorted(damage_by_seat_kind[k].items())}
                for k in seat_keys
            },
            "kills_by_kind": dict(sorted(kills_by_kind.items())),
        },
        "ship_to_land": {
            "total_damage": round(ship_to_land_total, 4),
            "to_structures": round(ship_to_land_structures, 4),
            "to_units": round(ship_to_land_units, 4),
            "hits": ship_to_land_hits,
            "by_weapon": {k: round(v, 4) for k, v in sorted(ship_to_land_by_weapon.items())},
            "first_hit_s": first_ship_to_land_s,
        },
        "amphibious": {
            "boarded": boarded_total,
            "unloaded": unloaded_total,
            "lost_at_sea": lost_at_sea_total,
            "first_board_s": first_board_s,
            "first_unload_s": first_unload_s,
            "mean_transit_s": _mean_or_none(transit_delays_s),
            "landing_positions": landing_positions,
            "by_seat": {
                k: {
                    "boarded": amphibious_by_seat[k]["boarded"],
                    "unloaded": amphibious_by_seat[k]["unloaded"],
                    "lost_at_sea": amphibious_by_seat[k]["lost_at_sea"],
                }
                for k in seat_keys
            },
        },
    }
