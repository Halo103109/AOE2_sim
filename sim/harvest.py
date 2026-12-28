"""Configurable harvest sources, preparation work, decay and conservation checks.

Plugs into the existing sim resource-gathering loop without mutating ``Node``
or exposing hidden map information to seat controllers. Standard library only.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from fractions import Fraction
import json
from math import floor, isfinite
from pathlib import Path
from types import MappingProxyType

from .growth import Growth, Ripe
from .model import Node
from .rules import RESOURCES, digest, integer, number

CONFIG_SCHEMA = "sim.harvest.v1"
STATE_SCHEMA = "sim.harvest.state.v1"
MICRO = 1_000_000
MEDIA = ("land", "water")
DECAY_STARTS = ("none", "on_register", "on_harvest", "after_prep")
LABOR_BASES = ("carried", "consumed")
YIELD_LIMIT = 1000

_CONFIG_KEYS = frozenset({"schema", "label", "sources", "scale_existing_supplies", "tc_deposit"})
_SOURCE_KEYS = frozenset({
    "kind",
    "kinds",
    "medium",
    "gatherers",
    "growth",
    "prep_seconds",
    "rate_multiplier",
    "gatherer_multipliers",
    "gatherer_capacities",
    "worker_effects",
    "decay_start",
    "decay_rate",
    "yield_ratios",
})
_YIELD_KEYS = frozenset({"consumed", "carried", "labor"})
_YIELD_STATE_KEYS = frozenset({"carried", "owed", "settled", "written_off"})
_WORKER_EFFECT_KEYS = frozenset({"civilizations", "technologies"})
_MODIFIER_KEYS = frozenset({"rate", "add_capacity", "multiply_capacity"})
_STATE_KEYS = frozenset({"schema", "config_fingerprint", "last_finish_tick", "nodes"})
_NODE_STATE_KEYS = frozenset({
    "id",
    "source",
    "kind",
    "medium",
    "initial_amount",
    "renewed",
    "collected",
    "collected_by_owner",
    "decayed",
    "destroyed",
    "prep_left",
    "decay_active",
    "decay_started_tick",
    "skip_decay_tick",
    "decay_acc",
    "depleted",
    "depleted_tick",
    "tick_work_tick",
    "tick_work_calls",
    "tick_prep_start",
    "tick_decay_armed",
})
_OPTIONAL_NODE_STATE_KEYS = frozenset({"ripe", "upgraded", "yield"})


def _to_fraction(value: int | float) -> Fraction:
    """Convert a validated finite non-negative number to exact micro-precision rational."""
    return Fraction(round(value * MICRO), MICRO)


def _pair(frac: Fraction) -> list[int]:
    return [frac.numerator, frac.denominator]


def _parse_pair(raw, label: str) -> Fraction:
    if (
        not isinstance(raw, (list, tuple))
        or len(raw) != 2
        or type(raw[0]) is not int
        or type(raw[1]) is not int
        or raw[0] < 0
        or raw[1] < 1
    ):
        raise ValueError(f"invalid rational pair for {label}")
    return Fraction(raw[0], raw[1])


def _parse_optional_tick(raw) -> int | None:
    return None if raw is None else integer(raw, 0)


def _parse_bool(raw, label: str) -> bool:
    if type(raw) is not bool:
        raise ValueError(f"expected bool for {label}")
    return raw


def _scale_half_up(amount: int, new_total: int, old_total: int) -> int:
    """Deterministic integer proportional scaling with round-half-up (uncalibrated)."""
    return (2 * amount * new_total + old_total) // (2 * old_total)


def _positive_finite(value, label: str) -> float:
    if type(value) not in (int, float):
        raise ValueError(f"expected positive finite number for {label}, got {value!r}")
    try:
        out = float(value)
    except OverflowError as exc:
        raise ValueError(f"expected positive finite number for {label}, got {value!r}") from exc
    if not isfinite(out) or out <= 0:
        raise ValueError(f"expected positive finite number for {label}, got {value!r}")
    return out


def _no_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for key, val in pairs:
        if key in out:
            raise ValueError(f"duplicate JSON key {key!r}")
        out[key] = val
    return out


@dataclass(frozen=True, slots=True)
class YieldRatio:
    """Integer conversion for one worker kind on one source: ``consumed`` site units become
    ``carried`` cargo units. ``labor`` names the side the worker's work clock pays for."""

    consumed: int = 1
    carried: int = 1
    labor: str = "carried"

    def __post_init__(self):
        for label in ("consumed", "carried"):
            value = getattr(self, label)
            if type(value) is not int or not 1 <= value <= YIELD_LIMIT:
                raise ValueError(f"yield ratio {label} must be an integer in 1..{YIELD_LIMIT}")
        if self.labor not in LABOR_BASES:
            raise ValueError(f"yield ratio labor must be one of {LABOR_BASES}")

    @property
    def cost(self) -> Fraction:
        """Site units used per carried unit."""
        return Fraction(self.consumed, self.carried)

    def export(self) -> dict:
        return {"consumed": self.consumed, "carried": self.carried, "labor": self.labor}


NEUTRAL_YIELD = YieldRatio()


@dataclass(frozen=True, slots=True)
class WorkerModifier:
    """Per-source civilization or technology modifier for one worker kind."""

    rate: float | None = None
    add_capacity: int | None = None
    multiply_capacity: float | None = None

    def __post_init__(self):
        if self.rate is None and self.add_capacity is None and self.multiply_capacity is None:
            raise ValueError("worker effect modifier must specify at least one field")
        if self.rate is not None:
            object.__setattr__(self, "rate", _positive_finite(self.rate, "rate"))
        if self.add_capacity is not None:
            integer(self.add_capacity, 0)
        if self.multiply_capacity is not None:
            object.__setattr__(
                self,
                "multiply_capacity",
                _positive_finite(self.multiply_capacity, "multiply_capacity"),
            )

    @property
    def changes_capacity(self) -> bool:
        return self.add_capacity is not None or self.multiply_capacity is not None

    def export(self) -> dict[str, int | float]:
        row: dict[str, int | float] = {}
        if self.rate is not None:
            row["rate"] = self.rate
        if self.add_capacity is not None:
            row["add_capacity"] = self.add_capacity
        if self.multiply_capacity is not None:
            row["multiply_capacity"] = self.multiply_capacity
        return row


@dataclass(frozen=True, slots=True)
class WorkerEffects:
    """Civilization and technology modifiers for one worker kind on a source."""

    civilizations: tuple[tuple[str, WorkerModifier], ...] = ()
    technologies: tuple[tuple[str, WorkerModifier], ...] = ()

    def __post_init__(self):
        for label, entries in (
            ("civilizations", self.civilizations),
            ("technologies", self.technologies),
        ):
            if not isinstance(entries, tuple):
                raise ValueError(f"invalid {label} in worker_effects")
            seen = set()
            for entry in entries:
                if not isinstance(entry, tuple) or len(entry) != 2:
                    raise ValueError(f"invalid {label} entry {entry!r} in worker_effects")
                key, mod = entry
                if not isinstance(key, str) or not key or key in seen:
                    raise ValueError(f"invalid {label} key {key!r} in worker_effects")
                if not isinstance(mod, WorkerModifier):
                    raise ValueError(f"invalid {label} modifier for {key!r} in worker_effects")
                seen.add(key)
        if not self.civilizations and not self.technologies:
            raise ValueError("worker_effects entry must define civilizations or technologies")

    @property
    def changes_capacity(self) -> bool:
        return any(mod.changes_capacity for _, mod in (*self.civilizations, *self.technologies))

    def export(self) -> dict:
        row = {}
        if self.civilizations:
            row["civilizations"] = {k: m.export() for k, m in self.civilizations}
        if self.technologies:
            row["technologies"] = {k: m.export() for k, m in self.technologies}
        return row


@dataclass(frozen=True, slots=True)
class SourceSpec:
    """Immutable definition for one harvestable resource source."""

    name: str
    kinds: tuple[str, ...]
    medium: str = "land"
    gatherers: tuple[str, ...] | None = None
    prep_seconds: float = 0.0
    rate_multiplier: float = 1.0
    gatherer_multipliers: tuple[tuple[str, float], ...] = ()
    gatherer_capacities: tuple[tuple[str, int], ...] = ()
    decay_start: str = "none"
    decay_rate: float = 0.0
    growth: Growth | None = None
    worker_effects: tuple[tuple[str, WorkerEffects], ...] = ()
    yield_ratios: tuple[tuple[str, YieldRatio], ...] = ()

    def __post_init__(self):
        if not isinstance(self.name, str) or not self.name:
            raise ValueError("source name must be a non-empty string")
        if (
            not isinstance(self.kinds, tuple)
            or not self.kinds
            or not all(isinstance(k, str) and k in RESOURCES for k in self.kinds)
            or len(set(self.kinds)) != len(self.kinds)
        ):
            raise ValueError(f"invalid resource kinds for source {self.name!r}")
        if self.growth is not None and not isinstance(self.growth, Growth):
            raise ValueError("expected a growth specification")
        if self.medium not in MEDIA:
            raise ValueError(f"invalid medium {self.medium!r} for source {self.name!r}")
        if self.gatherers is not None:
            if (
                not isinstance(self.gatherers, tuple)
                or not self.gatherers
                or not all(isinstance(g, str) and g for g in self.gatherers)
                or len(set(self.gatherers)) != len(self.gatherers)
            ):
                raise ValueError(f"invalid gatherers for source {self.name!r}")
        number(self.prep_seconds, 0)
        number(self.rate_multiplier, 0)
        if self.rate_multiplier <= 0:
            raise ValueError(f"rate_multiplier must be > 0 for source {self.name!r}")
        if not isinstance(self.gatherer_multipliers, tuple):
            raise ValueError(f"invalid gatherer_multipliers for source {self.name!r}")
        seen_g = set()
        for g_name, mult in self.gatherer_multipliers:
            if not isinstance(g_name, str) or not g_name or g_name in seen_g:
                raise ValueError(f"invalid gatherer_multipliers key {g_name!r} for source {self.name!r}")
            seen_g.add(g_name)
            number(mult, 0)
            if mult <= 0:
                raise ValueError(f"gatherer multiplier must be > 0 for {self.name!r}:{g_name!r}")
            if self.gatherers is not None and g_name not in self.gatherers:
                raise ValueError(f"gatherer multiplier for disallowed unit {g_name!r} in {self.name!r}")
        if not isinstance(self.gatherer_capacities, tuple):
            raise ValueError(f"invalid gatherer_capacities for source {self.name!r}")
        seen_cap = set()
        for entry in self.gatherer_capacities:
            if not isinstance(entry, tuple) or len(entry) != 2:
                raise ValueError(f"invalid gatherer_capacities entry {entry!r} for source {self.name!r}")
            g_name, cap = entry
            if not isinstance(g_name, str) or not g_name or g_name in seen_cap:
                raise ValueError(f"invalid gatherer_capacities key {g_name!r} for source {self.name!r}")
            seen_cap.add(g_name)
            integer(cap, 1)
            if self.gatherers is not None and g_name not in self.gatherers:
                raise ValueError(f"gatherer capacity for disallowed unit {g_name!r} in {self.name!r}")
        if not isinstance(self.worker_effects, tuple):
            raise ValueError(f"invalid worker_effects for source {self.name!r}")
        seen_fx = set()
        for entry in self.worker_effects:
            if not isinstance(entry, tuple) or len(entry) != 2:
                raise ValueError(f"invalid worker_effects entry {entry!r} for source {self.name!r}")
            g_name, fx = entry
            if not isinstance(g_name, str) or not g_name or g_name in seen_fx:
                raise ValueError(f"invalid worker_effects key {g_name!r} for source {self.name!r}")
            if not isinstance(fx, WorkerEffects):
                raise ValueError(f"invalid worker_effects value for {self.name!r}:{g_name!r}")
            seen_fx.add(g_name)
            if self.gatherers is not None and g_name not in self.gatherers:
                raise ValueError(f"worker_effects for disallowed unit {g_name!r} in {self.name!r}")
            if fx.changes_capacity and g_name not in seen_cap:
                raise ValueError(
                    f"worker_effects capacity modifier for {self.name!r}:{g_name!r} "
                    "requires gatherer_capacities entry"
                )
        if not isinstance(self.yield_ratios, tuple):
            raise ValueError(f"invalid yield_ratios for source {self.name!r}")
        seen_yield = set()
        for entry in self.yield_ratios:
            if not isinstance(entry, tuple) or len(entry) != 2:
                raise ValueError(f"invalid yield_ratios entry {entry!r} for source {self.name!r}")
            g_name, ratio = entry
            if not isinstance(g_name, str) or not g_name or g_name in seen_yield:
                raise ValueError(f"invalid yield_ratios key {g_name!r} for source {self.name!r}")
            if not isinstance(ratio, YieldRatio):
                raise ValueError(f"invalid yield_ratios value for {self.name!r}:{g_name!r}")
            seen_yield.add(g_name)
            if self.gatherers is not None and g_name not in self.gatherers:
                raise ValueError(f"yield_ratios for disallowed unit {g_name!r} in {self.name!r}")
        if self.yield_ratios and self.growth is not None:
            raise ValueError(f"yield_ratios cannot be combined with growth in {self.name!r}")
        if self.decay_start not in DECAY_STARTS:
            raise ValueError(f"invalid decay_start {self.decay_start!r} for source {self.name!r}")
        number(self.decay_rate, 0)
        if self.decay_start == "none" and self.decay_rate > 0:
            raise ValueError(f"decay_rate > 0 requires decay_start != 'none' for source {self.name!r}")
        if self.decay_start != "none" and self.decay_rate == 0:
            raise ValueError(f"decay_start {self.decay_start!r} requires decay_rate > 0 for source {self.name!r}")

    @property
    def prep_work(self) -> Fraction:
        return _to_fraction(self.prep_seconds)

    @property
    def decay_per_second(self) -> Fraction:
        return _to_fraction(self.decay_rate)

    def ratio_for(self, unit_kind: str) -> YieldRatio:
        """Configured yield ratio for ``unit_kind``; 1:1 when the kind has no entry."""
        for name, ratio in self.yield_ratios:
            if name == unit_kind:
                return ratio
        return NEUTRAL_YIELD

    def _modifiers_for(
        self,
        unit_kind: str,
        civ: str = "",
        techs: tuple[str, ...] | list[str] = (),
    ) -> tuple[WorkerModifier, ...]:
        if not isinstance(civ, str):
            raise ValueError("civ must be a string")
        if not isinstance(techs, (tuple, list)):
            raise ValueError("techs must be a tuple or list of strings")
        for tech in techs:
            if not isinstance(tech, str):
                raise ValueError("tech names must be strings")
        fx = None
        for name, entry in self.worker_effects:
            if name == unit_kind:
                fx = entry
                break
        if fx is None:
            return ()
        mods: list[WorkerModifier] = []
        if civ:
            for name, mod in fx.civilizations:
                if name == civ:
                    mods.append(mod)
                    break
        if techs and fx.technologies:
            tech_map = dict(fx.technologies)
            seen: set[str] = set()
            for tech in techs:
                if tech in seen:
                    continue
                seen.add(tech)
                mod = tech_map.get(tech)
                if mod is not None:
                    mods.append(mod)
        return tuple(mods)

    def multiplier_for(
        self,
        unit_kind: str,
        *,
        civ: str = "",
        techs: tuple[str, ...] | list[str] = (),
    ) -> float:
        mult = self.rate_multiplier
        for name, override in self.gatherer_multipliers:
            if name == unit_kind:
                mult = override
                break
        for mod in self._modifiers_for(unit_kind, civ, techs):
            if mod.rate is not None:
                mult *= mod.rate
        return mult

    def capacity_for(
        self,
        unit_kind: str,
        base: int,
        *,
        civ: str = "",
        techs: tuple[str, ...] | list[str] = (),
    ) -> int:
        base = integer(base, 1)
        mods = self._modifiers_for(unit_kind, civ, techs)
        value = None
        for name, cap in self.gatherer_capacities:
            if name == unit_kind:
                value = cap
                break
        if value is None:
            return base
        for mod in mods:
            if mod.changes_capacity:
                factor = 1 if mod.multiply_capacity is None else mod.multiply_capacity
                delta = 0 if mod.add_capacity is None else mod.add_capacity
                value = max(1, floor(value * factor + delta + 0.5))
        return value

    def export(self) -> dict:
        row = {
            "kinds": list(self.kinds),
            "medium": self.medium,
            "prep_seconds": self.prep_seconds,
            "rate_multiplier": self.rate_multiplier,
            "decay_start": self.decay_start,
            "decay_rate": self.decay_rate,
        }
        if self.gatherers is not None:
            row["gatherers"] = list(self.gatherers)
        if self.gatherer_multipliers:
            row["gatherer_multipliers"] = {k: v for k, v in self.gatherer_multipliers}
        if self.growth is not None:
            row["growth"] = self.growth.export()
        if self.gatherer_capacities:
            row["gatherer_capacities"] = {k: v for k, v in self.gatherer_capacities}
        if self.worker_effects:
            row["worker_effects"] = {k: fx.export() for k, fx in self.worker_effects}
        if self.yield_ratios:
            row["yield_ratios"] = {k: r.export() for k, r in self.yield_ratios}
        return row


@dataclass(slots=True)
class _Yield:
    """Conversion ledger of a node whose source has ``yield_ratios``.

    ``carried[owner][kind]`` counts cargo handed out. ``owed`` is site stock already
    converted but not yet removed as a whole unit, always in ``[0, 1)`` and backed by
    ``node.amount``. ``settled`` whole units left the site without becoming cargo; their
    unconverted part accumulates in ``written_off``."""

    carried: dict[int, dict[str, int]] = field(default_factory=dict)
    owed: Fraction = field(default_factory=lambda: Fraction(0))
    settled: int = 0
    written_off: Fraction = field(default_factory=lambda: Fraction(0))

    def converted(self, spec: SourceSpec) -> Fraction:
        return sum(
            (n * spec.ratio_for(kind).cost for row in self.carried.values() for kind, n in row.items()),
            Fraction(0),
        )

    def export(self) -> dict:
        return {
            "carried": {
                str(owner): dict(sorted(self.carried[owner].items()))
                for owner in sorted(self.carried)
            },
            "owed": _pair(self.owed),
            "settled": self.settled,
            "written_off": _pair(self.written_off),
        }


@dataclass(slots=True)
class _NodeState:
    id: int
    source: str
    kind: str
    medium: str
    initial_amount: int
    renewed: int = 0
    upgraded: int = 0
    collected: int = 0
    collected_by_owner: dict[int, int] = field(default_factory=dict)
    decayed: int = 0
    destroyed: int = 0
    prep_left: Fraction = field(default_factory=lambda: Fraction(0))
    decay_active: bool = False
    decay_started_tick: int | None = None
    skip_decay_tick: int | None = None
    decay_acc: Fraction = field(default_factory=lambda: Fraction(0))
    depleted: bool = False
    depleted_tick: int | None = None
    tick_work_tick: int | None = None
    tick_work_calls: int = 0
    tick_prep_start: Fraction = field(default_factory=lambda: Fraction(0))
    tick_decay_armed: bool = False
    ripe: Ripe | None = None
    yld: _Yield | None = None

    def export(self) -> dict:
        row = {
            "id": self.id,
            "source": self.source,
            "kind": self.kind,
            "medium": self.medium,
            "initial_amount": self.initial_amount,
            "renewed": self.renewed,
            "collected": self.collected,
            "collected_by_owner": {
                str(owner): self.collected_by_owner[owner]
                for owner in sorted(self.collected_by_owner)
            },
            "decayed": self.decayed,
            "destroyed": self.destroyed,
            "prep_left": _pair(self.prep_left),
            "decay_active": self.decay_active,
            "decay_started_tick": self.decay_started_tick,
            "skip_decay_tick": self.skip_decay_tick,
            "decay_acc": _pair(self.decay_acc),
            "depleted": self.depleted,
            "depleted_tick": self.depleted_tick,
            "tick_work_tick": self.tick_work_tick,
            "tick_work_calls": self.tick_work_calls,
            "tick_prep_start": _pair(self.tick_prep_start),
            "tick_decay_armed": self.tick_decay_armed,
            **({"ripe": self.ripe.export()} if self.ripe is not None else {}),
        }
        if self.upgraded:
            row["upgraded"] = self.upgraded
        if self.yld is not None:
            row["yield"] = self.yld.export()
        return row


def _parse_source(name: str, raw: dict) -> SourceSpec:
    if not isinstance(name, str) or not name:
        raise ValueError("source name must be a non-empty string")
    if not isinstance(raw, dict):
        raise ValueError(f"source {name!r} must be a dict")
    unknown = set(raw) - _SOURCE_KEYS
    if unknown:
        raise ValueError(f"unknown fields in source {name!r}: {sorted(unknown)}")
    if "kind" in raw and "kinds" in raw:
        raise ValueError(f"specify either 'kind' or 'kinds' for source {name!r}, not both")
    if "kind" in raw:
        if not isinstance(raw["kind"], str):
            raise ValueError(f"kind must be a string for source {name!r}")
        kinds = (raw["kind"],)
    elif "kinds" in raw:
        val = raw["kinds"]
        if not isinstance(val, (list, tuple)):
            raise ValueError(f"kinds must be a list for source {name!r}")
        kinds = tuple(val)
    else:
        raise ValueError(f"source {name!r} requires 'kind' or 'kinds'")

    gatherers = raw.get("gatherers")
    if gatherers is not None:
        if not isinstance(gatherers, (list, tuple)):
            raise ValueError(f"gatherers must be a list for source {name!r}")
        gatherers = tuple(gatherers)

    g_mult_raw = raw.get("gatherer_multipliers")
    if g_mult_raw is None:
        g_mults = ()
    else:
        if not isinstance(g_mult_raw, dict):
            raise ValueError(f"gatherer_multipliers must be a dict for source {name!r}")
        g_mults = tuple((k, g_mult_raw[k]) for k in sorted(g_mult_raw))

    g_cap_raw = raw.get("gatherer_capacities")
    if g_cap_raw is None:
        g_caps = ()
    else:
        if not isinstance(g_cap_raw, dict):
            raise ValueError(f"gatherer_capacities must be a dict for source {name!r}")
        if not all(isinstance(k, str) for k in g_cap_raw):
            raise ValueError(f"gatherer_capacities keys must be strings for source {name!r}")
        g_caps = tuple((k, g_cap_raw[k]) for k in sorted(g_cap_raw))

    w_fx_raw = raw.get("worker_effects")
    if w_fx_raw is None:
        w_fx = ()
    else:
        if not isinstance(w_fx_raw, dict):
            raise ValueError(f"worker_effects must be a dict for source {name!r}")
        if not all(isinstance(k, str) for k in w_fx_raw):
            raise ValueError(f"worker_effects keys must be strings for source {name!r}")
        w_fx = tuple((k, _parse_worker_effects(name, k, w_fx_raw[k])) for k in sorted(w_fx_raw))

    y_raw = raw.get("yield_ratios")
    if y_raw is None:
        yields = ()
    else:
        if not isinstance(y_raw, dict) or not all(isinstance(k, str) for k in y_raw):
            raise ValueError(f"yield_ratios must map worker kinds for source {name!r}")
        yields = tuple((k, _parse_yield(name, k, y_raw[k])) for k in sorted(y_raw))

    return SourceSpec(
        name=name,
        kinds=kinds,
        medium=raw.get("medium", "land"),
        gatherers=gatherers,
        prep_seconds=raw.get("prep_seconds", 0),
        rate_multiplier=raw.get("rate_multiplier", 1.0),
        gatherer_multipliers=g_mults,
        gatherer_capacities=g_caps,
        decay_start=raw.get("decay_start", "none"),
        decay_rate=raw.get("decay_rate", 0),
        growth=Growth.parse(raw["growth"]) if "growth" in raw else None,
        worker_effects=w_fx,
        yield_ratios=yields,
    )


def _parse_yield(source: str, unit_kind: str, raw) -> YieldRatio:
    if not isinstance(raw, dict) or set(raw) != _YIELD_KEYS:
        raise ValueError(
            f"yield_ratios[{unit_kind!r}] for source {source!r} needs exactly {sorted(_YIELD_KEYS)}"
        )
    return YieldRatio(consumed=raw["consumed"], carried=raw["carried"], labor=raw["labor"])


def _parse_modifier(source: str, unit_kind: str, section: str, key: str, raw) -> WorkerModifier:
    if not isinstance(raw, dict):
        raise ValueError(f"modifier for {source!r}:{unit_kind!r}.{section}.{key!r} must be a dict")
    unknown = set(raw) - _MODIFIER_KEYS
    if unknown:
        raise ValueError(
            f"unknown modifier fields for {source!r}:{unit_kind!r}.{section}.{key!r}: {sorted(unknown)}"
        )
    if not raw:
        raise ValueError(f"empty modifier for {source!r}:{unit_kind!r}.{section}.{key!r}")
    for field_name, val in raw.items():
        if val is None:
            raise ValueError(
                f"null value for {field_name!r} in {source!r}:{unit_kind!r}.{section}.{key!r}"
            )
    return WorkerModifier(
        rate=raw.get("rate"),
        add_capacity=raw.get("add_capacity"),
        multiply_capacity=raw.get("multiply_capacity"),
    )


def _parse_worker_effects(source: str, unit_kind: str, raw) -> WorkerEffects:
    if not isinstance(raw, dict):
        raise ValueError(f"worker_effects[{unit_kind!r}] must be a dict for source {source!r}")
    unknown = set(raw) - _WORKER_EFFECT_KEYS
    if unknown:
        raise ValueError(
            f"unknown worker_effects fields for {source!r}:{unit_kind!r}: {sorted(unknown)}"
        )
    sections: dict[str, tuple[tuple[str, WorkerModifier], ...]] = {}
    for section in ("civilizations", "technologies"):
        if section not in raw:
            sections[section] = ()
            continue
        sec_raw = raw[section]
        if not isinstance(sec_raw, dict):
            raise ValueError(f"{section} must be a dict for {source!r}:{unit_kind!r}")
        if not all(isinstance(k, str) for k in sec_raw):
            raise ValueError(f"{section} keys must be strings for {source!r}:{unit_kind!r}")
        sections[section] = tuple(
            (k, _parse_modifier(source, unit_kind, section, k, sec_raw[k]))
            for k in sorted(sec_raw)
        )
    return WorkerEffects(
        civilizations=sections["civilizations"],
        technologies=sections["technologies"],
    )


def default_config() -> dict:
    """Return a fresh illustrative, uncalibrated harvest configuration dict."""
    return {
        "schema": CONFIG_SCHEMA,
        "label": "research-harvest-1 (illustrative, uncalibrated)",
        "sources": {
            "berry": {
                "kinds": ["food"],
                "medium": "land",
                "gatherers": ["villager"],
                "prep_seconds": 0,
                "rate_multiplier": 0.9,
                "decay_start": "none",
                "decay_rate": 0,
            },
            "farm": {
                "kinds": ["food"],
                "medium": "land",
                "gatherers": ["villager"],
                "prep_seconds": 0,
                "rate_multiplier": 1.0,
                "decay_start": "none",
                "decay_rate": 0,
            },
            "herd": {
                "kinds": ["food"],
                "medium": "land",
                "gatherers": ["villager"],
                "prep_seconds": 1.0,
                "rate_multiplier": 1.05,
                "decay_start": "after_prep",
                "decay_rate": 0.25,
            },
            "hunt": {
                "kinds": ["food"],
                "medium": "land",
                "gatherers": ["villager"],
                "prep_seconds": 2.5,
                "rate_multiplier": 1.28,
                "decay_start": "after_prep",
                "decay_rate": 0.4,
            },
            "shore_fish": {
                "kinds": ["food"],
                "medium": "water",
                "gatherers": ["villager", "fishing_ship"],
                "prep_seconds": 0,
                "rate_multiplier": 1.25,
                "gatherer_multipliers": {"villager": 1.15, "fishing_ship": 1.35},
                "decay_start": "none",
                "decay_rate": 0,
            },
            "deep_fish": {
                "kinds": ["food"],
                "medium": "water",
                "gatherers": ["fishing_ship"],
                "prep_seconds": 0,
                "rate_multiplier": 1.5,
                "decay_start": "none",
                "decay_rate": 0,
            },
            "forest": {
                "kinds": ["wood"],
                "medium": "land",
                "gatherers": ["villager"],
                "prep_seconds": 2.0,
                "rate_multiplier": 1.0,
                "decay_start": "none",
                "decay_rate": 0,
            },
            "gold_vein": {
                "kinds": ["gold"],
                "medium": "land",
                "gatherers": ["villager"],
                "prep_seconds": 0,
                "rate_multiplier": 1.0,
                "decay_start": "none",
                "decay_rate": 0,
            },
            "stone_vein": {
                "kinds": ["stone"],
                "medium": "land",
                "gatherers": ["villager"],
                "prep_seconds": 0,
                "rate_multiplier": 1.0,
                "decay_start": "none",
                "decay_rate": 0,
            },
        },
    }


def _load_yield(raw, node_id: int) -> _Yield:
    if not isinstance(raw, dict) or set(raw) != _YIELD_STATE_KEYS:
        raise ValueError(f"invalid yield state for node {node_id}")
    carried_raw = raw["carried"]
    if not isinstance(carried_raw, dict):
        raise ValueError(f"invalid carried yield for node {node_id}")
    carried: dict[int, dict[str, int]] = {}
    for key, row in carried_raw.items():
        if not isinstance(key, str) or not key.isdigit() or str(int(key)) != key or int(key) < 1:
            raise ValueError(f"invalid yield owner {key!r} for node {node_id}")
        if not isinstance(row, dict) or not row:
            raise ValueError(f"invalid yield owner row for node {node_id}")
        out = {}
        for kind, n in row.items():
            if not isinstance(kind, str) or not kind:
                raise ValueError(f"invalid yield worker kind for node {node_id}")
            out[kind] = integer(n, 1)
        carried[int(key)] = out
    owed = _parse_pair(raw["owed"], "owed")
    if owed >= 1:
        raise ValueError(f"owed yield must be below one unit for node {node_id}")
    return _Yield(
        carried=carried,
        owed=owed,
        settled=integer(raw["settled"], 0),
        written_off=_parse_pair(raw["written_off"], "written_off"),
    )


def tc_deposit_binding(world) -> bool:
    """Cross-check a restored world's delivery policy against its opening settings."""
    systems = world.systems
    if systems is None:
        return False
    configured = (systems.settings.get("harvest") or {}).get("tc_deposit", False)
    active = systems.harvest is not None and systems.harvest.tc_deposit
    if type(active) is not bool or configured is not active:
        raise ValueError("tc_deposit differs from harvest settings")
    return active


class Harvest:
    """Independent harvest source, preparation, decay and accounting engine."""

    # Keep the field absent from existing default graphs and their forks.
    tc_deposit = False

    def __init__(self, config: dict):
        if not isinstance(config, dict):
            raise ValueError("config must be a JSON dict")
        unknown = set(config) - _CONFIG_KEYS
        if unknown:
            raise ValueError(f"unknown harvest config keys: {sorted(unknown)}")
        if config.get("schema") != CONFIG_SCHEMA:
            raise ValueError(f"expected schema {CONFIG_SCHEMA!r}")
        label = config.get("label", CONFIG_SCHEMA)
        if not isinstance(label, str) or not label:
            raise ValueError("label must be a non-empty string")
        scale_existing = _parse_bool(
            config.get("scale_existing_supplies", False),
            "scale_existing_supplies",
        )
        raw_sources = config.get("sources")
        if not isinstance(raw_sources, dict):
            raise ValueError("sources must be a dict")
        parsed = {}
        for name in sorted(raw_sources):
            parsed[name] = _parse_source(name, raw_sources[name])
        self.label = label
        self.sources = MappingProxyType(parsed)
        self.scale_existing_supplies = scale_existing
        if _parse_bool(config.get("tc_deposit", False), "tc_deposit"):
            self.tc_deposit = True
        self.fingerprint = digest(self.export())
        # Field structure kind -> source. Parsed apart from the source config (see from_settings).
        self.farm_sources = MappingProxyType({})
        self._nodes: dict[int, _NodeState] = {}
        self._last_finish_tick: int | None = None

    @classmethod
    def from_settings(cls, settings: dict | None) -> Harvest:
        """World ``systems["harvest"]`` entry: a ``sim.harvest.v1`` config plus an optional
        ``farm_sources`` mapping. Settings containing only farm mappings or the
        boolean switches use :func:`default_config`. Never reads files."""
        if settings is None:
            settings = {}
        if not isinstance(settings, dict):
            raise ValueError("harvest settings must be a JSON dict")
        config = {k: v for k, v in settings.items() if k != "farm_sources"}
        if set(config) <= {"scale_existing_supplies", "tc_deposit"}:
            config = {**default_config(), **config}
        inst = cls(config)
        farms = settings.get("farm_sources", {})
        if not isinstance(farms, dict):
            raise ValueError("farm_sources must map field structure kinds to source names")
        parsed = {}
        for kind in sorted(farms, key=str):
            name = farms[kind]
            if not isinstance(kind, str) or not kind:
                raise ValueError("farm_sources keys must be non-empty structure kinds")
            if not isinstance(name, str) or name not in inst.sources:
                raise ValueError(f"farm_sources[{kind!r}] names unknown source {name!r}")
            parsed[kind] = name
        inst.farm_sources = MappingProxyType(parsed)
        return inst

    def bind(self, w) -> None:
        """Check ``farm_sources`` against the world's rules: dedicated supply structures whose
        resource and medium the source accepts."""
        for kind, name in self.farm_sources.items():
            if kind not in w.rules.supplies:
                raise ValueError(f"farm_sources: {kind!r} is not a resource supply structure")
            self.check(name, w.rules.supplies[kind][0], w.rules.types[kind].medium)

    def check(self, source: str, kind: str, medium: str) -> None:
        """Raise ``ValueError`` unless ``source`` may describe a node of ``kind``/``medium``.
        Has no side effects, so a host can validate before creating the node."""
        if not isinstance(source, str) or source not in self.sources:
            raise ValueError(f"unknown harvest source {source!r}")
        spec = self.sources[source]
        if kind not in spec.kinds:
            raise ValueError(f"node kind {kind!r} is incompatible with source {source!r} ({spec.kinds})")
        if medium != spec.medium:
            raise ValueError(
                f"node medium {medium!r} is incompatible with source {source!r} ({spec.medium!r})"
            )

    @classmethod
    def load(cls, path: str | Path) -> Harvest:
        raw = json.loads(
            Path(path).read_text(encoding="utf8"),
            object_pairs_hook=_no_duplicate_keys,
        )
        return cls(raw)

    @classmethod
    def from_state(cls, config: dict, state: dict) -> Harvest:
        inst = cls(config)
        inst.load_state(state)
        return inst

    def export(self) -> dict:
        data = {
            "schema": CONFIG_SCHEMA,
            "label": self.label,
            "sources": {name: spec.export() for name, spec in self.sources.items()},
        }
        if self.scale_existing_supplies:
            data["scale_existing_supplies"] = True
        if self.tc_deposit:
            data["tc_deposit"] = True
        return data

    def register(self, w, node: Node, source: str) -> None:
        """Associate an already-created ``Node`` in ``w`` with a configured source."""
        if not isinstance(node, Node):
            raise ValueError("node must be a Node instance")
        if w.nodes.get(node.id) is not node:
            raise ValueError(f"node {node.id} is not registered in world")
        if node.id in self._nodes:
            raise ValueError(f"node {node.id} is already registered")
        self.check(source, node.kind, node.medium)
        spec = self.sources[source]
        amount = integer(node.amount, 0)
        active = spec.decay_start == "on_register" and spec.decay_rate > 0 and amount > 0
        self._nodes[node.id] = _NodeState(
            id=node.id,
            source=source,
            kind=node.kind,
            medium=node.medium,
            initial_amount=amount,
            ripe=Ripe.start(spec.growth, w.tick, amount),
            prep_left=spec.prep_work,
            decay_active=active,
            decay_started_tick=w.tick if active else None,
            skip_decay_tick=w.tick if active else None,
            depleted=(amount == 0),
            depleted_tick=w.tick if amount == 0 else None,
            yld=_Yield() if spec.yield_ratios else None,
        )

    def source(self, node_id: int) -> str | None:
        """Return configured source identifier for ``node_id``, or ``None`` if unregistered."""
        if type(node_id) is not int:
            return None
        entry = self._nodes.get(node_id)
        return entry.source if entry is not None else None

    def observed_sources(self, w, owner: int) -> dict[int, str]:
        """Seat-local handle -> source name for nodes already seen by ``owner`` only."""
        w._refresh()
        player = w.players[owner]
        visible_map = {}
        for idx, node_id in enumerate(player.resources, 1):
            entry = self._nodes.get(node_id)
            if entry is not None:
                visible_map[-idx] = entry.source
        return visible_map

    def allowed(self, w, u, node: Node) -> bool:
        """Return whether unit ``u`` is permitted to harvest ``node``."""
        if not isinstance(node, Node):
            return False
        player = w.players.get(u.owner)
        if player is None or player.defeated:
            return False
        unit_spec = player.types.get(u.kind)
        if unit_spec is None or unit_spec.footprint or u.inside or u.builders_needed:
            return False
        if node.kind not in unit_spec.gathers:
            return False
        entry = self._nodes.get(node.id)
        if entry is None:
            return node.medium == unit_spec.medium
        spec = self.sources[entry.source]
        if node.kind not in spec.kinds or node.medium != spec.medium:
            return False
        if spec.gatherers is not None:
            return u.kind in spec.gatherers
        return node.medium == unit_spec.medium

    def capacity(self, u, node: Node, base: int, *, w=None) -> int:
        """Return positive integer carry capacity for ``u`` when gathering ``node``."""
        base = integer(base, 1)
        if not isinstance(node, Node):
            raise ValueError("node must be a Node instance")
        entry = self._nodes.get(node.id)
        if entry is None:
            return base
        civ = ""
        techs: tuple[str, ...] | list[str] = ()
        if w is not None:
            player = w.players.get(u.owner)
            if player is not None:
                civ = player.slot.civ
                techs = player.techs
        return self.sources[entry.source].capacity_for(u.kind, base, civ=civ, techs=techs)

    def work(self, w, u, node: Node, base: int, *, space: int | None = None) -> int:
        """Return non-negative integer micro-units contributed by ``u`` this tick.

        The host converts accumulated work into integer units, deducts ``node.amount``,
        and credits ``u.cargo``. This method never deducts inventory itself.
        """
        base = integer(base, 0)
        if not isinstance(node, Node):
            raise ValueError("node must be a Node instance")
        if base == 0 or node.amount <= 0 or not self.allowed(w, u, node):
            return 0
        entry = self._nodes.get(node.id)
        if entry is None:
            return base
        animals = getattr(w, "livestock", None)
        if animals and animals.holds(node.id):
            return 0            # nothing to collect, prepare or spoil before the kill
        spec = self.sources[entry.source]
        if entry.tick_work_tick != w.tick:
            entry.tick_work_tick = w.tick
            entry.tick_work_calls = 0
            entry.tick_prep_start = entry.prep_left
            entry.tick_decay_armed = False
        entry.tick_work_calls += 1
        if spec.decay_start == "on_harvest":
            self._arm(w, entry)

        player = w.players[u.owner]
        eff = round(base * spec.multiplier_for(u.kind, civ=player.slot.civ, techs=player.techs))
        if entry.yld is not None:
            ratio = spec.ratio_for(u.kind)
            if ratio.labor == "consumed":
                # Work counts site units; the host's work counter counts carried units.
                eff = eff * ratio.carried // ratio.consumed
        dt = Fraction(1, w.hz)
        if entry.prep_left >= dt:
            # Preparation is person-seconds: each worker present this tick spends dt of it.
            entry.prep_left -= dt
            if entry.prep_left == 0 and spec.decay_start == "after_prep":
                self._arm(w, entry)
            return 0
        # Only the part of the tick left after preparation produces work.
        share = (dt - entry.prep_left) / dt
        entry.prep_left = Fraction(0)
        if spec.decay_start == "after_prep":
            self._arm(w, entry)
        amount = (eff * share.numerator) // share.denominator
        if entry.ripe is not None:
            entry.ripe.advance(spec.growth, w, node)
            if space is None:
                space = self.capacity(u, node, w.spec(u).capacity, w=w) - u.cargo
            return entry.ripe.limit(amount, u.work, w.hz * MICRO, space)
        return amount

    @staticmethod
    def _arm(w, entry: _NodeState) -> None:
        if not entry.decay_active:
            entry.decay_active = True
            entry.decay_started_tick = w.tick
            entry.tick_decay_armed = True

    def yields(self, node: Node) -> bool:
        """Whether ``node`` converts site stock to cargo through :meth:`draw`."""
        entry = self._nodes.get(node.id) if isinstance(node, Node) else None
        return entry is not None and entry.yld is not None

    def draw(self, w, u, node: Node, wanted: int) -> int:
        """Load up to ``wanted`` cargo units for ``u`` from a yield node and return the count.

        Removes whole site units from ``node.amount`` and records the conversion. The host
        adds the result to ``u.cargo`` and spends that much work; it never deducts the node
        itself nor calls :meth:`on_collect`. Stock too small to give this worker a whole
        carried unit is written off once the worker has a full unit of work for it."""
        wanted = integer(wanted, 0)
        entry = self._nodes.get(node.id) if isinstance(node, Node) else None
        if entry is None or entry.yld is None:
            raise ValueError("draw needs a registered node with yield_ratios")
        if wanted == 0 or node.amount <= 0:
            return 0
        y = entry.yld
        ratio = self.sources[entry.source].ratio_for(u.kind)
        free = (node.amount - y.owed) / ratio.cost
        units = min(wanted, free.numerator // free.denominator)
        if units == 0:
            self._settle(w, entry, node, node.amount, "stranded")
            return 0
        owed = y.owed + units * ratio.cost
        whole = owed.numerator // owed.denominator
        y.owed = owed - whole
        row = y.carried.setdefault(u.owner, {})
        row[u.kind] = row.get(u.kind, 0) + units
        if whole:
            node.amount -= whole
            entry.collected += whole
            entry.collected_by_owner[u.owner] = entry.collected_by_owner.get(u.owner, 0) + whole
        return units

    @staticmethod
    def _settle(w, entry: _NodeState, node: Node, units: int, cause: str) -> None:
        """Remove ``units`` whole site units that will never become cargo. Any owed fraction
        rides on the first of them; the rest of each unit is written off."""
        y = entry.yld
        if units < 1 or units > node.amount:
            raise AssertionError(f"invalid settlement on node {node.id}")
        residue = units - y.owed
        node.amount -= units
        y.settled += units
        y.written_off += residue
        y.owed = Fraction(0)
        w._dirty = True
        w.event(
            "harvest_yield_written_off",
            node.id,
            source=entry.source,
            resource=node.kind,
            cause=cause,
            amount=units,
            residue=_pair(residue),
            remaining=node.amount,
        )

    def on_collect(self, w, u, node: Node, units: int) -> None:
        """Optional host callback after deducting ``units`` from ``node.amount`` for accounting."""
        units = integer(units, 0)
        if not isinstance(node, Node):
            raise ValueError("node must be a Node instance")
        if node.amount < 0:
            raise ValueError(f"negative remaining amount on node {node.id}")
        if units == 0:
            return
        entry = self._nodes.get(node.id)
        if entry is None:
            return
        if entry.yld is not None:
            raise ValueError(f"node {node.id} is collected through draw, not on_collect")
        if entry.ripe is not None:
            if entry.ripe.amount < units:
                raise AssertionError("harvest exceeds ripe stock")
            entry.ripe.amount -= units
        entry.collected += units
        entry.collected_by_owner[u.owner] = entry.collected_by_owner.get(u.owner, 0) + units

    def on_renew(self, w, node: Node, added: int) -> None:
        """Optional host callback after replenishing a registered supply node (e.g. farm)."""
        added = integer(added, 1)
        if not isinstance(node, Node):
            raise ValueError("node must be a Node instance")
        entry = self._nodes.get(node.id)
        if entry is None:
            return
        spec = self.sources[entry.source]
        if entry.yld is not None and entry.yld.owed:
            raise AssertionError(f"owed yield on renewed node {node.id}")
        entry.renewed += added
        entry.ripe = Ripe.start(spec.growth, w.tick, node.amount)
        entry.depleted = False
        entry.depleted_tick = None
        entry.prep_left = spec.prep_work
        entry.decay_acc = Fraction(0)
        active = spec.decay_start == "on_register" and spec.decay_rate > 0 and node.amount > 0
        entry.decay_active = active
        entry.decay_started_tick = w.tick if active else None
        entry.skip_decay_tick = w.tick if active else None
        entry.tick_work_tick = None
        entry.tick_work_calls = 0
        entry.tick_prep_start = Fraction(0)
        entry.tick_decay_armed = False

    def on_supply_upgrade(
        self,
        w,
        p,
        tech: str,
        before_supplies: dict[str, tuple[str, int]],
        after_supplies: dict[str, tuple[str, int]],
    ) -> tuple[dict, ...]:
        """Scale remaining stock on this player's live registered renewable supply nodes."""
        if not self.scale_existing_supplies or p.defeated:
            return ()
        scales: dict[str, tuple[str, int, int]] = {}
        for kind, after_pair in after_supplies.items():
            before_pair = before_supplies.get(kind)
            if before_pair is None:
                continue
            old_res, old_total = before_pair
            new_res, new_total = after_pair
            if old_res != new_res or old_total <= 0 or new_total <= old_total:
                continue
            scales[kind] = (new_res, old_total, new_total)
        if not scales:
            return ()

        owner = p.slot.id
        emitted: list[dict] = []
        for node_id in sorted(self._nodes):
            entry = self._nodes[node_id]
            if entry.depleted:
                continue
            node = w.nodes.get(node_id)
            if node is None or node.amount <= 0 or not node.farm:
                continue
            field = w.units.get(node.farm)
            if (
                field is None
                or field.owner != owner
                or field.builders_needed
                or field.renewing
                or field.resource_id != node.id
            ):
                continue
            scale = scales.get(field.kind)
            if scale is None:
                continue
            res_kind, old_total, new_total = scale
            if node.kind != res_kind or entry.kind != res_kind:
                continue
            before = node.amount
            after = _scale_half_up(before, new_total, old_total)
            added = after - before
            if added <= 0:
                continue
            node.amount = after
            entry.upgraded += added
            w._dirty = True
            payload = {
                "owner": owner,
                "farm": field.id,
                "kind_name": field.kind,
                "tech": tech,
                "source": entry.source,
                "resource": node.kind,
                "old_supply": old_total,
                "new_supply": new_total,
                "before": before,
                "after": after,
                "added": added,
            }
            w.event("harvest_supply_upgraded", node.id, **payload)
            emitted.append({"tick": w.tick, "event": "harvest_supply_upgraded", "node": node.id, **payload})
        return tuple(emitted)

    def on_destroy(self, w, node: Node, lost: int) -> None:
        """Optional host callback when a registered supply site is destroyed and loses ``lost`` units."""
        lost = integer(lost, 0)
        if not isinstance(node, Node):
            raise ValueError("node must be a Node instance")
        entry = self._nodes.get(node.id)
        if entry is None:
            return
        if entry.yld is not None and entry.yld.owed:
            # The owed fraction was already carried away; its unit is not destroyed stock.
            if lost < 1 or node.amount:
                raise AssertionError(f"owed yield on node {node.id} without backing stock")
            lost -= 1
            node.amount = 1
            self._settle(w, entry, node, 1, "destroyed")
        entry.destroyed += lost
        if entry.ripe is not None:
            entry.ripe.advance(self.sources[entry.source].growth, w, node)
        if node.amount == 0 and not entry.depleted:
            entry.depleted = True
            entry.depleted_tick = w.tick
            entry.decay_acc = Fraction(0)

    def finish(self, w) -> tuple[dict, ...]:
        """Process end-of-tick decay and depletion events. Idempotent per tick."""
        if self._last_finish_tick == w.tick:
            return ()
        self._last_finish_tick = w.tick
        emitted: list[dict] = []
        dt = Fraction(1, w.hz)

        for node_id in sorted(self._nodes):
            entry = self._nodes[node_id]
            node = w.nodes.get(node_id)
            if node is None:
                continue
            if node.amount < 0:
                raise AssertionError(f"negative node amount for {node_id}: {node.amount}")

            spec = self.sources[entry.source]
            decayed_this_tick = 0
            settled_by_decay = False
            if node.amount > 0 and entry.decay_active and spec.decay_rate > 0:
                if entry.skip_decay_tick == w.tick:
                    decay_dt = Fraction(0)
                elif entry.tick_decay_armed and entry.tick_work_tick == w.tick and spec.decay_start == "after_prep":
                    decay_dt = dt - entry.tick_prep_start / entry.tick_work_calls
                    if decay_dt < 0:
                        decay_dt = Fraction(0)
                else:
                    decay_dt = dt

                if decay_dt > 0:
                    entry.decay_acc += spec.decay_per_second * decay_dt
                    whole = int(entry.decay_acc)
                    if whole > 0 and entry.yld is not None and entry.yld.owed and whole >= node.amount:
                        # Decay reaching the partly carried unit settles it, never re-sells it.
                        self._settle(w, entry, node, 1, "decay")
                        settled_by_decay = True
                        if not node.amount:
                            entry.decay_acc = Fraction(0)
                            whole = 0
                    if whole > 0:
                        lost = min(node.amount, whole)
                        node.amount -= lost
                        entry.decayed += lost
                        entry.decay_acc = Fraction(0) if node.amount == 0 else entry.decay_acc - lost
                        decayed_this_tick = lost
                        w._dirty = True
                        w.event(
                            "harvest_decay",
                            node.id,
                            source=entry.source,
                            resource=node.kind,
                            amount=lost,
                            remaining=node.amount,
                        )
                        emitted.append({
                            "tick": w.tick,
                            "event": "harvest_decay",
                            "node": node.id,
                            "source": entry.source,
                            "resource": node.kind,
                            "amount": lost,
                            "remaining": node.amount,
                        })

            if entry.ripe is not None:
                entry.ripe.advance(spec.growth, w, node)
            if node.amount == 0 and not entry.depleted:
                entry.depleted = True
                entry.depleted_tick = w.tick
                entry.decay_acc = Fraction(0)
                cause = "decay" if decayed_this_tick > 0 or settled_by_decay else "harvest"
                w.event(
                    "harvest_depleted",
                    node.id,
                    source=entry.source,
                    resource=node.kind,
                    cause=cause,
                    collected=entry.collected,
                    decayed=entry.decayed,
                )
                emitted.append({
                    "tick": w.tick,
                    "event": "harvest_depleted",
                    "node": node.id,
                    "source": entry.source,
                    "resource": node.kind,
                    "cause": cause,
                    "collected": entry.collected,
                    "decayed": entry.decayed,
                })

            # Clear per-tick transient fields once finish completes for this tick.
            entry.tick_work_tick = None
            entry.tick_work_calls = 0
            entry.tick_prep_start = Fraction(0)
            entry.tick_decay_armed = False
            if entry.skip_decay_tick is not None and entry.skip_decay_tick <= w.tick:
                entry.skip_decay_tick = None

        return tuple(emitted)

    def audit(self, w) -> None:
        """Double-entry conservation checks for all registered nodes and non-negative balances."""
        for node_id, node in w.nodes.items():
            if type(node.amount) is not int or node.amount < 0:
                raise AssertionError(f"invalid amount {node.amount!r} on node {node_id}")
        for node_id, entry in self._nodes.items():
            if node_id not in w.nodes:
                raise AssertionError(f"registered node {node_id} missing from world")
            node = w.nodes[node_id]
            if entry.ripe is not None:
                limit = min(node.amount, self.sources[entry.source].growth.capacity)
                if not 0 <= entry.ripe.amount <= limit or entry.ripe.tick > w.tick:
                    raise AssertionError(f"invalid growth state on node {node_id}")
            if entry.prep_left < 0 or entry.decay_acc < 0:
                raise AssertionError(f"negative accumulator on node {node_id}")
            if sum(entry.collected_by_owner.values()) != entry.collected:
                raise AssertionError(f"per-owner collection mismatch on node {node_id}")
            if type(entry.upgraded) is not int or entry.upgraded < 0:
                raise AssertionError(f"invalid upgraded amount on node {node_id}")
            supply = entry.initial_amount + entry.renewed + entry.upgraded
            accounted = node.amount + entry.collected + entry.decayed + entry.destroyed
            y = entry.yld
            if y is not None:
                accounted += y.settled
                if not 0 <= y.owed < 1 or y.owed > node.amount or y.written_off < 0:
                    raise AssertionError(f"invalid yield accumulator on node {node_id}")
                if entry.collected + y.settled + y.owed != y.converted(self.sources[entry.source]) + y.written_off:
                    raise AssertionError(f"yield conversion mismatch on node {node_id}")
            if supply != accounted:
                raise AssertionError(
                    f"conservation mismatch on node {node_id} ({entry.source}): "
                    f"supply={supply} (initial={entry.initial_amount}, renewed={entry.renewed}, "
                    f"upgraded={entry.upgraded}) != remaining({node.amount}) "
                    f"+ collected({entry.collected}) + decayed({entry.decayed}) "
                    f"+ destroyed({entry.destroyed})"
                    + (f" + settled({y.settled})" if y is not None else "")
                )

    def state(self) -> dict:
        """Return a complete, fresh JSON-serializable state snapshot."""
        return {
            "schema": STATE_SCHEMA,
            "config_fingerprint": self.fingerprint,
            "last_finish_tick": self._last_finish_tick,
            "nodes": {
                str(node_id): self._nodes[node_id].export()
                for node_id in sorted(self._nodes)
            },
        }

    def load_state(self, state: dict) -> None:
        """Restore complete internal state from a ``state()`` dict."""
        if not isinstance(state, dict):
            raise ValueError("state must be a dict")
        unknown = set(state) - _STATE_KEYS
        if unknown:
            raise ValueError(f"unknown harvest state keys: {sorted(unknown)}")
        if state.get("schema") != STATE_SCHEMA:
            raise ValueError(f"expected state schema {STATE_SCHEMA!r}")
        if state.get("config_fingerprint") != self.fingerprint:
            raise ValueError("state config_fingerprint does not match current Harvest config")
        last_finish_tick = _parse_optional_tick(state.get("last_finish_tick"))
        raw_nodes = state.get("nodes")
        if not isinstance(raw_nodes, dict):
            raise ValueError("state nodes must be a dict")

        restored: dict[int, _NodeState] = {}
        for key, row in raw_nodes.items():
            if not isinstance(key, str) or not isinstance(row, dict):
                raise ValueError("invalid node state entry")
            row_keys = set(row)
            if not _NODE_STATE_KEYS <= row_keys or row_keys - (_NODE_STATE_KEYS | _OPTIONAL_NODE_STATE_KEYS):
                raise ValueError(f"invalid keys in node state {key!r}")
            node_id = row["id"]
            if type(node_id) is not int or str(node_id) != key:
                raise ValueError(f"node id mismatch for key {key!r}")
            src_name = row["source"]
            if not isinstance(src_name, str) or src_name not in self.sources:
                raise ValueError(f"unknown source {src_name!r} in state")
            spec = self.sources[src_name]
            kind = row["kind"]
            medium = row["medium"]
            if kind not in spec.kinds or medium != spec.medium:
                raise ValueError(f"incompatible kind/medium in state for node {node_id}")
            raw_by_owner = row["collected_by_owner"]
            if not isinstance(raw_by_owner, dict):
                raise ValueError("collected_by_owner must be a dict")
            by_owner: dict[int, int] = {}
            for ok, ov in raw_by_owner.items():
                if not isinstance(ok, str):
                    raise ValueError("owner key must be a string")
                try:
                    oid = int(ok)
                except ValueError as exc:
                    raise ValueError(f"invalid owner key {ok!r}") from exc
                if str(oid) != ok or oid < 1:
                    raise ValueError(f"invalid owner key {ok!r}")
                by_owner[oid] = integer(ov, 0)
            collected = integer(row["collected"], 0)
            if sum(by_owner.values()) != collected:
                raise ValueError(f"collected_by_owner sum mismatch for node {node_id}")
            entry = _NodeState(
                id=node_id,
                source=src_name,
                kind=kind,
                medium=medium,
                initial_amount=integer(row["initial_amount"], 0),
                renewed=integer(row["renewed"], 0),
                upgraded=integer(row["upgraded"], 0) if "upgraded" in row else 0,
                collected=collected,
                collected_by_owner=by_owner,
                decayed=integer(row["decayed"], 0),
                destroyed=integer(row["destroyed"], 0),
                prep_left=_parse_pair(row["prep_left"], "prep_left"),
                decay_active=_parse_bool(row["decay_active"], "decay_active"),
                decay_started_tick=_parse_optional_tick(row["decay_started_tick"]),
                skip_decay_tick=_parse_optional_tick(row["skip_decay_tick"]),
                decay_acc=_parse_pair(row["decay_acc"], "decay_acc"),
                depleted=_parse_bool(row["depleted"], "depleted"),
                depleted_tick=_parse_optional_tick(row["depleted_tick"]),
                tick_work_tick=_parse_optional_tick(row["tick_work_tick"]),
                tick_work_calls=integer(row["tick_work_calls"], 0),
                tick_prep_start=_parse_pair(row["tick_prep_start"], "tick_prep_start"),
                tick_decay_armed=_parse_bool(row["tick_decay_armed"], "tick_decay_armed"),
            )
            if (
                entry.prep_left > spec.prep_work
                or entry.tick_prep_start > spec.prep_work
                or entry.decay_acc >= 1
                or (entry.decay_active and spec.decay_start == "none")
                or (entry.decay_active != (entry.decay_started_tick is not None))
                or (entry.tick_decay_armed and (entry.tick_work_tick is None or entry.tick_work_calls < 1))
                or (entry.tick_work_tick is None and entry.tick_work_calls != 0)
                or (entry.depleted != (entry.depleted_tick is not None))
            ):
                raise ValueError(f"inconsistent harvest state for node {node_id}")
            if ("yield" in row) != bool(spec.yield_ratios):
                raise ValueError(f"yield state missing or unexpected for node {node_id}")
            if spec.yield_ratios:
                entry.yld = _load_yield(row["yield"], node_id)
                rest = (
                    entry.initial_amount + entry.renewed + entry.upgraded - entry.collected
                    - entry.decayed - entry.destroyed - entry.yld.settled
                )
                if (
                    rest < entry.yld.owed
                    or entry.collected + entry.yld.settled + entry.yld.owed
                    != entry.yld.converted(spec) + entry.yld.written_off
                ):
                    raise ValueError(f"inconsistent yield ledger for node {node_id}")
            if ("ripe" in row) != (spec.growth is not None):
                raise ValueError(f"growth state missing or unexpected for node {node_id}")
            if spec.growth is not None:
                remaining = (
                    entry.initial_amount
                    + entry.renewed
                    + entry.upgraded
                    - entry.collected
                    - entry.decayed
                    - entry.destroyed
                    - (entry.yld.settled if entry.yld is not None else 0)
                )
                entry.ripe = Ripe.load(spec.growth, row["ripe"], remaining, last_finish_tick)
            restored[node_id] = entry

        self._nodes = restored
        self._last_finish_tick = last_finish_tick

    def __deepcopy__(self, memo):
        clone = object.__new__(type(self))
        memo[id(self)] = clone
        clone.label = self.label
        clone.sources = self.sources
        clone.scale_existing_supplies = self.scale_existing_supplies
        if self.tc_deposit:
            clone.tc_deposit = True
        clone.fingerprint = self.fingerprint
        clone.farm_sources = self.farm_sources
        clone._nodes = deepcopy(self._nodes, memo)
        clone._last_finish_tick = self._last_finish_tick
        return clone

    def fork(self) -> Harvest:
        return deepcopy(self)

    def checksum(self) -> str:
        return digest(self.state())
