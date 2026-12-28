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
    items = rows.items() if isinstance(rows, dict) else rows
    normalized = []
    for row in items:
        if not isinstance(row, (list, tuple)) or len(row) != 2:
            raise ValueError(f"expected a (key, value) pair for {kind}")
        name, n = row
        if not isinstance(name, str) or not name or (keys is not None and name not in keys):
            raise ValueError(f"unknown {kind} key {name}")
        if kind == "increment":
            number(n, -1e6)
        elif kind == "supply":
            integer(n)
        elif kind == "starting_supply":
            integer(n, 1)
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


def _triggers(raw):
    if not isinstance(raw, dict):
        raise ValueError("on_research must be a mapping of technology to effects")
    normalized = []
    for tech, items in raw.items():
        if not isinstance(tech, str) or not tech:
            raise ValueError(f"invalid trigger technology {tech!r}")
        if not isinstance(items, (list, tuple)) or not items:
            raise ValueError(f"on_research for {tech!r} must be a non-empty list of effects")
        normalized.append((tech, tuple(Effect.parse(e) for e in items)))
    return tuple(sorted(normalized, key=lambda pair: pair[0]))


@dataclass(frozen=True, slots=True)
class Civilization:
    label: str
    disabled: tuple[str, ...] = ()
    effects: tuple[Effect, ...] = ()
    rates: tuple = ()
    free_housing: bool = False
    housing: int = 0
    replacements: tuple = ()
    on_research: tuple[tuple[str, tuple[Effect, ...]], ...] = ()
    starting_supplies: tuple[tuple[str, int], ...] = ()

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
            "on_research",
            "starting_supplies",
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
        on_research = _triggers(record["on_research"]) if "on_research" in record else ()
        starting_supplies = (
            pairs(record["starting_supplies"], None, kind="starting_supply")
            if "starting_supplies" in record
            else ()
        )
        return cls(
            label,
            names(record.get("disabled", ())),
            effects,
            pairs(record.get("rates", {}), RESOURCES),
            free,
            integer(record.get("housing", 0)),
            aliases,
            on_research,
            starting_supplies,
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
        civ_types, civ_techs = dict(types), dict(techs)
        apply(c.effects, civ_types, civ_techs)
        if len(dict(c.on_research)) != len(c.on_research):
            raise ValueError("duplicate on_research technology")
        for tech_name, effects in c.on_research:
            if tech_name not in techs or tech_name in c.disabled:
                raise ValueError(f"invalid on_research technology {tech_name!r}")
            if not effects:
                raise ValueError(f"empty on_research effects for {tech_name!r}")
            tech = civ_techs[tech_name]
            t_types = rules.apply(dict(civ_types), tech)
            t_techs = dict(civ_techs)
            apply(tech.effects, t_types, t_techs)
            apply(effects, t_types, t_techs)
        if len(dict(c.starting_supplies)) != len(c.starting_supplies):
            raise ValueError("duplicate starting supply")
        for supply_name, amount in c.starting_supplies:
            if supply_name not in rules.supplies or supply_name in c.disabled:
                raise ValueError(f"invalid starting supply {supply_name!r}")
            integer(amount, 1)
    for t in techs.values():
        if set(dict(t.supplies)) - rules.supplies.keys():
            raise ValueError("unknown renewable supply")
        apply(t.effects, dict(types), dict(techs))
        for a, b in t.upgrades:
            compatible(types, a, b)


def derive(rules, civ="", researched=(), watch=None):
    """A fresh set of dictionaries. Never modify other players or the original rules.

    ``watch(path, rule, target, before, after)`` hears of every step as it is taken, and of
    each technology as ``("techs", name)`` before its steps. It must not change anything.
    """
    if civ and civ not in rules.civilizations:
        raise ValueError(f"unknown civilization {civ!r}")
    types, techs = dict(rules.types), dict(rules.techs)
    rates, supplies = dict(rules.rates), dict(rules.supplies)
    faction = rules.civilizations.get(civ)
    disabled = frozenset(faction.disabled) if faction else frozenset()
    lines = dict(faction.replacements) if faction else {}
    triggers = dict(faction.on_research) if faction else {}

    def amend(effects, *path):
        if watch is None:
            return apply(effects, types, techs)
        for i, entry in enumerate(effects):
            before = {**types, **techs}
            apply((entry,), types, techs)
            for k in affected(entry, types, techs):
                watch((*path, i), entry, k, before[k], (types if k in types else techs)[k])

    def adjust(modifiers, *path):
        for k, n in modifiers:
            before = rates[k]
            rates[k] *= n
            if watch is not None:
                watch((*path, "rates"), n, k, before, rates[k])

    if faction:
        home = "civilizations", civ
        if watch is not None:
            for pair in lines.items():
                watch((*home, "replacements"), pair, pair[0], None, pair[1])
        amend(faction.effects, *home, "effects")
        adjust(faction.rates, *home)
        for k, amount in faction.starting_supplies:
            before = supplies[k]
            supplies[k] = before[0], amount
            if watch is not None:
                watch((*home, "starting_supplies"), amount, k, before, supplies[k])
    seen = set()
    for key in researched:
        if key in disabled or key not in techs:
            raise ValueError(f"invalid starting technology {key!r}")
        if key in seen:
            raise ValueError(f"duplicate technology {key!r}")
        seen.add(key)
        tech = techs[key]
        if watch is not None:
            watch(("techs", key), tech, key, None, None)
        before, types = types, rules.apply(types, tech)
        if watch is not None:
            for n, spec in types.items():
                if spec is not before[n]:
                    watch(("techs", key, "changes"), tech.changes, n, before[n], spec)
        amend(tech.effects, "techs", key, "effects")
        if key in triggers:
            amend(triggers[key], *home, "on_research", key)
        adjust(tech.rates, "techs", key)
        for k, n in tech.supplies:
            before = supplies[k]
            supplies[k] = before[0], before[1] + n
            if watch is not None:
                watch(("techs", key, "supplies"), n, k, before, supplies[k])
        for prior, next_unit in tech.upgrades:
            before = lines.get(prior)
            if next_unit not in disabled:
                lines[prior] = next_unit
            if watch is not None:
                watch(("techs", key, "upgrades"), (prior, next_unit), prior, before, lines.get(prior))
    aliases = {name: resolve(lines, name) for name in lines}
    return types, techs, rates, supplies, aliases, disabled
