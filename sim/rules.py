"""Versioned declarative rules. No training, game installation or project imports."""
from __future__ import annotations

from dataclasses import asdict, dataclass, fields, replace
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
from types import MappingProxyType

try:
    from .native.research import current as research_kernel
except ModuleNotFoundError as exc:
    # A reduced Python-only distribution may omit the optional package.
    if exc.name not in (__package__ + ".native", __package__ + ".native.research"):
        raise

    def research_kernel():
        return None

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
    footprint: int = 0   # structure width, 0 for mobile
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
    requires_any: tuple[str, ...] = ()
    min_required: int = 1
    bypass_any: tuple[str, ...] = ()
    producers: tuple[str, ...] = ()
    work_multiplier: float = 1.0
    footprint_height: int = 0  # 0 keeps the legacy square

    @property
    def dimensions(self):
        return self.footprint, self.footprint_height or self.footprint

    def __post_init__(self):
        if not isinstance(self.name, str) or not self.name or self.medium not in ("land", "water"):
            raise ValueError("a named land/water type is required")
        for attr in ("hp", "age", "shots", "capacity"):
            integer(getattr(self, attr), 1)
        for attr in ("footprint", "footprint_height", "pop", "housing", "garrison", "transport"):
            integer(getattr(self, attr))
        for attr in ("speed", "sight", "radius", "seconds", "attack",
                     "reach", "minimum", "reload", "windup", "projectile", "accuracy"):
            number(getattr(self, attr))
        for attr in ("armor", "shield"):
            number(getattr(self, attr), -10000)
        if self.reload <= 0 or self.accuracy > 1 or self.minimum > self.reach:
            raise ValueError(f"invalid weapon settings for {self.name}")
        if self.footprint_height and not self.footprint:
            raise ValueError("height requires a building width")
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
        if type(self.work_multiplier) not in (int, float):
            raise ValueError(f"expected positive finite float for work_multiplier, got {self.work_multiplier!r}")
        try:
            wm = float(self.work_multiplier)
        except OverflowError as exc:
            raise ValueError(
                f"expected positive finite float for work_multiplier, got {self.work_multiplier!r}"
            ) from exc
        if not isfinite(wm) or wm <= 0:
            raise ValueError(f"expected positive finite float for work_multiplier, got {self.work_multiplier!r}")
        if wm != 1.0 and (self.footprint or not self.gathers):
            raise ValueError(f"non-default work_multiplier requires a gatherer unit: {self.name}")
        object.__setattr__(self, "work_multiplier", wm)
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
    conversions: tuple[tuple[str, str], ...] = ()
    requires_any: tuple[str, ...] = ()
    min_required: int = 1
    bypass_any: tuple[str, ...] = ()
    effects: tuple = ()
    rates: tuple = ()
    supplies: tuple = ()
    producers: tuple[str, ...] = ()

    @property
    def upgrades(self):
        return ((self.convert,) if self.convert else ()) + self.conversions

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
        if self.conversions:
            if any(not isinstance(row, (tuple, list)) or len(row) != 2 or
                   not all(isinstance(n, str) and n for n in row) for row in self.conversions):
                raise ValueError("conversion requires pairs of names")
            object.__setattr__(self, "conversions", tuple(tuple(row) for row in self.conversions))
        if self.effects or self.rates or self.supplies:
            from .civilizations import Effect, pairs
            object.__setattr__(self, "effects", tuple(Effect.parse(e) for e in self.effects))
            object.__setattr__(self, "rates", pairs(self.rates, RESOURCES))
            object.__setattr__(self, "supplies", pairs(self.supplies, None, kind="supply"))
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
    for attr in ("gathers", "accepts", "requires", "groups", "convert", "requires_any", "bypass_any", "producers"):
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
    if cls is Tech:
        for attr in ("effects", "conversions", "rates", "supplies"):
            if attr in data and not data[attr]:
                if not isinstance(data[attr], (dict, list, tuple)):
                    raise ValueError(f"expected {attr} data")
                data[attr] = ()
    if set(data) - {f.name for f in fields(cls)}:
        raise ValueError(f"unknown fields in {name}")
    return cls(name, **data)


def prerequisites(item, complete, aliases=None):
    """All fixed requirements plus distinct alternatives, or their explicit substitute."""
    aliases = aliases or {}
    def present(names):
        return {aliases.get(n, n) for n in names if aliases.get(n, n) in complete}
    return (all(aliases.get(n, n) in complete for n in item.requires)
            and (not item.requires_any or len(present(item.requires_any)) >= item.min_required
                 or bool(present(item.bypass_any))))


def producers(item, aliases=None):
    aliases = aliases or {}
    return tuple(dict.fromkeys(aliases.get(name, name) for name in (item.producer, *item.producers) if name))


class Rules:
    """Shared immutable values. Every experiment can supply a separate rules document."""

    def __init__(self, label, specs, techs=(), rates=None, supplies=None, civilizations=None):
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
            options = set(s.requires_any)
            if len(options) != len(s.requires_any) or integer(s.min_required, 1) > max(1, len(options)):
                raise ValueError(f"unsatisfiable optional requirements for {s.name}")
            if s.bypass_any and not options:
                raise ValueError("bypass requires a threshold")
            if ((set(s.requires) | options | set(s.bypass_any)) - names
                    or (s.producer and s.producer not in self.types)
                    or set(s.producers) - self.types.keys() or len(set(s.producers)) != len(s.producers)):
                raise ValueError(f"unresolved production dependency for {s.name}")
        for t in techs:
            if len(dict(t.upgrades)) != len(t.upgrades):
                raise ValueError("two upgrades from the same unit")
            if any(a == b or (set((a, b)) - self.types.keys()) for a, b in t.upgrades):
                raise ValueError("invalid upgrade line")
        self.rates = MappingProxyType({k: number((rates or {}).get(k, .35), .001) for k in RESOURCES})
        fields = {}
        for name, (kind, amount) in (supplies or {}).items():
            if name not in self.types or not self.types[name].footprint or kind not in RESOURCES:
                raise ValueError(f"invalid resource site {name}")
            field = self.types[name]
            if (field.housing or field.garrison or field.transport or field.attack
                    or any(s.producer == name or name in s.producers for s in (*specs, *techs))):
                raise ValueError(f"harvest site must be a dedicated resource structure: {name}")
            fields[name] = (kind, integer(amount, 1))
        self.supplies = MappingProxyType(fields)
        self.extended = bool(civilizations) or any(t.effects or t.rates or t.supplies or t.conversions
                                                    for t in techs)
        self.civilizations = MappingProxyType({})
        if self.extended:
            from .civilizations import Civilization, check
            self.civilizations = MappingProxyType({k: Civilization.parse(k, value)
                                                   for k, value in (civilizations or {}).items()})
            check(self)
        self.fingerprint = digest(self.export())

    @classmethod
    def load(cls, path=None):
        source = Path(path) if path else Path(__file__).with_name("reference.json")
        return cls.from_dict(json.loads(source.read_text(encoding="utf8")))

    @classmethod
    def from_dict(cls, data):
        keys = {"schema", "label", "types", "techs", "rates", "supplies", "civilizations", "extends"}
        if not isinstance(data, dict) or set(data) - keys or data.get("schema") != "sim.rules.v1":
            raise ValueError("expected sim.rules.v1")
        for section in ("types", "techs", "rates", "supplies", "civilizations"):
            if not isinstance(data.get(section, {}), dict):
                raise ValueError(f"expected a mapping for {section}")
        for section in ("types", "techs"):
            if not all(isinstance(row, dict) for row in data.get(section, {}).values()):
                raise ValueError(f"expected records in {section}")
        if "extends" in data:
            # Only the installed public defaults can be inherited. Do not accept paths
            # from scenarios or checkpoints. Exports always contain expanded values.
            if data["extends"] != "reference":
                raise ValueError("only the bundled reference can be extended")
            base = json.loads(Path(__file__).with_name("reference.json").read_text(encoding="utf8"))
            for section in ("types", "techs"):
                rows = base.setdefault(section, {})
                for name, row in data.get(section, {}).items():
                    rows[name] = {**rows.get(name, {}), **row}
            for section in ("rates", "supplies", "civilizations"):
                base.setdefault(section, {}).update(data.get(section, {}))
            base["label"] = data.get("label")
            data = base
        if "types" not in data or "label" not in data:
            raise ValueError("missing type catalog or label")
        specs = []
        for name, values in data["types"].items():
            defaults = {"pop": 0, "group": "building"} if values.get("footprint") else {}
            specs.append(_definition(Spec, name, values, defaults))
        techs = [_definition(Tech, n, vals, {}) for n, vals in data.get("techs", {}).items()]
        return cls(data["label"], specs, techs, data.get("rates"), data.get("supplies"), data.get("civilizations"))

    def export(self):
        def rows(items):
            # Omit neutral optional keys so the original reference fingerprint is stable.
            optional = {"requires_any": (), "min_required": 1, "bypass_any": (), "conversions": (),
                        "effects": (), "rates": (), "supplies": (), "producers": (),
                        "work_multiplier": 1.0, "footprint_height": 0}
            return {key: {k: v for k, v in asdict(item).items() if k != "name" and
                          (k not in optional or v != optional[k])}
                    for key, item in items.items()}

        result = dict(schema="sim.rules.v1", label=self.label, types=rows(self.types),
                      techs=rows(self.techs), rates=dict(self.rates))
        if self.supplies:
            result["supplies"] = dict(self.supplies)
        if self.civilizations:
            def civ_row(civ):
                row = asdict(civ)
                if civ.on_research:
                    row["on_research"] = {tech: list(items) for tech, items in row["on_research"]}
                else:
                    row.pop("on_research", None)
                if civ.starting_supplies:
                    row["starting_supplies"] = dict(row["starting_supplies"])
                else:
                    row.pop("starting_supplies", None)
                return row
            result["civilizations"] = {k: civ_row(v) for k, v in self.civilizations.items()}
        return result

    def profile(self, civ="", researched=()):
        """Resolve both unit and technology definitions, income, supplies and legal lines."""
        # ``researched`` may be an iterator. The kernel and the Python path must both see all of it.
        researched = tuple(researched)
        kernel = research_kernel()
        if kernel is not None and (native := kernel.profile(self, civ, researched)) is not None:
            return native
        return self.resolve(civ, researched)

    def resolve(self, civ="", researched=(), watch=None):
        """``profile`` in plain Python, never native. Only ``sim.provenance`` passes ``watch``."""
        if self.extended or civ:
            from .civilizations import derive
            return derive(self, civ, researched, watch)
        types = dict(self.types)
        lines = {}
        for key in researched:
            tech = self.techs[key]
            if watch is not None:
                watch(("techs", key), tech, key, None, None)
            before, types = types, self.apply(types, tech)
            if watch is not None:
                for n, spec in types.items():
                    if spec is not before[n]:
                        watch(("techs", key, "changes"), tech.changes, n, before[n], spec)
            for a, b in tech.upgrades:
                before = lines
                lines = {n: b if target == a else target for n, target in lines.items()}
                lines[a] = b
                if watch is not None:
                    for n, target in lines.items():
                        if n == a or before[n] != target:
                            watch(("techs", key, "upgrades"), (a, b), n, before.get(n), target)
        return types, dict(self.techs), dict(self.rates), dict(self.supplies), lines, frozenset()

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

    def snapshot_items(self):
        """Trusted immutable inputs, including definitions used by active profiles.

        Research can rebuild a player's profile using unchanged base definitions.
        Reference them by identity on both paths so restoring first does not split
        that sharing. Player tables and changed definitions stay in the snapshot,
        even if some of their values happen to equal these inputs.
        """
        yield f"rules/{self.fingerprint}", self
        for name, spec in self.types.items():
            yield f"type/{name}", spec
        for name, tech in self.techs.items():
            yield f"tech/{name}", tech
            # A price or duration change may keep the original effects.
            for i, effect in enumerate(tech.effects):
                yield f"effect/{name}/{i}", effect

    def __deepcopy__(self, memo):
        # Rebuilding one player's profile after research reuses unchanged
        # definitions. Preserve those same references on an in-process fork.
        for _, item in self.snapshot_items():
            memo.setdefault(id(item), item)
        return self
