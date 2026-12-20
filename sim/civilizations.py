"""Validated modifications layered on immutable base definitions, scoped to a single seat."""
from __future__ import annotations

from dataclasses import dataclass, replace
from math import floor

from .rules import RESOURCES, integer, number

ATTRS = frozenset(
    (
        "hp",
        "attack",
        "armor",
        "shield",
        "sight",
        "speed",
        "reach",
        "seconds",
        "windup",
        "reload",
        "projectile",
        "accuracy",
        "capacity",
        "garrison",
        "transport",
        "housing",
        "shots",
    )
)
MULTIPLY_ATTRS = ATTRS | {"work_multiplier"}
INTEGRAL = {"hp", "capacity", "garrison", "transport", "housing", "shots"}


def pairs(rows, keys, *, kind="factor"):
    if not isinstance(rows, (dict, list, tuple)):
        raise ValueError("expected a mapping or list of pairs")
    normalized = []
    for name, n in rows.items() if isinstance(rows, dict) else rows:
        if not isinstance(name, str) or not name or (keys is not None and name not in keys):
            raise ValueError(f"unknown {kind} key {name}")
        if kind == "increment":
            number(n, -1e6)
        elif kind == "supply":
            integer(n)
        else:
            number(n, 0 if kind == "cost" else 0.000001)
        normalized.append((name, n))
    if len(dict(normalized)) != len(normalized):
        raise ValueError("repeated modifier")
    # Multipliers of separate attributes do not depend on input JSON key order.
    return tuple(sorted(normalized))


def names(seq):
    if not isinstance(seq, (list, tuple)) or not all(isinstance(n, str) and n for n in seq):
        raise ValueError("expected a list of identifiers")
    if len(set(seq)) != len(seq):
        raise ValueError("duplicate identifier")
    return tuple(seq)


@dataclass(frozen=True, slots=True)
class Effect:
    targets: tuple[str, ...]
    add: tuple = ()
    multiply: tuple = ()
    cost: tuple = ()

    @classmethod
    def parse(cls, row):
        if isinstance(row, cls):
            return row
        if not isinstance(row, dict) or set(row) - {"targets", "add", "multiply", "cost"}:
            raise ValueError("invalid effect")
        target = names(row.get("targets", ()))
        add = pairs(row.get("add", {}), ATTRS, kind="increment")
        mult = pairs(row.get("multiply", {}), MULTIPLY_ATTRS)
        cost = pairs(row.get("cost", {}), RESOURCES, kind="cost")
        if not target or not (add or mult or cost):
            raise ValueError("empty effect")
        return cls(target, add, mult, cost)

    def changes(self, spec):
        inc, scale = dict(self.add), dict(self.multiply)
        if not hasattr(spec, "hp") and (inc.keys() | scale.keys()) - {"seconds"}:
            raise ValueError("research can only be modified in cost and time")
        if "work_multiplier" in inc:
            raise ValueError("work_multiplier only supports multiply")
        if "work_multiplier" in scale:
            number(scale["work_multiplier"], 0.000001)
            if spec.footprint or not spec.gathers:
                raise ValueError(f"work_multiplier applies only to gatherers: {spec.name}")
        changes = {}
        for key in inc.keys() | scale.keys():
            new = getattr(spec, key) * scale.get(key, 1) + inc.get(key, 0)
            changes[key] = floor(new + 0.5) if key in INTEGRAL else new
        if self.cost:
            factors = dict(self.cost)
            changes["cost"] = tuple(
                floor(q * factors.get(k, 1) + 0.5) for k, q in zip(RESOURCES, spec.cost, strict=True)
            )
        if getattr(spec, "attacks", ()) and "attack" in changes:
            delta = changes["attack"] - spec.attack
            primary = 3 if spec.pierce else 4
            changes["attacks"] = tuple((i, n + delta if i == primary else n) for i, n in spec.attacks)
        if getattr(spec, "armors", ()) and ({"armor", "shield"} & changes.keys()):
            bonus = {
                3: changes.get("shield", spec.shield) - spec.shield,
                4: changes.get("armor", spec.armor) - spec.armor,
            }
            changes["armors"] = tuple((i, n + bonus.get(i, 0)) for i, n in spec.armors)
        return replace(spec, **changes)


@dataclass(frozen=True, slots=True)
class Civilization:
    label: str
    disabled: tuple[str, ...] = ()
    effects: tuple[Effect, ...] = ()
    rates: tuple = ()
    free_housing: bool = False
    housing: int = 0
    replacements: tuple = ()

    @classmethod
    def parse(cls, key, record):
        if not isinstance(key, str) or not key or not isinstance(record, dict):
            raise ValueError("invalid civilization")
        if set(record) - {
            "label",
            "disabled",
            "effects",
            "rates",
            "housing",
            "free_housing",
            "replacements",
        }:
            raise ValueError(f"invalid civilization option in {key}")
        label = record.get("label", key)
        free = record.get("free_housing", False)
        if not isinstance(label, str) or not label or type(free) is not bool:
            raise ValueError("invalid label or housing")
        effects = tuple(Effect.parse(e) for e in record.get("effects", ()))
        aliases = record.get("replacements", {})
        if isinstance(aliases, dict):
            aliases = aliases.items()
        aliases = tuple(sorted((a, b) for a, b in aliases))
        if len(dict(aliases)) != len(aliases):
            raise ValueError("duplicate replacement")
        return cls(
            label,
            names(record.get("disabled", ())),
            effects,
            pairs(record.get("rates", {}), RESOURCES),
            free,
            integer(record.get("housing", 0)),
            aliases,
        )


def affected(effect, types, techs):
    keys = set()
    for t in effect.targets:
        if t in types or t in techs:
            keys.add(t)
            continue
        group = t.removeprefix("group:")
        members = {n for n, u in types.items() if u.group == group}
        if not members:
            raise ValueError(f"unknown effect target: {t}")
        keys.update(members)
    return sorted(keys)


def apply(effects, types, techs):
    for entry in effects:
        for key in affected(entry, types, techs):
            source = types if key in types else techs
            source[key] = entry.changes(source[key])


def resolve(lines, name):
    seen = set()
    while name in lines:
        if name in seen:
            raise ValueError("cyclic conversion or replacement")
        seen.add(name)
        name = lines[name]
    return name


def compatible(types, source, target):
    if source not in types or target not in types or source == target:
        raise ValueError(f"unknown or circular replacement {source} to {target}")
    before, after = types[source], types[target]
    if (before.medium, before.footprint) != (after.medium, after.footprint):
        raise ValueError("conversion changes medium or building footprint")


def check(rules):
    types, techs = rules.types, rules.techs
    for c in rules.civilizations.values():
        if set(c.disabled) - (types.keys() | techs.keys()):
            raise ValueError("unknown disabled item")
        for a, b in c.replacements:
            compatible(types, a, b)
            if resolve(dict(c.replacements), a) in c.disabled:
                raise ValueError("unavailable replacement")
        apply(c.effects, dict(types), dict(techs))
    for t in techs.values():
        if set(dict(t.supplies)) - rules.supplies.keys():
            raise ValueError("unknown renewable supply")
        apply(t.effects, dict(types), dict(techs))
        for a, b in t.upgrades:
            compatible(types, a, b)


def derive(rules, civ="", researched=()):
    """A fresh set of dictionaries. Never modify other players or the original rules."""
    if civ and civ not in rules.civilizations:
        raise ValueError(f"unknown civilization {civ!r}")
    types, techs = dict(rules.types), dict(rules.techs)
    rates, supplies = dict(rules.rates), dict(rules.supplies)
    faction = rules.civilizations.get(civ)
    disabled = frozenset(faction.disabled) if faction else frozenset()
    lines = dict(faction.replacements) if faction else {}

    def adjust(modifiers):
        for k, n in modifiers:
            rates[k] *= n

    if faction:
        apply(faction.effects, types, techs)
        adjust(faction.rates)
    for key in researched:
        if key in disabled or key not in techs:
            raise ValueError(f"invalid starting technology {key!r}")
        tech = techs[key]
        types = rules.apply(types, tech)
        apply(tech.effects, types, techs)
        adjust(tech.rates)
        for k, n in tech.supplies:
            resource, base = supplies[k]
            supplies[k] = resource, base + n
        for prior, next_unit in tech.upgrades:
            if next_unit not in disabled:
                lines[prior] = next_unit
    aliases = {name: resolve(lines, name) for name in lines}
    return types, techs, rates, supplies, aliases, disabled
