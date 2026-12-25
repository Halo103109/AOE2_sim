"""Configurable area splash damage, elevation modifiers, and battlefield healing.

Standalone extension designed to attach to ``World.battlefield`` without modifying
core simulation state semantics when unconfigured. Uses only Python standard library
and existing ``sim`` modules.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import floor, fsum, hypot, isfinite

from . import combat
from .blast_filter import DISTANCE_MODES, allows, center_or_edge, validate_groups
from .model import Order, Shot
from .rules import Spec

SCHEMA = "sim.battlefield.v1"
FALLOFF_MODES = ("flat", "linear", "quadratic")
FRIENDLY_MODES = ("none", "own", "all")
MISS_MODES = ("none", "splash")
ALWAYS_EXCLUDED_HEAL_GROUPS = frozenset(("building", "siege"))

_TOP_KEYS = frozenset(("schema", "weapons", "elevation", "healers"))
_WEAPON_KEYS = frozenset((
    "radius",
    "inner_radius",
    "falloff",
    "scale",
    "edge_scale",
    "friendly_fire",
    "friendly_scale",
    "self_damage",
    "on_miss",
    "miss_scale",
    "min_damage",
    "target_groups",
    "distance",
))
_ELEVATION_KEYS = frozenset((
    "high_multiplier",
    "low_multiplier",
    "threshold",
    "min_damage",
))
_HEALER_KEYS = frozenset((
    "range",
    "rate",
    "self_heal",
    "exclude_groups",
    "exclude_kinds",
))

_EPS = 1e-9
_RANGE_EPS = 1e-8
_HP_EPS = 1e-12


def _finite(value, name, *, minimum=None, exclusive_min=None, maximum=None):
    if type(value) not in (int, float) or not isfinite(value):
        raise ValueError(f"{name} must be a finite number, got {value!r}")
    out = float(value)
    if minimum is not None and out < minimum:
        raise ValueError(f"{name} must be >= {minimum}, got {value!r}")
    if exclusive_min is not None and out <= exclusive_min:
        raise ValueError(f"{name} must be > {exclusive_min}, got {value!r}")
    if maximum is not None and out > maximum:
        raise ValueError(f"{name} must be <= {maximum}, got {value!r}")
    return out


def _flag(value, name):
    if type(value) is not bool:
        raise ValueError(f"{name} must be a boolean, got {value!r}")
    return value


def _choice(value, options, name):
    if type(value) is not str or value not in options:
        raise ValueError(f"{name} must be one of {options}, got {value!r}")
    return value


def _names(value, name):
    if not isinstance(value, (list, tuple)) or not all(
        type(item) is str and item for item in value
    ):
        raise ValueError(f"{name} must be a list of non-empty strings")
    return frozenset(value)


@dataclass(frozen=True, slots=True)
class FieldShot(Shot):
    """Frozen projectile carrying launch-time weapon attributes for splash resolution."""

    attacker: Spec

    def __post_init__(self):
        if not isinstance(self.attacker, Spec):
            raise ValueError("attacker must be a frozen weapon Spec")


@dataclass(frozen=True, slots=True)
class SplashWeapon:
    radius: float
    inner_radius: float = 0.0
    falloff: str = "linear"
    scale: float = 1.0
    edge_scale: float = 0.0
    friendly_fire: str = "none"
    friendly_scale: float = 0.0
    self_damage: bool = False
    on_miss: str = "none"
    miss_scale: float = 0.0
    min_damage: float = 0.0
    target_groups: tuple[str, ...] = ()
    distance: str = 'edge'


@dataclass(frozen=True, slots=True)
class ElevationRule:
    high_multiplier: float = 1.0
    low_multiplier: float = 1.0
    threshold: float = 0.0
    min_damage: float = 1.0

    @property
    def active(self):
        return self.high_multiplier != 1.0 or self.low_multiplier != 1.0


@dataclass(frozen=True, slots=True)
class HealerRule:
    range: float
    rate: float
    self_heal: bool = False
    exclude_groups: frozenset[str] = ALWAYS_EXCLUDED_HEAL_GROUPS
    exclude_kinds: frozenset[str] = frozenset()


def _parse_weapon(name, row):
    if type(name) is not str or not name:
        raise ValueError(f"weapon name must be a non-empty string, got {name!r}")
    if not isinstance(row, dict):
        raise ValueError(f"weapon config for {name!r} must be a dict")
    extra = set(row) - _WEAPON_KEYS
    if extra:
        raise ValueError(f"unknown fields in weapon {name!r}: {sorted(extra)}")
    if "radius" not in row:
        raise ValueError(f"weapon {name!r} requires 'radius'")

    radius = _finite(row["radius"], f"{name}.radius", exclusive_min=0.0)
    inner_radius = _finite(
        row.get("inner_radius", 0.0),
        f"{name}.inner_radius",
        minimum=0.0,
        maximum=radius,
    )
    falloff = _choice(row.get("falloff", "linear"), FALLOFF_MODES, f"{name}.falloff")
    scale = _finite(row.get("scale", 1.0), f"{name}.scale", exclusive_min=0.0)

    if "edge_scale" in row:
        edge_scale = _finite(
            row["edge_scale"], f"{name}.edge_scale", minimum=0.0, maximum=scale
        )
        if falloff == "flat" and edge_scale != scale:
            raise ValueError(f"{name}.edge_scale must equal scale when falloff='flat'")
        if inner_radius == radius and edge_scale != scale:
            raise ValueError(
                f"{name}.edge_scale must equal scale when inner_radius == radius"
            )
    else:
        edge_scale = scale if (falloff == "flat" or inner_radius == radius) else 0.0

    friendly_fire = _choice(
        row.get("friendly_fire", "none"), FRIENDLY_MODES, f"{name}.friendly_fire"
    )
    if "friendly_scale" in row:
        friendly_scale = _finite(
            row["friendly_scale"], f"{name}.friendly_scale", minimum=0.0
        )
        if friendly_fire == "none" and friendly_scale > 0.0:
            raise ValueError(
                f"{name}.friendly_scale > 0 requires friendly_fire != 'none'"
            )
        if friendly_fire != "none" and friendly_scale <= 0.0:
            raise ValueError(
                f"{name}.friendly_scale must be > 0 when friendly_fire is enabled"
            )
    else:
        friendly_scale = 0.0 if friendly_fire == "none" else 1.0

    self_damage = _flag(row.get("self_damage", False), f"{name}.self_damage")
    if self_damage and friendly_fire == "none":
        raise ValueError(f"{name}.self_damage requires friendly_fire != 'none'")

    on_miss = _choice(row.get("on_miss", "none"), MISS_MODES, f"{name}.on_miss")
    if "miss_scale" in row:
        miss_scale = _finite(row["miss_scale"], f"{name}.miss_scale", minimum=0.0)
        if on_miss == "none" and miss_scale > 0.0:
            raise ValueError(f"{name}.miss_scale > 0 requires on_miss='splash'")
        if on_miss == "splash" and miss_scale <= 0.0:
            raise ValueError(f"{name}.miss_scale must be > 0 when on_miss='splash'")
    else:
        miss_scale = 0.0 if on_miss == "none" else 1.0

    min_damage = _finite(row.get("min_damage", 0.0), f"{name}.min_damage", minimum=0.0)
    return SplashWeapon(
        radius=radius,
        inner_radius=inner_radius,
        falloff=falloff,
        scale=scale,
        edge_scale=edge_scale,
        friendly_fire=friendly_fire,
        friendly_scale=friendly_scale,
        self_damage=self_damage,
        on_miss=on_miss,
        miss_scale=miss_scale,
        min_damage=min_damage,
        target_groups=validate_groups(row.get('target_groups')),
        distance=_choice(row.get('distance', 'edge'), DISTANCE_MODES, f'{name}.distance'),
    )


def _parse_elevation(row):
    if row is None:
        return None
    if not isinstance(row, dict):
        raise ValueError("elevation config must be a dict or None")
    extra = set(row) - _ELEVATION_KEYS
    if extra:
        raise ValueError(f"unknown fields in elevation config: {sorted(extra)}")
    high = _finite(
        row.get("high_multiplier", 1.0), "elevation.high_multiplier", minimum=1.0
    )
    low = _finite(
        row.get("low_multiplier", 1.0),
        "elevation.low_multiplier",
        exclusive_min=0.0,
        maximum=1.0,
    )
    threshold = _finite(row.get("threshold", 0.0), "elevation.threshold", minimum=0.0)
    min_damage = _finite(
        row.get("min_damage", 1.0), "elevation.min_damage", minimum=0.0
    )
    return ElevationRule(
        high_multiplier=high,
        low_multiplier=low,
        threshold=threshold,
        min_damage=min_damage,
    )


def _parse_healer(name, row):
    if type(name) is not str or not name:
        raise ValueError(f"healer name must be a non-empty string, got {name!r}")
    if not isinstance(row, dict):
        raise ValueError(f"healer config for {name!r} must be a dict")
    extra = set(row) - _HEALER_KEYS
    if extra:
        raise ValueError(f"unknown fields in healer {name!r}: {sorted(extra)}")
    if "range" not in row or "rate" not in row:
        raise ValueError(f"healer {name!r} requires 'range' and 'rate'")
    reach = _finite(row["range"], f"{name}.range", minimum=0.0)
    rate = _finite(row["rate"], f"{name}.rate", exclusive_min=0.0)
    self_heal = _flag(row.get("self_heal", False), f"{name}.self_heal")
    exclude_groups = ALWAYS_EXCLUDED_HEAL_GROUPS | _names(
        row.get("exclude_groups", ()), f"{name}.exclude_groups"
    )
    exclude_kinds = _names(row.get("exclude_kinds", ()), f"{name}.exclude_kinds")
    return HealerRule(
        range=reach,
        rate=rate,
        self_heal=self_heal,
        exclude_groups=exclude_groups,
        exclude_kinds=exclude_kinds,
    )


def _elevation_at(grid, point):
    """Sample elevation at ``point``, averaging adjacent cells on interior integer boundaries.

    Even-footprint buildings (e.g. 2x2, 4x4) sit at exact integer centers, where
    single-cell ``floor`` sampling biases toward ``+x``/``+y`` and breaks horizontal
    or vertical mirror symmetry on slopes. Averaging the adjacent symmetric cells on
    exact interior integer boundaries preserves odd-footprint single-cell centers,
    non-integer points, map edges, and legacy grids without elevation. This boundary
    tie-breaking convention is uncalibrated against the real game.
    """
    fn = getattr(grid, "elevation", None)
    if not callable(fn):
        return 0.0
    base = _finite(fn(point), "grid.elevation(point)")
    if not isinstance(point, (list, tuple)) or len(point) != 2:
        return base
    x, y = point
    if type(x) not in (int, float) or type(y) not in (int, float):
        return base
    if not (isfinite(x) and isfinite(y)):
        return base
    cx, cy = floor(x), floor(y)
    xs = (cx - 1, cx) if x == cx and cx > 0 else (cx,)
    ys = (cy - 1, cy) if y == cy and cy > 0 else (cy,)
    if len(xs) == 1 and len(ys) == 1:
        return base
    samples = [
        _finite(fn((ix + 0.5, iy + 0.5)), "grid.elevation(point)")
        for iy in ys
        for ix in xs
    ]
    return fsum(samples) / len(samples)


def _aim_distance(aim, unit, spec):
    dx = abs(unit.x - aim[0])
    dy = abs(unit.y - aim[1])
    if spec.footprint:
        half = spec.footprint / 2.0
        return hypot(max(0.0, dx - half), max(0.0, dy - half))
    return max(0.0, hypot(dx, dy) - spec.radius)


def _falloff_factor(weapon: SplashWeapon, distance: float) -> float:
    if distance > weapon.radius + _EPS:
        return 0.0
    if weapon.falloff == "flat" or distance <= weapon.inner_radius + _EPS:
        return weapon.scale
    span = weapon.radius - weapon.inner_radius
    if span <= 0.0:
        return weapon.scale
    t = min(1.0, max(0.0, (distance - weapon.inner_radius) / span))
    if weapon.falloff == "linear":
        return weapon.scale + (weapon.edge_scale - weapon.scale) * t
    # quadratic
    inv = 1.0 - t
    return weapon.edge_scale + (weapon.scale - weapon.edge_scale) * inv * inv


def _direct_hit(w, shot: Shot) -> bool:
    """Mirror ``combat.resolve``: True only when the primary target takes the direct hit."""
    target = w.units.get(shot.target)
    if target is None or target.inside or shot.damage <= 0:
        return False
    if shot.radius >= 0 and hypot(target.x - shot.aim[0], target.y - shot.aim[1]) > shot.radius:
        return False
    return True


def _heal_partner(w, a, b) -> bool:
    """Healing needs a full partner. Prefer ``w.partner`` so a truce never counts as alliance."""
    partner = getattr(w, "partner", None)
    if callable(partner):
        return bool(partner(a, b))
    return w.allied(a, b)


def _attacker_spec(w, shot: Shot):
    player = w.players.get(shot.owner)
    if player is not None and shot.kind in player.types:
        return player.types[shot.kind]
    return w.rules.types.get(shot.kind)


class Battlefield:
    """Optional combat & healing rules module attached to ``World.battlefield``."""

    # An observer puts a list here for one ``World.step`` and removes it again. Whichever engine
    # settles the tick, Python or native, then reports every arriving area shot through ``arrived``.
    arrivals = None

    def __init__(self, config=None):
        if config is None:
            config = {}
        if not isinstance(config, dict):
            raise ValueError("battlefield config must be a dict or None")
        extra = set(config) - _TOP_KEYS
        if extra:
            raise ValueError(f"unknown battlefield config keys: {sorted(extra)}")
        if "schema" in config and config["schema"] != SCHEMA:
            raise ValueError(f"expected schema {SCHEMA!r}, got {config['schema']!r}")

        raw_weapons = config.get("weapons", {})
        if not isinstance(raw_weapons, dict):
            raise ValueError("weapons config must be a dict")
        self.weapons = {
            name: _parse_weapon(name, row) for name, row in raw_weapons.items()
        }

        self.elevation = _parse_elevation(config.get("elevation"))

        raw_healers = config.get("healers", {})
        if not isinstance(raw_healers, dict):
            raise ValueError("healers config must be a dict")
        self.healers = {
            name: _parse_healer(name, row) for name, row in raw_healers.items()
        }

    def adjust(self, w, source, target, damage):
        """Apply elevation modifier at launch time. Returns ``damage`` unchanged if inactive."""
        if damage <= 0 or self.elevation is None or not self.elevation.active:
            return damage
        if source is None or target is None:
            return damage
        return self.adjust_at(w, source.pos, target.pos, damage)

    def adjust_at(self, w, origin, point, damage):
        """Point form also works when the original shooter no longer exists."""
        if damage <= 0 or self.elevation is None or not self.elevation.active:
            return damage
        delta = _elevation_at(w.grid, origin) - _elevation_at(w.grid, point)
        if delta > self.elevation.threshold:
            mult = self.elevation.high_multiplier
        elif delta < -self.elevation.threshold:
            mult = self.elevation.low_multiplier
        else:
            return damage
        adjusted = round(damage * mult, 9)
        return max(self.elevation.min_damage, adjusted)

    def arrived(self, shot, amount, result, impact=None):
        """Tell the observer what one area shot really did. ``amount`` is its direct damage.

        ``impact`` is the index in ``Projectiles.impacts`` for a moving missile, else None.
        """
        if self.arrivals is None or (weapon := self.weapons.get(shot.kind)) is None:
            return
        self.arrivals.append(dict(
            source=shot.source, kind=shot.kind, owner=shot.owner, point=shot.aim, result=result,
            radius=weapon.radius, exploded=amount > 0 or weapon.on_miss == "splash", impact=impact))

    def splash(self, w, shot: Shot, *, attacker=None, position=None):
        """Return additional ``Shot`` hits around ``shot.aim`` at impact without mutating HP.

        ``attacker`` is an optional weapon ``Spec`` frozen by the host at launch, so research
        completed while the projectile is in flight cannot change the blast. When omitted the
        owner's current definition of ``shot.kind`` is used. The original target is skipped
        only when ``combat.resolve`` would apply the direct hit to it; a target that dodged
        out of ``shot.radius`` or survived an accuracy miss remains an ordinary candidate.
        ``position(unit)`` optionally interpolates movement to the actual impact time.
        """
        if attacker is None:
            attacker = getattr(shot, "attacker", None)
        if attacker is not None and not isinstance(attacker, Spec):
            raise ValueError("attacker must be a frozen weapon Spec or None")
        weapon = self.weapons.get(shot.kind)
        if weapon is None:
            return ()

        if shot.damage <= 0:
            if weapon.on_miss != "splash":
                return ()
            miss_mult = weapon.miss_scale
        else:
            miss_mult = 1.0

        if attacker is None:
            attacker = _attacker_spec(w, shot)
        if attacker is None:
            return ()

        struck = shot.target if _direct_hit(w, shot) else None
        extras = []
        for victim in w.units.values():
            if victim.id == struck or victim.inside or victim.hp <= 0:
                continue
            if victim.id == shot.source and not weapon.self_damage:
                continue

            allied = w.allied(shot.owner, victim.owner)
            if allied:
                if weapon.friendly_fire == "none":
                    continue
                if weapon.friendly_fire == "own" and victim.owner != shot.owner:
                    continue
                friendly_mult = weapon.friendly_scale
            else:
                friendly_mult = 1.0

            vspec = w.spec(victim)
            if not combat.can_target(attacker, vspec):
                continue

            if weapon.target_groups and not allows(vspec, weapon.target_groups):
                continue
            if position is None and weapon.distance == 'edge':
                distance = _aim_distance(shot.aim, victim, vspec)
            else:
                pos = victim.pos if position is None else position(victim)
                distance = center_or_edge(shot.aim, pos, vspec, mode=weapon.distance)
            factor = _falloff_factor(weapon, distance)
            if factor <= 0.0:
                continue

            raw = combat.damage(attacker, vspec)
            dmg = round(raw * factor * friendly_mult * miss_mult, 9)
            if weapon.min_damage > 0.0 and dmg < weapon.min_damage:
                dmg = weapon.min_damage
            if dmg <= 0.0:
                continue

            extras.append(
                Shot(
                    shot.due,
                    shot.source,
                    shot.owner,
                    shot.kind,
                    victim.id,
                    dmg,
                    shot.aim,
                    -1.0,
                )
            )

        extras.sort(key=lambda item: item.target)
        return tuple(extras)

    def _resolve_heal_target(self, w, u, healer: HealerRule, handle):
        """Resolve a public heal handle (own ID or visible ally contact handle).

        Returns ``(target_unit, "")`` on success or ``(None, reason)`` on failure.
        Never exposes hidden units or non-visible referee IDs. Reads ``p.visible`` exactly as
        the host last froze it and never calls ``w._refresh()``.
        """
        if type(handle) is not int:
            return None, "invalid_target"

        p = w.players[u.owner]
        cand = w.units.get(handle)
        if cand is not None and cand.owner == u.owner:
            target = cand
        else:
            actual_id = p.identities.get(handle)
            if actual_id is None or actual_id not in p.visible:
                return None, "no_visible_target"
            target = w.units.get(actual_id)
            if target is None:
                return None, "no_visible_target"

        if target.hp <= 0:
            return None, "no_visible_target"
        if target.owner != u.owner and w.players[target.owner].defeated:
            return None, "defeated_target"
        if not _heal_partner(w, u.owner, target.owner):
            return None, "enemy_target"
        if target.inside:
            return None, "garrisoned"
        if target.id == u.id and not healer.self_heal:
            return None, "self_target"

        tspec = w.spec(target)
        if (
            tspec.footprint
            or tspec.group in healer.exclude_groups
            or tspec.name in healer.exclude_kinds
        ):
            return None, "ineligible_target"
        return target, ""

    def command(self, w, u, order: Order):
        """Validate and install a ``verb='heal'`` order, storing the public handle."""
        if not isinstance(order, Order) or order.verb != "heal":
            return "unknown"
        if (
            u is None
            or u.id != order.actor
            or w.units.get(u.id) is not u
            or u.inside
            or u.builders_needed
            or w.players[u.owner].defeated
        ):
            return "unavailable"

        healer = self.healers.get(u.kind)
        if healer is None:
            return "cannot_heal"

        # Uses the view frozen by the host for this tick; never refreshes mid-decision.
        _, reason = self._resolve_heal_target(w, u, healer, order.target)
        if reason:
            return reason

        clean = Order(u.id, "heal", order.target)
        if u.order != clean:
            u.assign(clean)
        return ""

    def plan(self, w, u, moves):
        """Approach via ``combat.travel`` and heal tick-by-tick up to target max HP."""
        if (
            u is None
            or u.order.verb != "heal"
            or w.units.get(u.id) is not u
            or u.inside
            or u.builders_needed
            or w.players[u.owner].defeated
        ):
            return

        healer = self.healers.get(u.kind)
        if healer is None:
            u.assign(Order(u.id, "idle"))
            return

        # Frozen per-tick view: every healer this tick sees the same sight snapshot.
        target, reason = self._resolve_heal_target(w, u, healer, u.order.target)
        if reason or target is None:
            u.assign(Order(u.id, "idle"))
            return

        tspec = w.spec(target)
        if target.hp >= tspec.hp - _HP_EPS:
            target.hp = float(tspec.hp)
            u.assign(Order(u.id, "idle"))
            return

        uspec = w.spec(u)
        distance = combat.separation(u, target, uspec, tspec)
        if distance > healer.range + _RANGE_EPS:
            if uspec.speed:
                my_extent = uspec.footprint / 2.0 if uspec.footprint else uspec.radius
                stop = healer.range + my_extent + tspec.radius
                combat.travel(w, u, target.pos, stop, moves)
            return

        gain = min(tspec.hp - target.hp, healer.rate / w.hz)
        if gain <= 0.0:
            u.assign(Order(u.id, "idle"))
            return

        before = target.hp
        new_hp = min(float(tspec.hp), round(before + gain, 9))
        if tspec.hp - new_hp <= _HP_EPS:
            new_hp = float(tspec.hp)
        target.hp = new_hp
        healed = round(new_hp - before, 9)
        if healed > 0.0:
            w.event("heal", u.id, target=target.id, amount=healed, hp=target.hp)

        if target.hp >= tspec.hp - _HP_EPS:
            target.hp = float(tspec.hp)
            u.assign(Order(u.id, "idle"))

    def state(self):
        """Serializable persistent state (none required; returns an empty dict)."""
        return {}
