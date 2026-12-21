"""Optional volley size: base shots plus garrison arrows, configured per building.

A configurable approximation, not a game formula. Nothing here is calibrated:
``every``, ``max_extra``, weights and the anonymous weight are supplied by the
experiment. Unconfigured kinds keep the old rule ``spec.shots + capacity_used // 2``.

Occupants are counted from ``u.capacity_used`` (all occupants) and the living
units with ``inside == u.id`` (real occupants). The difference is the scenario's
anonymous garrison (``World.spawn(garrison=...)``), so nobody is counted twice;
an occupant still listed at hp <= 0 is neither anonymous nor counted. Pure reads: no world mutation, no state across ticks.
"""
from __future__ import annotations

_TOP = frozenset(("weapons",))
_KEYS = frozenset(("base", "every", "max_extra", "weights", "anonymous"))


def _int(value, name, minimum):
    if type(value) is not int or value < minimum:
        raise ValueError(f"{name} must be an int >= {minimum}, got {value!r}")
    return value


def _name(value, what):
    if not isinstance(value, str) or not value:
        raise ValueError(f"{what} must be a non-empty string, got {value!r}")
    return value


class Volleys:
    def __init__(self, settings):
        if not isinstance(settings, dict) or "weapons" not in settings:
            raise ValueError("volley settings must be a dict with 'weapons'")
        if set(settings) - _TOP:
            raise ValueError(f"unknown volley keys: {sorted(set(settings) - _TOP)}")
        weapons = settings["weapons"]
        if not isinstance(weapons, dict):
            raise ValueError("weapons must be a dict")
        self.weapons = {}
        for kind, cfg in weapons.items():
            _name(kind, "building name")
            if not isinstance(cfg, dict):
                raise ValueError(f"weapon {kind!r} must be a dict")
            if set(cfg) - _KEYS:
                raise ValueError(f"unknown fields in {kind!r}: {sorted(set(cfg) - _KEYS)}")
            for key in ("every", "max_extra"):
                if key not in cfg:
                    raise ValueError(f"weapon {kind!r} requires {key!r}")
            weights = cfg.get("weights")
            if weights is not None:
                if not isinstance(weights, dict):
                    raise ValueError(f"{kind}.weights must be a dict")
                weights = {_name(k, f"{kind}.weights key"): _int(v, f"{kind}.weights[{k}]", 0)
                           for k, v in weights.items()}
            base = cfg.get("base")
            self.weapons[kind] = (
                None if base is None else _int(base, f"{kind}.base", 0),
                _int(cfg["every"], f"{kind}.every", 1),
                _int(cfg["max_extra"], f"{kind}.max_extra", 0),
                weights,
                _int(cfg.get("anonymous", 1), f"{kind}.anonymous", 0),
            )

    def bind(self, w):
        """Check every configured building and garrison kind exists in the world's rules."""
        known = set(w.rules.types)
        for p in getattr(w, "players", {}).values():
            known.update(getattr(p, "types", ()))
        for kind, (_, _, _, weights, _) in self.weapons.items():
            for name in (kind, *(weights or ())):
                if name not in known:
                    raise ValueError(f"unknown unit type in volley config: {name!r}")
        return self

    def count(self, w, u, spec) -> int:
        cfg = self.weapons.get(u.kind)
        if cfg is None:
            return spec.shots + u.capacity_used // 2
        base, every, max_extra, weights, anonymous = cfg
        # A real occupant not yet removed at hp <= 0 is neither anonymous nor counted.
        occupants = [v for v in w.units.values() if v.inside == u.id]
        total = max(0, u.capacity_used - len(occupants)) * anonymous
        total += sum(1 if weights is None else weights.get(v.kind, 0)
                     for v in occupants if v.hp > 0)
        return (spec.shots if base is None else base) + min(max_extra, total // every)

    def state(self):
        return {}
