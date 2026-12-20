"""Paired skirmishes of user-selected armies. No game rules live in the matchup runner."""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass
from math import ceil, sqrt, hypot
from statistics import mean

from .map import Grid
from .model import Order, Slot
from .rules import Rules, integer, number
from .run import run
from .world import World

TACTICS = ("charge", "focus", "kite", "guard")
TERRAINS = ("auto", "open", "choke", "water", "shore")


def formation(value):
    """Parse a CLI shorthand, a {kind: count} mapping or an ordered list of pairs."""
    if isinstance(value, str):
        pairs = []
        for part in value.split(","):
            name, sep, count = part.strip().partition(":")
            pairs.append((name.strip(), int(count) if sep else 1))
    else:
        pairs = list(value.items()) if isinstance(value, dict) else list(value)
    if not pairs or len({k for k, n in pairs}) != len(pairs):
        raise ValueError("provide a non-empty composition with unique unit names")
    return tuple((k, integer(n, 1)) for k, n in pairs)


@dataclass(frozen=True, slots=True)
class Army:
    roster: tuple
    tactic: str = "charge"
    techs: tuple[str, ...] = ()
    civ: str = ""
    age: int = 4

    def __post_init__(self):
        object.__setattr__(self, "roster", formation(self.roster))
        object.__setattr__(self, "techs", tuple(self.techs))
        integer(self.age, 1)
        if not isinstance(self.civ, str):
            raise ValueError("civilization must be a string")
        if self.tactic not in TACTICS:
            raise ValueError(f"unknown tactic {self.tactic}")


@dataclass(frozen=True, slots=True)
class Arena:
    left: Army
    right: Army
    distance: float = 12
    terrain: str = "auto"
    limit_s: int = 180
    interval: float = 1.
    hz: int = 4
    gap: int = 3
    jitter: float = 0
    systems: dict | None = None     # optional sim.systems settings; None keeps the old engine

    def __post_init__(self):
        if self.systems is not None and not isinstance(self.systems, dict):
            raise ValueError("arena systems must be a mapping or None")
        number(self.distance, 1)
        integer(self.limit_s, 1)
        integer(self.hz, 1)
        integer(self.gap, 1)
        if number(self.jitter) > .45:
            raise ValueError("jitter must be 0 to 0.45 tiles")
        if self.terrain not in TERRAINS:
            raise ValueError("unknown terrain type")
        if self.terrain == "choke" and self.distance < 4:
            raise ValueError("a choke requires at least 4 tiles between armies")


def _layout(arena, rules):
    media = set()
    for army in (arena.left, arena.right):
        for name, _ in army.roster:
            if name not in rules.types or rules.types[name].footprint:
                raise ValueError(f"expected a mobile unit, got {name!r}")
            media.add(rules.types[name].medium)
    terrain = arena.terrain
    if terrain == "auto":
        terrain = "shore" if len(media) > 1 else "water" if "water" in media else "open"
    if terrain != "shore" and media != ({"water"} if terrain == "water" else {"land"}):
        raise ValueError(f"units cannot spawn on {terrain!r}")
    n = max(sum(c for _, c in army.roster) for army in (arena.left, arena.right))
    files = max(1, ceil(sqrt(n*2)))
    depth = ceil(n/files)
    margin = max(9, depth*2+3)
    width = 2*ceil(arena.distance/2+margin)
    half = max(9, files+3, arena.gap)
    rows = []
    for y in range(half*2):
        water = terrain == "water" or (terrain == "shore" and y >= half)
        line = ["~" if water else "."] * width
        if terrain == "choke" and not -(arena.gap//2) <= y-half < ceil(arena.gap/2):
            line[width//2-1:width//2+1] = "##"
        rows.append("".join(line))
    return Grid(rows), files, terrain


def _fighter(tactic, rally, types, width, height):
    def controller(view):
        enemies = [c for c in view.visible if c.owner not in view.allies]
        by_medium = {}
        for u in view.own:
            s = types[u.kind]
            if tactic == "guard":
                action = Order(u.id, "guard")
            else:
                key = (s.medium, s.reach < 1)
                if key not in by_medium:
                    pool = [c for c in enemies if not key[1] or types[c.kind].medium == key[0]]
                    by_medium[key] = pool
                pool = by_medium[key]
                action = Order(u.id, "assault", point=rally[s.medium])
                if tactic != "charge" and pool and s.attack:
                    def distance(o):
                        return hypot(o.pos[0]-u.pos[0], o.pos[1]-u.pos[1])
                    target = min(pool, key=lambda c: (max(0, distance(c)-s.reach-1), c.hp, distance(c), c.id))
                    action = Order(u.id, "attack", target.id)
                    if tactic == "kite" and s.reach > 1 and u.ready > view.tick:
                        nearest = min(pool, key=distance)
                        d = distance(nearest)
                        if .01 < d < s.reach:
                            dx = (u.pos[0]-nearest.pos[0])*2/d
                            dy = (u.pos[1]-nearest.pos[1])*2/d
                            x = min(width-.05, max(.05, u.pos[0]+dx))
                            y = min(height-.05, max(.05, u.pos[1]+dy))
                            action = Order(u.id, "move", point=(x, y))
            if u.order != action:
                yield action
    return controller


def settings(arena):
    """Plain record of an Arena. An unset ``systems`` is omitted so old records stay equal."""
    data = asdict(arena)
    if data["systems"] is None:
        del data["systems"]
    return data


def setup(arena, *, seed=0, rules=None, reverse=False, trace=True):
    """Logical players retain their roster and RNG when their physical ends swap."""
    rules = rules or Rules.load()
    grid, files, terrain = _layout(arena, rules)
    sides = (arena.left, arena.right)
    slots = [Slot(i, age=a.age, techs=a.techs, civ=a.civ, facing=1 if (i == 1) != reverse else -1)
             for i, a in enumerate(sides, 1)]
    w = World(grid, slots, seed=seed, rules=rules, hz=arena.hz, limit_s=arena.limit_s,
              victory="last_standing", trace=trace, systems=arena.systems)
    controllers = {}
    mid = grid.height//2
    for owner, army in enumerate(sides, 1):
        sign = 1 if (owner == 1) != reverse else -1
        front = (grid.width-sign*arena.distance)/2
        ranks = {"land": [], "water": []}
        for name, n in army.roster:
            ranks[rules.types[name].medium].extend([name]*n)
        rally = {}
        for medium, units in ranks.items():
            if not units:
                continue
            offset = (-1 if medium == "land" else 1) if terrain == "shore" else 0
            middle = mid + offset * max(1, files/2)
            rally[medium] = (grid.width-front, middle)
            for i, name in enumerate(units):
                depth, member = divmod(i, files)
                size = min(files, len(units)-depth*files)
                x = front-sign*depth*1.1
                y = middle+member-(size-1)/2
                if arena.jitter:
                    rng = w.rng(f"formation:{owner}")
                    x += sign*rng.uniform(-arena.jitter, arena.jitter)
                    y += rng.uniform(-arena.jitter, arena.jitter)
                # Paired starts on exact binary coordinates remove rounding
                # differences from mirrored jitter before the first tick.
                q = 1 << 28
                x, y = round(x*q)/q, round(y*q)/q
                if x.is_integer():
                    x += sign/q
                w.spawn(owner, name, (x, y))
        controllers[owner] = _fighter(army.tactic, rally, w.players[owner].types, grid.width, grid.height)
    return w, controllers


def play(arena, *, seed=0, rules=None, reverse=False, trace=False, sample=None):
    w, controllers = setup(arena, seed=seed, rules=rules, reverse=reverse, trace=trace)
    result = run(w, controllers, interval=arena.interval, sample=sample)
    result.update(mode="arena", reverse=reverse, settings=settings(arena))
    if trace:
        result["trace"] = w.events
    return result


def series(arena, *, seed=0, repeats=1, rules=None):
    """Keep draws and time limits separate. A mirror is a pair, not a fresh sample."""
    rules = rules or Rules.load()
    rows = [play(arena, seed=key, rules=rules, reverse=flip)
            for key in range(seed, seed+integer(repeats, 1)) for flip in (False, True)]
    counts = Counter("left" if row["winners"] == [1] else "right" if row["winners"] == [2]
                     else row["status"] for row in rows)
    sides = {}
    for k in ("1", "2"):
        sides[k] = {name: mean(r["players"][k][name] for r in rows)
                    for name in ("hp_value", "loss_value")}
    mismatches = sum((a["status"], a["winners"]) != (b["status"], b["winners"])
                     for a, b in zip(rows[::2], rows[1::2]))
    return dict(mode="paired_arena", pairs=repeats, games=len(rows), counts=dict(counts),
                direction_disagreements=mismatches, mean_by_player=sides, rows=rows)
