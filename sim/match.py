"""Generate skirmishes. Seat count, relations, plans, map and rules are external inputs."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import json
from math import cos, sin, tau, ceil, dist
from pathlib import Path

from .contention import origins
from .map import Grid
from .model import Slot
from .progression import prepare
from .rules import Rules, RESOURCES, cost, digest, integer, number
from .run import run
from .settlement import Governor
from .world import World

TERRAINS = ("open", "coast", "islands")


@dataclass(frozen=True)
class Match:
    teams: tuple[int | None, ...] = (None, None)
    strategies: tuple[str, ...] = ()
    terrain: str = "open"
    spacing: int = 36
    limit_s: int = 3000
    hz: int = 2
    interval: float = 3
    cap: int = 100
    stock: tuple[int, ...] | None = None
    rotation: int = 0
    civs: tuple[str, ...] = ()
    ages: tuple[int, ...] = ()

    def __post_init__(self):
        object.__setattr__(self, "teams", tuple(self.teams))
        object.__setattr__(self, "strategies", tuple(self.strategies))
        if self.strategies and len(self.strategies) != len(self.teams):
            raise ValueError("one strategy per seat is required")
        for key in ("civs", "ages"):
            values = getattr(self, key)
            if (not isinstance(values, (tuple, list))
                    or values and len(values) != len(self.teams)):
                raise ValueError(f"expected {key} for every seat")
            object.__setattr__(self, key, tuple(values))
        if any(not isinstance(k, str) for k in self.civs):
            raise ValueError("expected civilization names")
        for age in self.ages:
            integer(age, 1)
        if self.terrain not in TERRAINS:
            raise ValueError("unknown skirmish terrain")
        if self.stock is not None:
            object.__setattr__(self, "stock", cost(self.stock))
        integer(self.spacing, 25)
        integer(self.rotation)
        integer(self.hz, 1)
        integer(self.cap, 1)
        number(self.limit_s, 0.001)
        number(self.interval, 0.001)
        if not float(self.interval * self.hz).is_integer():
            raise ValueError("policy interval must align with world steps")
        sides = {Slot(i, team).side for i, team in enumerate(self.teams, 1)}
        if len(sides) < 2:
            raise ValueError("a match needs at least two sides")


def openings(source=None):
    """Allow either a path or an in-memory JSON document for experimental plans."""
    if isinstance(source, dict):
        return source
    path = Path(source) if source else Path(__file__).with_name("openings.json")
    return json.loads(path.read_text(encoding="utf8"))


def _validate(book, rules, plans):
    if book["schema"] != "sim.openings.v1":
        raise ValueError("expected sim.openings.v1")
    groups = ("base", "worker", "house", "port", "fisher", "field")
    names = {book[key] for key in groups} | set(book["depots"].values())
    names.update(name for name, *_ in book["start"])
    names.update(name for row in book["develop"] for name in row)
    if number(book.get("site_variation", 0)) >= 1:
        raise ValueError("site variation must be a fraction in [0,1)")
    if type(book.get("rotate_orders", False)) is not bool:
        raise ValueError("rotate_orders must be boolean")
    if type(book.get("public_roster", False)) is not bool:
        raise ValueError("public_roster must be boolean")
    tactics = book["tactics"]
    for name in ("min_remaining", "shelter", "siege_cap"):
        integer(tactics[name])
    for name in ("camp_distance", "danger", "search_s"):
        number(tactics[name], 0.001)
    ages = len(book["labor"])
    if not ages or len(book["develop"]) != ages or set(book["depots"]) - set(RESOURCES):
        raise ValueError("inconsistent resource or age definitions")
    for weights in book["labor"]:
        if not sum(cost(weights)):
            raise ValueError("empty economic allocation")
    for plan in plans:
        if plan not in book["plans"]:
            raise ValueError(f"unknown strategy {plan!r}")
        cfg = book["plans"][plan]
        integer(cfg["fish"])
        integer(cfg["wave"], 1)
        for column in ("army", "fleet", "workers", "force"):
            if len(cfg[column]) != ages:
                raise ValueError(f"expected {ages} age entries in {plan}.{column}")
        for n in cfg["workers"] + cfg["force"]:
            integer(n)
        names.update(name for row in cfg["army"] + cfg["fleet"] for name in row)
    if missing := names - rules.types.keys():
        raise ValueError(f"missing types for this opening: {sorted(missing)}")
    if missing := set(book["upgrades"]) - rules.techs.keys():
        raise ValueError(f"missing upgrades: {sorted(missing)}")


def site_groups(book, rows, key="site_groups"):
    """Relative tile offsets for actual sites or optional layout reservations."""
    raw = book.get(key, [None] * len(rows))
    if not isinstance(raw, (list, tuple)) or len(raw) != len(rows):
        raise ValueError("expected one optional group per opening site")
    result = []
    for group in raw:
        if group is None:
            result.append(((0, 0),))
            continue
        if not isinstance(group, (tuple, list)) or not group:
            raise ValueError("empty or malformed opening site group")
        points = []
        for point in group:
            if (not isinstance(point, (tuple, list)) or len(point) != 2
                    or any(type(x) is not int for x in point)):
                raise ValueError("site offsets must be integer tile pairs")
            points.append(tuple(point))
        if len(set(points)) != len(points):
            raise ValueError("duplicate opening site offsets")
        result.append(tuple(points))
    return tuple(result)


def _layout(cfg, reverse, book=None):
    """Open ring, continuous coast, or a separate island for every start."""
    n = len(cfg.teams)
    if cfg.terrain == "islands":
        from .islands import layout

        grid, points = layout(n, cfg.spacing, (book or {}).get("islands", {}))
    elif cfg.terrain == "coast":
        width = 32 + (n - 1) * cfg.spacing
        points = [(16 + i * cfg.spacing, 15) for i in range(n)]
        grid = Grid.plain(width, 36, water_y=20)
    else:
        r = cfg.spacing / (2 * sin(tau / (2 * n)))
        size = ceil(r) + 16
        grid = Grid.plain(2 * size, 2 * size)
        points = [
            (size - round(r * cos(i * tau / n)), size + round(r * sin(i * tau / n))) for i in range(n)
        ]
    homes = {}
    for i in range(n):
        x, y = points[(i + cfg.rotation) % n]
        homes[i + 1] = (grid.width - x if reverse else x, y)
    return grid, homes


def setup(cfg, *, seed=0, rules=None, book=None, trace=False, reverse=False):
    rules = rules or Rules.load()
    book = openings(book)
    plans = cfg.strategies or (book["default"],) * len(cfg.teams)
    _validate(book, rules, plans)
    wildlife_ctx = None
    if isinstance(book.get("systems"), dict) and "wildlife" in book["systems"]:
        from .wildlife import _verified_opening_context, verify_opening
        origin = verify_opening(book, rules)
        if isinstance(origin, dict) and "release" in origin and "opening" in origin:
            wildlife_ctx = _verified_opening_context(
                rules.fingerprint,
                digest(book["systems"]["wildlife"]),
                origin["opening"]["verified"] is True,
            )
    if cfg.ages and max(cfg.ages) > len(book["labor"]):
        raise ValueError("opening does not support requested age")
    if book.get("landscape") is not None:
        from .landscape import layout
        grid, homes, sites = layout(cfg, reverse, book, seed)
        book = dict(book, terrain_kind=cfg.terrain)
    else:
        grid, homes = _layout(cfg, reverse, book)
        sites = ()

    def inward(x):
        return 1 if (x < grid.width / 2 or (x == grid.width / 2 and not reverse)) else -1

    slots = [
        Slot(
            i,
            team,
            stock=book["stock"] if cfg.stock is None else cfg.stock,
            cap=cfg.cap,
            facing=inward(homes[i][0]),
            age=cfg.ages[i - 1] if cfg.ages else 1,
            civ=cfg.civs[i - 1] if cfg.civs else "",
        )
        for i, team in enumerate(cfg.teams, 1)
    ]
    world_kwargs = dict(
        seed=seed,
        rules=rules,
        hz=cfg.hz,
        trace=trace,
        limit_s=cfg.limit_s,
        victory="conquest",
        systems=book.get("systems"),
        order_origins=origins(len(cfg.teams), cfg.rotation) if book.get("rotate_orders", False) else None,
        public_roster=book.get("public_roster", False),
    )
    if wildlife_ctx is not None:
        with wildlife_ctx:
            w = World(grid, slots, **world_kwargs)
    else:
        w = World(grid, slots, **world_kwargs)
    policy = Governor
    shift_water = 0
    if cfg.terrain == "islands":
        from .islands import DEFAULT_SHORE_DISTANCE, IslandGovernor

        policy = IslandGovernor
        shore = book.get("islands", {}).get("shore_distance", DEFAULT_SHORE_DISTANCE)
        shift_water = shore - DEFAULT_SHORE_DISTANCE
    control = {}
    # A shared offset makes resource variation paired even under left-right reversal.
    offset = w.rng("sites").choice((-1, 0, 1))
    jitter = book.get("site_variation", 0)
    wildlife_mod = w.systems.wildlife if w.systems is not None else None
    raw_sources = book.get("site_sources")
    tracked = (raw_sources if wildlife_mod is not None and isinstance(raw_sources, (list, tuple))
               and len(raw_sources) == len(book["sites"]) else [None] * len(book["sites"]))
    amounts = []
    for row, source in zip(book["sites"], tracked):
        raw_amount = integer(row[3], 1)
        factor = w.rng("supply").uniform(1 - jitter, 1 + jitter)
        amounts.append(raw_amount if (wildlife_mod is not None and wildlife_mod.tracks(source))
                       else max(1, round(raw_amount * factor)))
    groups = site_groups(book, book["sites"])
    blocking = book.get("site_blocking", [False] * len(groups))
    if (not isinstance(blocking, (list, tuple)) or len(blocking) != len(groups)
            or any(type(v) is not bool for v in blocking)):
        raise ValueError("expected one blocking flag per opening site")
    for row, blocks in zip(book["sites"], blocking):
        if blocks and (row[0] != "wood" or len(row) > 4 and row[4] != "land"):
            raise ValueError("only land wood sites can block movement")
    landscape = book.get("landscape")
    if "site_reservations" in book and (not landscape or not landscape.get("enabled", True)):
        raise ValueError("site reservations require a generated landscape")
    sources = book.get("site_sources", [None] * len(amounts))
    extra = book.get("landscape_sources", {})
    if not isinstance(sources, (list, tuple)) or len(sources) != len(amounts):
        raise ValueError("expected one optional harvest source per opening site")
    if not isinstance(extra, dict) or set(extra) - set(RESOURCES):
        raise ValueError("invalid generated resource sources")
    for row, amount, source, group, blocks in zip(book["sites"], amounts, sources, groups, blocking):
        if source is not None:
            if w.harvest is None:
                raise ValueError("opening sources require the harvest system")
            medium = row[4] if len(row) > 4 else "land"
            w.harvest.check(source, row[0], medium)
            if wildlife_mod is not None and wildlife_mod.tracks(source):
                per_node, extra_units = divmod(amount, len(group))
                if not per_node:
                    raise ValueError("opening site has less supply than group members")
                if extra_units:
                    wildlife_mod.check(row[0], medium, 0, blocks, source=source, amount=per_node + 1)
                wildlife_mod.check(row[0], medium, 0, blocks, source=source, amount=per_node)
    for kind, source in extra.items():
        if w.harvest is None:
            raise ValueError("landscape sources require the harvest system")
        w.harvest.check(source, kind, "land")
        if wildlife_mod is not None and wildlife_mod.tracks(source):
            raise ValueError(f"landscape_sources cannot use wildlife source {source!r}")
    for slot, plan in zip(slots, plans):
        k = slot.id
        x, y = homes[k]
        orient = slot.facing
        seat_book = prepare(rules, book, slot.civ)
        _validate(seat_book, rules, [plan])
        w.spawn(k, seat_book["base"], (x, y))
        for name, dx, dy in seat_book["start"]:
            w.spawn(k, name, (x + orient * dx, y + dy))
        for row, amount, source, group, blocks in zip(book["sites"], amounts, sources, groups, blocking):
            kind, dx, dy, _, *media = row
            medium = media[0] if media else "land"
            if medium == "water" and cfg.terrain == "open":
                continue
            if medium == "water":
                dy += shift_water
            shift = offset if abs(dx) >= 5 else 0
            per_node, extra_units = divmod(amount, len(group))
            if not per_node:
                raise ValueError("opening site has less supply than group members")
            for i, (ox, oy) in enumerate(group):
                w.resource(kind, (x + orient * (dx + shift + ox), y + dy + oy),
                           per_node + (i < extra_units), medium=medium, source=source, blocks=blocks)
        rivals = [pos for i, pos in homes.items() if not w.allied(i, k)]
        rivals.sort(key=lambda pos: dist(pos, (x, y)))
        # Only public terrain, starting locations and rules cross the policy boundary.
        control[k] = policy(grid.rows, rules, seat_book, plan, homes[k], rivals, cfg.cap, orient)
    for kind, pos, amount, medium, blocks in sites:
        w.resource(kind, pos, amount, medium=medium, blocks=blocks, source=extra.get(kind))
    if book.get("wildlife") is not None:
        from .wildlife import populate
        populate(w, cfg, homes, book["wildlife"], seed)
    if w.livestock:
        # Resolve initial possession after all slots have spawned.
        w.livestock.capture(w)
    return w, control


def play(cfg, *, seed=0, rules=None, book=None, trace=False, reverse=False):
    book = openings(book)
    w, bots = setup(cfg, seed=seed, rules=rules, book=book, trace=trace, reverse=reverse)
    result = run(w, bots, interval=cfg.interval)
    for k, bot in bots.items():
        result["players"][str(k)]["strategy"] = bot.name
    result.update(mode="match", config=asdict(cfg), openings=digest(book), reverse=reverse)
    if trace:
        result["trace"] = w.events
    return result
