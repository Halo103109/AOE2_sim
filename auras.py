"""Optional range auras whose effect follows position, relations and research every tick.

Settings, as JSON::

    {"effects": [{"name": "...", "source": "kind", "targets": ["kind", ...],
                  "radius": 4.0, "relation": "own" | "allies" | "enemy",
                  "include_self": false, "stack": "once" | "add", "max_sources": 3,
                  "speed": 1.0, "reload": 1.0, "attack": 0.0, "regen": 0.0,
                  "tech": "optional_tech"}]}

``name``, ``source``, ``targets`` and ``radius`` are required. A source is a living,
finished, ungarrisoned unit or building of kind ``source`` whose owner is not defeated
and, when ``tech`` is given, has researched it. A target is a living, finished,
ungarrisoned unit of one of ``targets`` whose centre is within ``radius`` tiles of the
source centre, boundary included, and whose owner matches ``relation``:

* ``own``: the source owner only;
* ``allies``: the source owner and full partners (``World.partner``); a truce does not count;
* ``enemy``: every seat that ``World.allied`` does not protect, so a truce excludes it.

The source never affects itself unless ``include_self`` is true.

``speed`` and ``reload`` are positive multipliers, ``attack`` adds to the damage value
(the primary paired attack class is kept in step, as technologies do) and ``regen`` is
hit points per second, applied by :meth:`Auras.heal`. With ``stack: "once"`` an effect
counts at most one source per target. With ``stack: "add"`` up to ``max_sources``
sources add their increments linearly: a multiplier ``m`` from ``n`` sources becomes
``1 + n*(m-1)``, which must stay positive for every allowed ``n``. Distinct effects
combine in their configured order: multipliers multiply, increments add.

The module never reads ``World.spec`` (the host routes that through :meth:`snapshot`),
never writes shared type templates and changes nothing but unit hit points in
:meth:`heal`. Everything except the last healed tick is recomputed from the world.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from math import floor, isfinite

from .rules import integer, number

RELATIONS = ("own", "allies", "enemy")
STACKS = ("once", "add")
_KEYS = frozenset(("name", "source", "targets", "radius", "relation", "include_self", "stack",
                   "max_sources", "speed", "reload", "attack", "regen", "tech"))
_REQUIRED = ("name", "source", "targets", "radius")
# Squared-distance slack so a point placed exactly on the boundary stays inside after rounding.
_EDGE = 1e-9


def _name(value, label):
    if type(value) is not str or not value.strip():
        raise ValueError(f"aura {label} must be a non-empty string")
    return value


def _real(value, label):
    if type(value) not in (int, float) or not isfinite(value):
        raise ValueError(f"aura {label} must be a finite number")
    return float(value)


@dataclass(frozen=True, slots=True)
class Effect:
    name: str
    source: str
    targets: frozenset[str]
    radius: float
    relation: str = "own"
    include_self: bool = False
    stack: str = "once"
    max_sources: int = 1
    speed: float = 1.0
    reload: float = 1.0
    attack: float = 0.0
    regen: float = 0.0
    tech: str = ""

    @classmethod
    def parse(cls, row):
        if not isinstance(row, dict):
            raise ValueError("each aura effect must be an object")
        if unknown := set(row) - _KEYS:
            raise ValueError(f"unknown aura setting {sorted(unknown)[0]!r}")
        if missing := [k for k in _REQUIRED if k not in row]:
            raise ValueError(f"aura effect needs {missing[0]!r}")
        name = _name(row["name"], "name")
        source = _name(row["source"], "source")
        targets = row["targets"]
        if not isinstance(targets, (list, tuple)) or not targets:
            raise ValueError(f"aura {name}: targets must be a non-empty list")
        for kind in targets:
            _name(kind, "target")
        if len(set(targets)) != len(targets):
            raise ValueError(f"aura {name}: duplicate target kind")
        radius = float(number(row["radius"]))
        relation = row.get("relation", "own")
        if relation not in RELATIONS:
            raise ValueError(f"aura {name}: relation must be one of {RELATIONS}")
        include_self = row.get("include_self", False)
        if type(include_self) is not bool:
            raise ValueError(f"aura {name}: include_self must be boolean")
        stack = row.get("stack", "once")
        if stack not in STACKS:
            raise ValueError(f"aura {name}: stack must be one of {STACKS}")
        if stack == "add":
            if "max_sources" not in row:
                raise ValueError(f"aura {name}: stack 'add' needs max_sources")
            cap = integer(row["max_sources"], 1)
        else:
            cap = integer(row.get("max_sources", 1), 1)
            if cap != 1:
                raise ValueError(f"aura {name}: max_sources needs stack 'add'")
        factors = {}
        for key in ("speed", "reload"):
            value = _real(row.get(key, 1.0), key)
            if value <= 0:
                raise ValueError(f"aura {name}: {key} must be a positive multiplier")
            if 1 + cap * (value - 1) <= 0:
                raise ValueError(f"aura {name}: {key} from {cap} sources would not stay positive")
            factors[key] = value
        attack = _real(row.get("attack", 0.0), "attack")
        regen = float(number(row.get("regen", 0.0)))
        if regen and relation == "enemy":
            raise ValueError(f"aura {name}: regen heals only own or allied units")
        tech = _name(row["tech"], "tech") if "tech" in row else ""
        if factors["speed"] == 1 and factors["reload"] == 1 and not attack and not regen:
            raise ValueError(f"aura {name}: effect changes nothing")
        return cls(name, source, frozenset(targets), radius, relation, include_self, stack, cap,
                   factors["speed"], factors["reload"], attack, regen, tech)

    def row(self):
        out = {"name": self.name, "source": self.source, "targets": sorted(self.targets),
               "radius": self.radius, "relation": self.relation, "include_self": self.include_self,
               "stack": self.stack, "max_sources": self.max_sources, "speed": self.speed,
               "reload": self.reload, "attack": self.attack, "regen": self.regen}
        if self.tech:
            out["tech"] = self.tech
        return out


def _present(w, u):
    """A unit that exists right now in the open: alive, finished, not carried or garrisoned."""
    return (u.hp > 0 and not u.builders_needed and not u.inside
            and u.owner in w.players and not w.players[u.owner].defeated)


def _related(w, relation, source_owner, owner):
    if relation == "own":
        return owner == source_owner
    if relation == "allies":
        return owner == source_owner or bool(w.partner(source_owner, owner))
    return not w.allied(source_owner, owner)


class Auras:
    """One instance per world. Effects are immutable; only the last healed tick persists."""

    def __init__(self, settings=None):
        cfg = {} if settings is None else settings
        if not isinstance(cfg, dict) or set(cfg) - {"effects"}:
            raise ValueError("aura settings accept only 'effects'")
        rows = cfg.get("effects", [])
        if not isinstance(rows, (list, tuple)):
            raise ValueError("aura effects must be a list")
        self.effects = tuple(Effect.parse(r) for r in rows)
        names = [e.name for e in self.effects]
        if len(set(names)) != len(names):
            raise ValueError("aura effect names must be unique")
        self._healed = -1

    # -- configuration -------------------------------------------------------------------
    def settings(self):
        """Normalised settings, stable for digests."""
        return {"effects": [e.row() for e in self.effects]}

    def bind(self, w):
        """Check that every referenced kind and technology exists in this world's rules."""
        kinds = set(w.rules.types)
        techs = set(w.rules.techs)
        for p in w.players.values():
            kinds.update(p.types)
            techs.update(p.definitions)
        for e in self.effects:
            for kind in (e.source, *sorted(e.targets)):
                if kind not in kinds:
                    raise ValueError(f"aura {e.name}: unknown unit or structure {kind!r}")
            if e.tech and e.tech not in techs:
                raise ValueError(f"aura {e.name}: unknown technology {e.tech!r}")
        return self

    def state(self):
        return {"healed": self._healed}

    def restore(self, state):
        if not isinstance(state, dict) or set(state) != {"healed"}:
            raise ValueError("aura state needs exactly 'healed'")
        self._healed = integer(state["healed"], -1)
        return self

    # -- evaluation ----------------------------------------------------------------------
    def coverage(self, w):
        """Active sources and recipients at the displayed instant, for the referee only."""
        circles = []
        self.counts(w, circles=circles)
        return circles

    def counts(self, w, *, circles=None):
        """{target id: (sources counted per effect, in configured order)} for this tick."""
        if not self.effects:
            return {}
        by_kind = {}
        for uid in sorted(w.units):
            u = w.units[uid]
            if _present(w, u):
                by_kind.setdefault(u.kind, []).append(u)
        found = {}
        for index, e in enumerate(self.effects):
            sources = [u for u in by_kind.get(e.source, ())
                       if not e.tech or e.tech in w.players[u.owner].techs]
            if not sources:
                continue
            cell = max(e.radius, 1.0)
            grid = {}
            for kind in sorted(e.targets):
                for t in by_kind.get(kind, ()):
                    grid.setdefault((floor(t.x / cell), floor(t.y / cell)), []).append(t)
            if not grid and circles is None:
                continue
            reach = e.radius * e.radius + _EDGE
            hits = {}
            for s in sources:
                if circles is not None:
                    affected = []
                    circles.append(dict(name=e.name, owner=s.owner, pos=s.pos,
                                        radius=e.radius, affected=affected))
                x0, x1 = floor((s.x - e.radius) / cell), floor((s.x + e.radius) / cell)
                y0, y1 = floor((s.y - e.radius) / cell), floor((s.y + e.radius) / cell)
                for cx in range(x0, x1 + 1):
                    for cy in range(y0, y1 + 1):
                        for t in grid.get((cx, cy), ()):
                            if t.id == s.id and not e.include_self:
                                continue
                            dx, dy = t.x - s.x, t.y - s.y
                            if dx * dx + dy * dy > reach:
                                continue
                            if _related(w, e.relation, s.owner, t.owner):
                                if circles is not None and hits.get(t.id, 0) < e.max_sources:
                                    affected.append(t.pos)
                                hits[t.id] = hits.get(t.id, 0) + 1
            for uid, n in hits.items():
                row = found.setdefault(uid, [0] * len(self.effects))
                row[index] = min(n, e.max_sources)
        return {uid: tuple(row) for uid, row in sorted(found.items())}

    def _combine(self, row):
        speed = reload = 1.0
        attack = regen = 0.0
        for e, n in zip(self.effects, row):
            if n:
                speed *= 1 + n * (e.speed - 1)
                reload *= 1 + n * (e.reload - 1)
                attack += n * e.attack
                regen += n * e.regen
        return speed, reload, attack, regen

    def snapshot(self, w):
        """{unit id: Spec} for units whose definition differs this tick; others are absent."""
        out = {}
        made = {}
        for uid, row in self.counts(w).items():
            u = w.units[uid]
            base = w.players[u.owner].types.get(u.kind)
            if base is None:
                continue
            key = (u.owner, u.kind, row)
            if key not in made:
                made[key] = self._modify(base, *self._combine(row)[:3])
            if made[key] is not None:
                out[uid] = made[key]
        return out

    @staticmethod
    def _modify(base, speed, reload, attack):
        changes = {}
        if speed != 1 and base.speed:
            changes["speed"] = base.speed * speed
        if reload != 1:
            changes["reload"] = base.reload * reload
        if attack:
            value = max(0.0, base.attack + attack)
            if value != base.attack:
                changes["attack"] = value
                if base.attacks:
                    primary = 3 if base.pierce else 4
                    delta = value - base.attack
                    changes["attacks"] = tuple((k, v + delta if k == primary else v)
                                               for k, v in base.attacks)
        if not changes:
            return None
        spec = replace(base, **changes)
        return None if spec == base else spec

    def heal(self, w):
        """Apply one tick of regeneration once per tick. Returns {unit id: hit points restored}."""
        if self._healed == w.tick:
            return {}
        self._healed = w.tick
        if not any(e.regen for e in self.effects):
            return {}
        out = {}
        for uid, row in self.counts(w).items():
            regen = self._combine(row)[3]
            if not regen:
                continue
            u = w.units[uid]
            base = w.players[u.owner].types.get(u.kind)
            if base is None or not 0 < u.hp < base.hp:
                continue
            hp = min(float(base.hp), u.hp + regen / w.hz)
            if hp > u.hp:
                out[uid] = hp - u.hp
                u.hp = hp
        return out
