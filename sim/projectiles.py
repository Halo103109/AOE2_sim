"""Optional moving missiles. Geometry is resolved in referee time, never in a policy."""
from __future__ import annotations

from dataclasses import dataclass, replace
from math import ceil, hypot

from . import combat
from .deviation import miss_point
from .flight_index import SweepIndex
from .flight_math import first_hit, lead
from .model import Point, Shot
from .rules import Spec, number


@dataclass(frozen=True, slots=True)
class Weapon:
    mode: str = 'line'
    radius: float = 0.0
    spread: float = 0.25
    incidental: float = 1.0
    extension: float = 0.0
    lead: bool = False
    lead_tech: str = ''
    accuracy_tech: str = ''

    def leads(self, techs):
        return self.lead or bool(self.lead_tech and self.lead_tech in techs)

    @classmethod
    def parse(cls, row):
        if not isinstance(row, dict) or set(row) - cls.__dataclass_fields__.keys():
            raise ValueError('invalid projectile weapon fields')
        cfg = cls(**row)
        if cfg.mode not in ('line', 'ground', 'pierce'):
            raise ValueError('projectile mode must be line, ground or pierce')
        for key in ('radius', 'spread', 'incidental', 'extension'):
            number(getattr(cfg, key))
        if cfg.spread == 0 or cfg.incidental > 1:
            raise ValueError('positive spread and incidental scale in [0, 1] required')
        if cfg.mode == 'ground' and cfg.extension:
            raise ValueError('a ground weapon cannot fly past its aim')
        for key in ('lead_tech', 'accuracy_tech'):
            if key in row and (type(row[key]) is not str or not row[key].strip()):
                raise ValueError(f'non-empty tech name required for {key}')
        if type(cfg.lead) is not bool or (cfg.lead and cfg.lead_tech):
            raise ValueError('choose a boolean lead or a lead_tech condition')
        return cfg


def _along(a, b, part):
    if part >= 1:
        return b
    if part <= 0:
        return a
    return (a[0] + part * (b[0] - a[0]), a[1] + part * (b[1] - a[1]))


@dataclass(frozen=True, slots=True)
class Flight(Shot):
    """Immutable launch record. Duration is in ticks and may have a fractional last tick."""
    start: int
    ordinal: int
    origin: Point
    duration: float
    attacker: Spec
    struck: tuple[int, ...] = ()

    @property
    def key(self):
        return f'{self.source}:{self.ordinal}'

    def at(self, tick):
        return _along(self.origin, self.aim, (tick - self.start) / self.duration)


class Projectiles:
    """Per-world configuration and scratch space used only within a single step."""

    def __init__(self, settings):
        if set(settings) - {'weapons', 'default'}:
            raise ValueError('unknown projectiles setting')
        rows = settings.get('weapons', {})
        if not isinstance(rows, dict) or any(type(k) is not str or not k for k in rows):
            raise ValueError('projectiles.weapons must map unit names to settings')
        self.weapons = {k: Weapon.parse(v) for k, v in rows.items()}
        default = settings.get('default', {})
        self.default = None if default is None else Weapon.parse(default)
        self.clear()
        self.impacts = []

    def weapon(self, kind):
        return self.weapons.get(kind, self.default)

    def bind(self, w):
        if set(self.weapons) - w.rules.types.keys():
            raise ValueError('unknown projectile weapon')
        for cfg in (*self.weapons.values(), self.default):
            if cfg is not None:
                for name in (cfg.lead_tech, cfg.accuracy_tech):
                    if name and name not in w.rules.techs:
                        raise ValueError(f'unknown projectile technology {name!r}')
        if w.battlefield:
            for kind in w.battlefield.weapons:
                cfg = self.weapon(kind)
                if cfg and cfg.mode == 'pierce':
                    raise ValueError('piercing and area damage on one weapon are not supported')

    def state(self):
        # All persistent in-flight state is in World.shots.
        return {}

    def clear(self):
        self.before = {}
        self._seen = self._index = None

    def begin(self, w):
        self.impacts.clear()
        self.before = {key: u.pos for key, u in w.units.items() if not u.inside}

    def _aim(self, w, u, target, spec, cfg):
        # The order was accepted at the previous observation. If sight was lost during
        # the move we can only fire at the last seen position, without leading it.
        old = self.before.get(target.id)
        if self._seen is None:
            self._seen = w._visibility()
        if target.inside or not self._seen(u.owner, target.pos):
            return old
        at = target.pos
        if (old is None or old == at or target.id not in w.players[u.owner].visible
                or not cfg.leads(w.players[u.owner].techs)):
            return at
        velocity = (at[0] - old[0]) * w.hz, (at[1] - old[1]) * w.hz
        horizon = hypot(w.grid.width, w.grid.height) / spec.projectile
        return lead(u.pos, at, velocity, spec.projectile, horizon) or at

    def launch(self, w, u, target, spec, them, shots, cfg, mark=None):
        at = self._aim(w, u, target, spec, cfg)
        if at is None:
            return False
        kernel = combat.settlement()
        nominal = (kernel.nominal(w, w.battlefield or None, u, target, spec, them)
                   if kernel is not None else None)
        if nominal is None:
            nominal = combat.damage(spec, them)
            if w.battlefield:
                nominal = w.battlefield.adjust(w, u, target, nominal)
        accuracy = 1 if cfg.accuracy_tech in w.players[u.owner].techs else spec.accuracy
        last_due = w.tick
        extra = mark.fields if mark else {}
        for _ in range(shots):
            u.shot_no += 1
            accurate = accuracy == 1 or w.rng(f'shot:{u.id}').random() < accuracy
            aim = at
            if not accurate:
                rng = w.rng(f'scatter:{u.id}')
                stray = miss_point if kernel is None else kernel.miss_point
                aim = stray(u.pos, at, spread=cfg.spread, angle=rng.random(),
                            radial=rng.random(), facing=w.players[u.owner].slot.facing or 1)
            dx, dy = aim[0] - u.x, aim[1] - u.y
            length = hypot(dx, dy)
            if cfg.extension and length:
                aim = aim[0] + cfg.extension * dx / length, aim[1] + cfg.extension * dy / length
                length += cfg.extension
            duration = max(1e-12, length * w.hz / spec.projectile)
            due = w.tick + max(1, ceil(duration - 1e-10))
            flight = Flight(due, u.id, u.owner, u.kind, target.id, nominal, aim, cfg.radius,
                            w.tick, u.shot_no, u.pos, duration, spec)
            w.shots.append(mark.shot(flight, spec) if mark else flight)
            last_due = max(last_due, due)
            w.event('launch', u.id, missile=flight.key, owner=u.owner, target=target.id,
                    origin=u.pos, mode=cfg.mode, accuracy=accuracy, accurate=accurate,
                    intended=at, aim=aim, impact=due, duration=duration, **extra)
        # Maintain one fire event per volley. Its nominal expiry is the last missile's.
        w.event('fire', u.id, target=target.id, shots=shots, impact=last_due, aim=at,
                flight_ticks=last_due-w.tick, **extra)
        return True

    def _candidates(self, w, a, b, shot):
        if self._index is None:
            def rows():
                for u in w.units.values():
                    if not u.inside and u.hp > 0:
                        s = w.spec(u)
                        extent = s.footprint / 2 if s.footprint else s.radius
                        yield u.id, self.before.get(u.id, u.pos), u.pos, extent

            self._index = SweepIndex(rows())
        return self._index.query(a, b, shot.radius)

    def _contacts(self, w, shot, cfg, part):
        """All contacts in this tick, in sub-tick order with stable ties."""
        a, b = shot.at(w.tick - 1), shot.at(w.tick)
        ground = cfg.mode == 'ground'
        if ground:
            # No interception along an arc. Only the point of impact can be hit.
            if shot.due > w.tick:
                return []
            a = b = shot.aim
        hits = []
        for uid in self._candidates(w, a, b, shot):
            if uid == shot.source or uid in shot.struck:
                continue
            if uid != shot.target and cfg.incidental == 0:
                continue
            target = w.units[uid]
            spec = w.spec(target)
            if w.allied(shot.owner, target.owner) or not combat.can_target(shot.attacker, spec):
                continue
            old = self.before.get(uid, target.pos)
            end = _along(old, target.pos, part)
            radius = shot.radius + (0 if spec.footprint else spec.radius)
            hit = first_hit(a, b, end if ground else old, end,
                            radius=radius, half_side=spec.footprint / 2)
            if hit is not None:
                moment = part if ground else hit * part
                hits.append((moment, uid != shot.target, uid, _along(a, b, hit)))
        hits.sort()
        return hits

    def _impact(self, w, shot, cfg, point, part, uid, due):
        """Collect damage proposals, including splash. Only combat.resolve changes HP."""
        amount = 0.0
        if uid == shot.target:
            amount = shot.damage
        elif uid is not None:
            victim = w.units[uid]
            amount = combat.damage(shot.attacker, w.spec(victim))
            if w.battlefield:
                amount = w.battlefield.adjust_at(w, shot.origin, self._position(victim, part), amount)
            amount = round(amount * cfg.incidental, 9)
        hit = Shot(w.tick, shot.source, shot.owner, shot.kind, uid or shot.target,
                   amount, point, -1)
        if uid is not None:
            due[uid].append((hit, False, combat.marks(shot)))
        extras = ()
        weapon = w.battlefield.weapons.get(shot.kind) if w.battlefield else None
        if weapon:
            extras = w.battlefield.splash(w, hit, attacker=shot.attacker,
                                           position=lambda unit: self._position(unit, part))
            for other in extras:
                due[other.target].append((other, True, combat.marks(shot)))
        result = 'hit' if uid == shot.target else 'indirect' if uid or extras else 'miss'
        if weapon:
            w.battlefield.arrived(shot, amount, result, len(self.impacts))
        self.impacts.append(dict(point=point, owner=shot.owner, result=result,
                                 radius=weapon.radius if weapon else 0))
        w.event('impact', shot.source, missile=shot.key, owner=shot.owner, target=uid,
                intended=shot.target, mode=cfg.mode, point=point, fraction=part, result=result,
                radius=weapon.radius if weapon else 0, damage=amount,
                splash=tuple((other.target, other.damage) for other in extras), **combat.marks(shot))

    def _position(self, unit, part):
        return _along(self.before.get(unit.id, unit.pos), unit.pos, part)

    def advance(self, w, shot, due, pending):
        if shot.start >= w.tick:
            pending.append(shot)
            return
        cfg = self.weapon(shot.kind)
        part = min(1.0, shot.duration - (w.tick - 1 - shot.start))
        struck = shot.struck
        for moment, _, uid, point in self._contacts(w, shot, cfg, part):
            self._impact(w, shot, cfg, point, moment, uid, due)
            struck += (uid,)
            if cfg.mode != 'pierce':
                break
        else:
            if w.tick < shot.due:
                pending.append(replace(shot, struck=struck) if struck != shot.struck else shot)
                return
            if not struck:
                self._impact(w, shot, cfg, shot.aim, part, None, due)
        if cfg.mode == 'pierce':
            # A hit is not the end of a piercing shot. Close even a sparse trace explicitly.
            w.event('flight_end', shot.source, owner=shot.owner, missile=shot.key,
                    contacts=len(struck), **combat.marks(shot))
        if shot.target not in struck:
            w.event('miss', shot.source, target=shot.target, missile=shot.key, **combat.marks(shot))
