"""Versioned declarative rules. No training, game installation or project imports."""
from __future__ import annotations

from dataclasses import asdict, dataclass, fields, replace
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
from types import MappingProxyType

RESOURCES = ("food", "wood", "gold", "stone")
Cost = tuple[int, int, int, int]
FREE = (0, 0, 0, 0)


def integer(value, minimum=0):
    if type(value) is not int or value < minimum:
        raise ValueError(f"expected an integer >= {minimum}, got {value!r}")
    return value


def number(value, minimum=0):
    if type(value) not in (int, float) or not isfinite(value) or value < minimum:
        raise ValueError(f"expected finite number >= {minimum}, got {value!r}")
    return value


def cost(value):
    if isinstance(value, dict):
        if set(value) - set(RESOURCES):
            raise ValueError("unknown resource in cost")
        value = [value.get(k, 0) for k in RESOURCES]
    if not isinstance(value, (list, tuple)) or len(value) != len(RESOURCES):
        raise ValueError("expected food, wood, gold and stone")
    return tuple(integer(v) for v in value)


def digest(data):
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return sha256(raw.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class Spec:
    """Unit and building definitions. Distances in tiles, durations in seconds."""
    name: str
    hp: int
    speed: float = 0
    sight: float = 7
    medium: str = "land"
    footprint: int = 0   # square structure width, 0 for mobile
    radius: float = .25
    group: str = "infantry"
    cost: Cost = FREE
    seconds: float = 0
    age: int = 1
    producer: str = ""
    requires: tuple[str, ...] = ()
    pop: int = 1
    housing: int = 0
    attack: float = 0
    pierce: bool = False
    armor: float = 0
    shield: float = 0
    bonus: tuple[tuple[str, float], ...] = ()
    reach: float = .45
    minimum: float = 0
    reload: float = 2
    windup: float = 0
    projectile: float = 0
    accuracy: float = 1
    shots: int = 1
    garrison: int = 0
    needs_crew: bool = False
    transport: int = 0
    accepts: tuple[str, ...] = ()
    gathers: tuple[str, ...] = ()
    capacity: int = 10
    # Optional paired attack and armour classes from a supplied rules adapter.
    attacks: tuple[tuple[int, float], ...] = ()
    armors: tuple[tuple[int, float], ...] = ()

    def __post_init__(self):
        if not isinstance(self.name, str) or not self.name or self.medium not in ("land", "water"):
            raise ValueError("a named land/water type is required")
        for attr in ("hp", "age", "shots", "capacity"):
            integer(getattr(self, attr), 1)
        for attr in ("footprint", "pop", "housing", "garrison", "transport"):
            integer(getattr(self, attr))
        for attr in ("speed", "sight", "radius", "seconds", "attack",
                     "reach", "minimum", "reload", "windup", "projectile", "accuracy"):
            number(getattr(self, attr))
        for attr in ("armor", "shield"):
            number(getattr(self, attr), -10000)
        if self.reload <= 0 or self.accuracy > 1 or self.minimum > self.reach:
            raise ValueError(f"invalid weapon settings for {self.name}")
        if self.footprint and (self.speed or self.pop):
            raise ValueError("buildings must be immobile and have pop=0")
        if set(self.gathers + self.accepts) - set(RESOURCES):
            raise ValueError("unsupported resource")
        for k, v in self.bonus:
            if not isinstance(k, str):
                raise ValueError("invalid bonus type")
            number(v)
        for vector in (self.attacks, self.armors):
            if len(dict(vector)) != len(vector):
                raise ValueError("duplicate attack or armour class")
            for key, value in vector:
                integer(key)
                number(value, -65536)
        if type(self.pierce) is not bool or type(self.needs_crew) is not bool:
            raise ValueError("pierce and needs_crew must be boolean")
        object.__setattr__(self, "cost", cost(self.cost))


@dataclass(frozen=True, slots=True)
class Tech:
    name: str
    producer: str
    age: int
    seconds: float
    cost: Cost
    requires: tuple[str, ...] = ()
    new_age: int = 0
    groups: tuple[str, ...] = ()
    changes: tuple[tuple[str, float], ...] = ()
    convert: tuple[str, ...] = ()

    def __post_init__(self):
        integer(self.age, 1)
        number(self.seconds, .001)
        integer(self.new_age)
        if self.new_age and self.new_age != self.age + 1:
            raise ValueError("age research must advance one age")
        for attr, value in self.changes:
            if attr not in ("hp", "attack", "armor", "shield", "sight", "speed", "reach"):
                raise ValueError("unsupported tech effect")
            number(value)
        if len(self.convert) not in (0, 2):
            raise ValueError("conversion requires a pair of types")
        if not self.name or not self.producer:
            raise ValueError("technology needs a name and producer")
        object.__setattr__(self, "cost", cost(self.cost))


def _damage_class(key):
    if isinstance(key, str) and key.isascii() and key.isdecimal():
        return int(key)
    return integer(key)


def _definition(cls, name, row, defaults):
    data = {**defaults, **row}
    data["cost"] = cost(data.get("cost", FREE))
    for attr in ("gathers", "accepts", "requires", "groups", "convert"):
        if attr in data:
            if not isinstance(data[attr], (list, tuple)) or not all(
                    isinstance(x, str) and x for x in data[attr]):
                raise ValueError(f"expected a list of names in {attr}")
            data[attr] = tuple(data[attr])
    for attr in ("bonus", "changes", "attacks", "armors"):
        if attr in data:
            pairs = data[attr]
            pairs = pairs.items() if isinstance(pairs, dict) else pairs
            data[attr] = tuple((_damage_class(k) if attr in ("attacks", "armors") else k, v)
                               for k, v in pairs)
    if set(data) - {f.name for f in fields(cls)}:
        raise ValueError(f"unknown fields in {name}")
    return cls(name, **data)


class Rules:
    """Shared immutable values. Every experiment can supply a separate rules document."""

    def __init__(self, label, specs, techs=(), rates=None, supplies=None):
        if not isinstance(label, str) or not label or set(rates or {}) - set(RESOURCES):
            raise ValueError("rules need a label and known resource rates")
        specs, techs = tuple(specs), tuple(techs)
        self.label = label
        self.types = MappingProxyType({s.name: s for s in specs})
        self.techs = MappingProxyType({t.name: t for t in techs})
        if not specs or len(self.types) + len(self.techs) != len(set(self.types) | set(self.techs)) or (
                len(self.types) != len(specs) or len(self.techs) != len(techs)):
            raise ValueError("empty or duplicate rules")
        names = set(self.types) | set(self.techs)
        for s in (*specs, *techs):
            if set(s.requires) - names or (s.producer and s.producer not in self.types):
                raise ValueError(f"unresolved production dependency for {s.name}")
        for t in techs:
            if set(t.convert) - self.types.keys():
                raise ValueError("invalid upgrade line")
        self.rates = MappingProxyType({k: number((rates or {}).get(k, .35), .001) for k in RESOURCES})
        fields = {}
        for name, (kind, amount) in (supplies or {}).items():
            if name not in self.types or not self.types[name].footprint or kind not in RESOURCES:
                raise ValueError(f"invalid resource site {name}")
            field = self.types[name]
            if (field.housing or field.garrison or field.transport or field.attack
                    or any(s.producer == name for s in (*specs, *techs))):
                raise ValueError(f"harvest site must be a dedicated resource structure: {name}")
            fields[name] = (kind, integer(amount, 1))
        self.supplies = MappingProxyType(fields)
        self.fingerprint = digest(self.export())

    @classmethod
    def load(cls, path=None):
        source = Path(path) if path else Path(__file__).with_name("reference.json")
        return cls.from_dict(json.loads(source.read_text(encoding="utf8")))

    @classmethod
    def from_dict(cls, data):
        keys = {"schema", "label", "types", "techs", "rates", "supplies"}
        if not isinstance(data, dict) or set(data) - keys or data.get("schema") != "sim.rules.v1":
            raise ValueError("expected sim.rules.v1")
        for section in ("types", "techs", "rates", "supplies"):
            if not isinstance(data.get(section, {}), dict):
                raise ValueError(f"expected a mapping for {section}")
        for section in ("types", "techs"):
            if not all(isinstance(row, dict) for row in data.get(section, {}).values()):
                raise ValueError(f"expected records in {section}")
        specs = []
        for name, values in data["types"].items():
            defaults = {"pop": 0, "group": "building"} if values.get("footprint") else {}
            specs.append(_definition(Spec, name, values, defaults))
        techs = [_definition(Tech, n, vals, {}) for n, vals in data.get("techs", {}).items()]
        return cls(data["label"], specs, techs, data.get("rates"), data.get("supplies"))

    def export(self):
        def rows(items):
            return {key: {k: v for k, v in asdict(item).items() if k != "name"}
                    for key, item in items.items()}

        result = dict(schema="sim.rules.v1", label=self.label, types=rows(self.types),
                      techs=rows(self.techs), rates=dict(self.rates))
        if self.supplies:
            result["supplies"] = dict(self.supplies)
        return result

    def apply(self, types, tech):
        """Return side-local definitions. Only flat modifiers are in the reference profile."""
        out = types.copy()
        for name, spec in types.items():
            if spec.group in tech.groups or name in tech.groups:
                changes = {k: getattr(spec, k) + v for k, v in tech.changes}
                delta = dict(tech.changes)
                if spec.attacks and "attack" in delta:
                    primary = 3 if spec.pierce else 4
                    changes["attacks"] = tuple((k, v + delta["attack"] if k == primary else v)
                                               for k, v in spec.attacks)
                if spec.armors:
                    gains = {3: delta.get("shield", 0), 4: delta.get("armor", 0)}
                    changes["armors"] = tuple((k, v + gains.get(k, 0)) for k, v in spec.armors)
                out[name] = replace(spec, **changes)
        return out

    def __deepcopy__(self, memo):
        return self
