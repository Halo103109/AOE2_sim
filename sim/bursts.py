"""Optional multi-segment attacks: one reload releases several timed segments.

Every number is supplied by the experiment, together with the ``source`` it came
from. Nothing is looked up by unit name and nothing here is calibrated. A kind that
is not listed keeps the old single release. See ``sim/bursts.md``.

A released attack is one burst. Its first segment leaves with the ordinary release
(after windup, range and reload checks). Segment i leaves at
``release tick + ceil(at_i * hz)``, always counted from the release, so rounding never
accumulates. The reload starts once per burst and never ends before the last segment
is due, whatever orders are given meanwhile.
"""
from __future__ import annotations

from dataclasses import dataclass, fields, replace
from fractions import Fraction
from math import ceil, isfinite

from . import combat
from .battlefield import FieldShot
from .projectiles import Flight

SCHEMA = "sim.bursts.v1"
INTERRUPTS = ("cancel", "commit")
_WEAPON = frozenset(("source", "interrupt", "segments", "stream"))
_SEGMENT = frozenset(("at", "shots", "attack"))
_STREAM = frozenset(("every", "count", "shots", "attack"))


def _fields(row, name, expected):
    if not isinstance(row, dict):
        raise ValueError(f"{name} must be a JSON object")
    if set(row) != expected:
        raise ValueError(f"{name} requires exactly {sorted(expected)}, got {sorted(map(str, row))}")


def _count(value, name):
    if type(value) is not int or value < 1:
        raise ValueError(f"{name} must be an int >= 1, got {value!r}")
    return value


def _seconds(value, name):
    if type(value) not in (int, float) or not isfinite(value) or value < 0:
        raise ValueError(f"{name} must be finite seconds >= 0, got {value!r}")
    return Fraction(str(value))


def _attack(value, name):
    """None stands for the weapon's own profile at the moment the segment leaves."""
    if value == "rule":
        return None
    if type(value) not in (int, float) or not isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be 'rule' or a finite attack > 0, got {value!r}")
    return value


@dataclass(frozen=True, slots=True)
class Segment:
    at: Fraction                # exact seconds after the release
    shots: int                  # released together, in the same tick
    attack: int | float | None

    def spec(self, spec):
        """A fixed attack replaces the attack value and drops bonuses. Armour still applies."""
        return spec if self.attack is None else replace(spec, attack=self.attack, bonus=())


@dataclass(frozen=True, slots=True)
class BurstWeapon:
    source: str
    interrupt: str
    segments: tuple[Segment, ...]

    @classmethod
    def parse(cls, kind, row):
        if not isinstance(row, dict) or set(row) - _WEAPON:
            raise ValueError(f"invalid burst weapon fields for {kind!r}")
        source, interrupt = row.get("source"), row.get("interrupt")
        if not isinstance(source, str) or not source.strip():
            raise ValueError(f"{kind}.source must say where the numbers come from")
        if interrupt not in INTERRUPTS:
            raise ValueError(f"{kind}.interrupt must be one of {INTERRUPTS}, got {interrupt!r}")
        if ("segments" in row) == ("stream" in row):
            raise ValueError(f"{kind} requires either segments or stream")
        if "stream" in row:
            cfg, name = row["stream"], f"{kind}.stream"
            _fields(cfg, name, _STREAM)
            every, count = _seconds(cfg["every"], f"{name}.every"), _count(cfg["count"], f"{name}.count")
            if not every or count < 2:
                raise ValueError(f"{name} requires every > 0 and count >= 2")
            shots, attack = _count(cfg["shots"], f"{name}.shots"), _attack(cfg["attack"], f"{name}.attack")
            return cls(source, interrupt, tuple(Segment(i*every, shots, attack) for i in range(count)))
        rows = row["segments"]
        if not isinstance(rows, list) or not rows:
            raise ValueError(f"{kind}.segments must be a non-empty list")
        segments = []
        for i, cfg in enumerate(rows):
            name = f"{kind}.segments[{i}]"
            _fields(cfg, name, _SEGMENT)
            segments.append(Segment(_seconds(cfg["at"], f"{name}.at"), _count(cfg["shots"], f"{name}.shots"),
                                    _attack(cfg["attack"], f"{name}.attack")))
        times = [s.at for s in segments]
        if times[0] or any(a >= b for a, b in zip(times, times[1:])):
            raise ValueError(f"{kind}.segments must start at 0 and strictly increase; use shots for a salvo")
        return cls(source, interrupt, tuple(segments))

    @property
    def total(self):
        return sum(s.shots for s in self.segments)

    def due(self, index, start, hz):
        return start + ceil(self.segments[index].at * hz)


@dataclass(slots=True)
class Burst:
    """An unfinished burst. ``number`` is its first shot's ordinal, unique per attacker."""
    number: int
    kind: str       # configured weapon at release; an upgrade does not change the plan
    target: int
    start: int
    next: int = 1
    forfeited: int = 0


@dataclass(frozen=True, slots=True)
class BurstShot(FieldShot):
    burst: int
    segment: int


@dataclass(frozen=True, slots=True)
class BurstFlight(Flight):
    burst: int = 0
    segment: int = 0


@dataclass(frozen=True, slots=True)
class Mark:
    """Names the segment that a shot belongs to, on the shot and on its events."""
    burst: int
    segment: int

    @property
    def fields(self):
        return dict(burst=self.burst, segment=self.segment)

    def shot(self, shot, spec):
        row = {f.name: getattr(shot, f.name) for f in fields(shot)}
        if isinstance(shot, Flight):
            return BurstFlight(**row, **self.fields)
        return BurstShot(**{**row, "attacker": spec}, **self.fields)


class Bursts:
    def __init__(self, settings):
        if set(settings) != {"schema", "weapons"} or settings["schema"] != SCHEMA:
            raise ValueError(f"burst settings require schema {SCHEMA!r} and weapons")
        rows = settings["weapons"]
        if not isinstance(rows, dict) or any(type(k) is not str or not k for k in rows):
            raise ValueError("bursts.weapons must map unit names to settings")
        self.weapons = {kind: BurstWeapon.parse(kind, row) for kind, row in rows.items()}
        self.active = {}    # attacker id -> Burst, in release order
        self._lost = {}     # scratch within one step, empty between ticks

    def bind(self, w):
        volley = w.systems.volley
        for kind, weapon in self.weapons.items():
            if kind not in w.rules.types:
                raise ValueError(f"unknown unit type in burst config: {kind!r}")
            if volley and kind in volley.weapons:
                raise ValueError(f"{kind!r} has both burst and volley settings; which one counts shots?")
            for spec in (w.rules.types[kind], *(p.types[kind] for p in w.players.values() if kind in p.types)):
                if not spec.attack:
                    raise ValueError(f"burst weapon {kind!r} has no attack")
                if spec.attacks and any(s.attack is not None for s in weapon.segments):
                    raise ValueError(f"{kind!r} uses paired attack classes; its segments must use 'rule'")
                if weapon.segments[-1].at >= Fraction(str(spec.reload)):
                    raise ValueError(f"the last segment of {kind!r} must precede its reload")

    # ----- one step: begin/observe, plan and movement, release -------------------------
    @staticmethod
    def _over(w, u, target):
        """Conditions that end a burst under either policy. Released shots are not touched."""
        if w.players[u.owner].defeated:
            return "defeated"
        if u.inside:
            return "inside"
        if target is None or target.inside or target.hp <= 0:
            return "target_gone"
        return "allied" if w.allied(u.owner, target.owner) else ""

    @staticmethod
    def _unable(w, u, target):
        """Same common observation, before movement, that admits an ordinary release."""
        if target.id not in w.players[u.owner].visible:
            return "sight"
        spec = w.spec(u)
        if not combat.armed(u, spec):
            return "unarmed"
        return "" if combat.can_fire(u, target, spec, w.spec(target)) else "range"

    def observe(self, w):
        self._lost = {}
        for uid, burst in list(self.active.items()):
            u, target = w.units[uid], w.units.get(burst.target)
            reason = self._over(w, u, target)
            lost = "" if reason else self._unable(w, u, target)
            if not reason and self.weapons[burst.kind].interrupt == "cancel":
                reason = lost
            if reason:
                self._end(w, uid, reason)
            else:
                self._lost[uid] = lost

    def release(self, w):
        """Send the segments due now, after movement and before new releases."""
        lost, self._lost = self._lost, {}
        for uid, burst in list(self.active.items()):
            u, target = w.units[uid], w.units.get(burst.target)
            weapon = self.weapons[burst.kind]
            reason = self._over(w, u, target)
            if not reason and weapon.interrupt == "cancel" and u.aiming != burst.target:
                reason = "target"
            if reason:
                self._end(w, uid, reason)
                continue
            while burst.next < len(weapon.segments) and weapon.due(burst.next, burst.start, w.hz) <= w.tick:
                index, why = burst.next, lost.get(uid, "")
                burst.next += 1
                if not why and not self._send(w, u, target, weapon, index, burst.number):
                    why = "sight"
                if why:
                    burst.forfeited += 1
                    w.event("burst_skip", uid, target=target.id, burst=burst.number, segment=index,
                            shots=weapon.segments[index].shots, reason=why)
                elif w.systems.incoming and w.spec(u).projectile:
                    w.systems.incoming.launch(w, u, target)
            if burst.next == len(weapon.segments):
                self._end(w, uid, "complete")

    def begin(self, w, u, target, spec, them):
        """First segment of a new burst, called once the ordinary release was admitted."""
        if u.id in self.active:
            raise AssertionError("a burst cannot overlap the previous one")
        weapon, number = self.weapons[u.kind], u.shot_no + 1
        if not self._send(w, u, target, weapon, 0, number, spec, them):
            return False
        count = len(weapon.segments)
        self.active[u.id] = Burst(number, u.kind, target.id, w.tick)
        w.event("burst", u.id, target=target.id, burst=number, weapon=u.kind, interrupt=weapon.interrupt,
                due=tuple(weapon.due(i, w.tick, w.hz) for i in range(count)),
                shots=tuple(s.shots for s in weapon.segments))
        if count == 1:
            self._end(w, u.id, "complete")
        return True

    def hold(self, w, u):
        """Research or auras may shorten the reload below the plan checked by bind."""
        burst = self.active.get(u.id)
        if burst:
            last = len(self.weapons[burst.kind].segments) - 1
            u.ready = max(u.ready, self.weapons[burst.kind].due(last, burst.start, w.hz))

    @staticmethod
    def _send(w, u, target, weapon, index, number, spec=None, them=None):
        segment = weapon.segments[index]
        return combat.shoot(w, u, target, segment.spec(spec or w.spec(u)), them or w.spec(target),
                            segment.shots, Mark(number, index))

    # ----- endings ---------------------------------------------------------------------
    def _end(self, w, uid, reason):
        burst = self.active.pop(uid)
        w.event("burst_end", uid, target=burst.target, burst=burst.number, reason=reason,
                sent=burst.next-burst.forfeited, forfeited=burst.forfeited,
                cancelled=len(self.weapons[burst.kind].segments)-burst.next)

    def replaced(self, w, u, before):
        """An accepted order that really changes the unit's order, even for one instant."""
        burst = self.active.get(u.id)
        if burst and u.order != before and self.weapons[burst.kind].interrupt == "cancel":
            self._end(w, u.id, "order")

    def remove(self, w, uid):
        """A unit left the world. No plan may outlive its attacker or its target."""
        if uid in self.active:
            self._end(w, uid, "attacker_gone")
        for attacker in [k for k, burst in self.active.items() if burst.target == uid]:
            self._end(w, attacker, "target_gone")

    def upgraded(self, w, tech, changed):
        """Finished research changed the definition of these units, perhaps in mid-burst.

        A 'rule' segment reads the new definition when it leaves. A fixed attack cannot
        express paired attack classes, so a plan that still holds one ends here instead of
        dealing damage that nobody declared. ``bind`` refuses the same pairing at the start.
        """
        for uid in changed:
            burst = self.active.get(uid)
            if burst is None:
                continue
            u, rest = w.units[uid], self.weapons[burst.kind].segments[burst.next:]
            w.event("burst_upgrade", uid, target=burst.target, burst=burst.number, item=tech,
                    weapon=burst.kind, kind_name=u.kind, next=burst.next)
            # Not w.spec: with auras that is still this step's snapshot of the old definition.
            if w.players[u.owner].types[u.kind].attacks and any(s.attack is not None for s in rest):
                self._end(w, uid, "paired_attacks")

    def close(self, w):
        """After this tick's settlement: end the plans that can never send again.

        A seat that is out never fires again, even where its units stay on the map. A
        decided match never steps again. A timeout decides nothing: the plans of seats
        still in the match stay open, as the cut left them.
        """
        decided = w.outcome is not None and w.outcome["status"] != "timeout"
        for uid in list(self.active):
            if w.players[w.units[uid].owner].defeated:
                self._end(w, uid, "defeated")
            elif decided:
                self._end(w, uid, "match_ended")

    def state(self):
        return dict(active=[[uid, b.number, b.kind, b.target, b.start, b.next, b.forfeited]
                            for uid, b in self.active.items()])
