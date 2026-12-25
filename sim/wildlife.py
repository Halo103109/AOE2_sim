"""Opt-in map animals of several species: herds, prey, defensive animals and predators.

Extends ``sim.livestock``. Animals with food stay ordinary harvest sites, so
``sim.harvest`` remains the only food ledger. Predators carry no food and are
no sites. Every number comes from the supplied profile. A value that is null
is unknown and refuses to load; nothing here fills in a number of its own.

The behavior is a bounded approximation, listed in ``sim/wildlife.md``. It is
not a claim about the original game's rules.
"""
from __future__ import annotations

from collections import Counter, defaultdict, deque
from copy import deepcopy
from dataclasses import dataclass
import json
from math import cos, dist, floor, hypot, pi, sin
from pathlib import Path
from random import Random

from .livestock import Livestock
from .map import CARDINAL
from .model import WILDLIFE_VIEWS
from .rules import Rules, digest, integer, number

SCHEMA = "sim.wildlife.v1"
BUNDLED = Path(__file__).with_name("wildlife.json")
PROVENANCE = ("illustrative", "converted")
_HEX = frozenset("0123456789abcdef")
_FOOD = ("food", "speed")
_BODY = ("hp", "speed")
_FIGHT = ("attack", "reload", "reach", "leash")
# Behavior -> the values that must be known, and those that may be left out.
NEEDS = {
    "herd": ((*_FOOD, "capture_radius"), ()),
    "prey": ((*_FOOD, "hp", "flee_distance"), ("armor", "alarm_radius")),
    "defensive": ((*_FOOD, "hp", *_FIGHT), ("armor",)),
    "predator": ((*_BODY, *_FIGHT, "sight"), ("armor",)),
}
HUNTED = ("prey", "defensive")
MAY_BE_ZERO = ("armor", "alarm_radius")
_GROUP_KEYS = {"species", "count", "distance", "spread", "terrains"}
ATTEMPTS = 400


class UnknownParameter(ValueError):
    """The profile names a value that its source has not supplied."""


@dataclass(frozen=True, slots=True)
class Species:
    """``kind`` is the entry that supplies behavior, values and the harvest source."""
    name: str
    kind: str
    behavior: str
    food: int = 0
    hp: float = 0
    speed: float = 0
    armor: float = 0
    capture_radius: float = 0
    flee_distance: float = 0
    alarm_radius: float = 0
    attack: float = 0
    reload: float = 0
    reach: float = 0
    leash: float = 0
    sight: float = 0


@dataclass(frozen=True, slots=True)
class Hunter:
    range: float
    damage: float | None = None     # None: the attack of the unit's own rules
    reload: float | None = None


@dataclass(slots=True)
class Wild:
    """One animal. The position of an animal with food is that of its site."""
    species: str
    keeper: int = 0
    live: bool = True
    destination: tuple | None = None
    path: tuple = ()
    hp: float = 0
    home: tuple | None = None
    target: int = 0
    ready: int = 0
    rest: int = 0
    act: str = "idle"
    facing: int = 1


@dataclass(slots=True)
class Roamer(Wild):
    pos: tuple = (0., 0.)


def _keys(raw, allowed, label):
    if not isinstance(raw, dict):
        raise ValueError(f"{label} must be an object")
    if extra := set(raw) - set(allowed):
        raise ValueError(f"unknown {label} option: {sorted(map(str, extra))}")
    return raw


def _reject_constant(token):
    raise ValueError(f"invalid JSON constant in wildlife profile: {token}")


def _unique_pairs(pairs):
    data = {}
    for key, value in pairs:
        if key in data:
            raise ValueError(f"duplicate key {key!r} in wildlife profile")
        data[key] = value
    return data


def _provenance(raw):
    origin = _keys(raw, ("kind", "note", "build", "rules_sha256"), "provenance")
    kind = origin.get("kind")
    if kind not in PROVENANCE:
        raise ValueError(f"wildlife provenance must be one of {PROVENANCE}")
    for field in ("note", "build"):
        if field in origin and type(origin[field]) is not str:
            raise ValueError(f"wildlife provenance.{field} must be a string")
    if kind == "converted":
        sha = origin.get("rules_sha256")
        if type(sha) is not str or len(sha) != 64 or any(c not in _HEX for c in sha):
            raise ValueError("converted wildlife requires a 64-character lowercase hex rules_sha256 (规则指纹无效)")
    elif "rules_sha256" in origin:
        raise ValueError("illustrative wildlife cannot declare rules_sha256")
    return origin


def verify_rules(provenance, rules):
    """Verify that converted wildlife provenance is bound to ``rules``."""
    origin = _provenance(provenance)
    if origin["kind"] != "converted":
        return origin
    if not isinstance(rules, Rules):
        raise TypeError("expected Rules to verify converted wildlife")
    if origin["rules_sha256"] != rules.fingerprint:
        raise ValueError(
            f"converted wildlife rules_sha256 {origin['rules_sha256']} does not match "
            f"selected rules fingerprint {rules.fingerprint} (规则指纹不符)"
        )
    return origin


def parse(config):
    """Return ``(species, hunters)``. Reports every unknown value at once."""
    _keys(config, ("schema", "label", "provenance", "species", "hunters"), "wildlife")
    if config.get("schema") != SCHEMA:
        raise ValueError(f"expected {SCHEMA}")
    if not isinstance(config.get("label"), str) or not config["label"]:
        raise ValueError("wildlife requires a label")
    _provenance(config.get("provenance"))
    raw = config.get("species")
    if not isinstance(raw, dict) or not raw:
        raise ValueError("wildlife requires at least one species")
    species, unknown = {}, []
    for name, row in raw.items():
        if not isinstance(name, str) or not name or not isinstance(row, dict):
            raise ValueError("malformed species")
        kind = name
        if "as" in row:
            kind = _keys(row, ("as",), f"species {name}")["as"]
            row = raw.get(kind)
            if not isinstance(row, dict) or "as" in row:
                raise ValueError(f"species {name} must stand in for a complete species")
        behavior = row.get("behavior")
        if behavior not in NEEDS:
            raise ValueError(f"species {kind} needs a behavior from {tuple(NEEDS)}")
        required, optional = NEEDS[behavior]
        _keys(row, ("behavior", *required, *optional), f"species {kind}")
        missing = [key for key in (*required, *row) if row.get(key) is None]
        if missing:
            if kind == name:
                unknown += [f"{kind}.{key}" for key in dict.fromkeys(missing)]
            continue
        values = {}
        for key in (*required, *optional):
            if key not in row:
                continue
            values[key] = integer(row[key], 1) if key == "food" else number(row[key])
            if values[key] <= 0 and key not in MAY_BE_ZERO:
                raise ValueError(f"species {kind}.{key} must be positive")
        species[name] = Species(name, kind, behavior, **values)
    hunters = {}
    for name, row in _keys(config.get("hunters", {}), config.get("hunters", {}), "hunters").items():
        _keys(row, ("range", "damage", "reload"), f"hunter {name}")
        if row.get("range") is None or any(v is None for v in row.values()):
            unknown += [f"hunters.{name}.{key}" for key in ("range", "damage", "reload")
                        if key == "range" and row.get(key) is None or key in row and row[key] is None]
            continue
        values = {key: number(v) for key, v in row.items()}
        if any(v <= 0 for v in values.values()):
            raise ValueError(f"hunter {name} needs positive values")
        hunters[name] = Hunter(**values)
    if unknown:
        raise UnknownParameter("野生动物参数未知，需要由转换资料提供：" + "、".join(dict.fromkeys(unknown)))
    return species, hunters


class Wildlife(Livestock):
    def __init__(self, config):
        self.species, self.hunters = parse(config)
        self.provenance = deepcopy(config["provenance"])
        self.label = config["label"]
        self.config = digest(config)     # part of the world checksum: other numbers, other world
        self.animals = {}       # site id -> Wild, including carcasses
        self.predators = {}     # own number -> Roamer, living ones only
        self.clocks = {}        # hunting unit -> tick of its next strike
        self.unplaced = []
        self.tally = Counter()
        self._next = 1

    # ----- hooks shared with sim.livestock --------------------------------------------
    def verify_rules(self, rules):
        return verify_rules(self.provenance, rules)

    def bind(self, w):
        self.verify_rules(w.rules)
        if w.harvest is None:
            raise ValueError("wildlife requires harvest")
        if missing := sorted(set(self.hunters) - set(w.rules.types)):
            raise ValueError(f"wildlife hunters are not in the rules: {missing}")
        for field, source in w.harvest.farm_sources.items():
            if self.tracks(source):
                raise ValueError(f"farm {field!r} cannot use wildlife source {source!r}")
        for sp in self.species.values():
            if sp.behavior == "predator":
                continue
            w.harvest.check(sp.kind, "food", "land")
            source = w.harvest.sources[sp.kind]
            if source.decay_start == "on_register":
                raise ValueError(f"a living {sp.kind} cannot decay from the start")
            if source.growth is not None:
                raise ValueError(f"wildlife source {sp.kind!r} cannot use regrowing supply")
            if sp.behavior not in HUNTED:
                continue
            workers = source.gatherers or tuple(
                k for k, t in w.rules.types.items() if "food" in t.gathers and t.medium == "land")
            if not workers:
                raise ValueError(f"{sp.kind} has no eligible land food gatherers")
            if missing := sorted(set(workers) - set(self.hunters)):
                raise ValueError(f"{sp.kind} must be killed first, but these workers cannot hunt: {missing}")
            longest = max(self.hunters[k].range for k in workers)
            if sp.behavior == "defensive" and sp.leash <= longest:
                raise ValueError(f"{sp.kind}.leash must exceed the hunting range {longest}")

    def tracks(self, source):
        return isinstance(source, str) and source in self.species

    def check(self, kind, medium, farm, blocks, *, source=None, amount=None):
        super().check(kind, medium, farm, blocks, source=source, amount=amount)
        if source is None:
            return
        sp = self.species[source]
        if sp.behavior == "predator":
            raise ValueError(f"predator {source!r} carries no food and cannot be a resource site")
        if sp.name != sp.kind:
            raise ValueError(
                f"wildlife alias {source!r} cannot be registered as a harvest source; "
                f"use {sp.kind!r} or Wildlife.add()"
            )
        if amount is not None and amount != sp.food:
            raise ValueError(f"wildlife {source!r} site requires {sp.food} food, got {amount}")

    def register(self, uid, source, pos=None):
        if pos is None:
            raise ValueError(f"wildlife site {uid} requires a home position")
        if uid in self.animals:
            raise ValueError(f"wildlife site {uid} is already registered")
        sp = self.species[source]
        if sp.behavior == "predator":
            raise ValueError(f"predator {source!r} cannot be registered as a resource site")
        if sp.name != sp.kind:
            raise ValueError(f"wildlife alias {source!r} cannot be registered as a harvest source")
        self.animals[uid] = Wild(source, hp=sp.hp, home=tuple(pos))
        self.tally[f"{source}/placed"] += 1

    def reach(self, uid):
        sp = self.species[self.animals[uid].species]
        return sp.capture_radius if sp.behavior == "herd" else None

    def pace(self, uid):
        return self.species[self.animals[uid].species].speed

    def holds(self, uid):
        a = self.animals.get(uid)
        return a is not None and a.live and self.species[a.species].behavior in HUNTED

    def work(self, w, unit, uid):
        """A hunter stays at a living animal. Harvest yields nothing before the kill."""
        if self.holds(uid):
            return True
        ready = super().work(w, unit, uid)
        a = self.animals.get(uid)
        if a is not None and not a.live:
            a.act = "carcass"
        return ready

    def ready_in(self, w, unit):
        return max(0, self.clocks.get(unit.id, 0) - w.tick) if self.holds(unit.order.target) else 0

    def view(self, cls):
        return WILDLIFE_VIEWS[cls]

    # ----- population -----------------------------------------------------------------
    def add(self, w, name, pos):
        """Place one animal and return its site id, or 0 for a predator."""
        if name not in self.species:
            raise ValueError(f"unknown wildlife species {name!r}")
        sp, pos = self.species[name], tuple(pos)
        if sp.behavior == "predator":
            if not w.grid.contains(pos) or not w.grid.allows(pos, "land"):
                raise ValueError("animal on invalid terrain")
            self.predators[self._next] = Roamer(name, hp=sp.hp, home=pos, pos=pos)
            self._next += 1
            self.tally[f"{name}/placed"] += 1
            w._dirty = True
            return 0
        uid = w.resource("food", pos, sp.food, source=sp.kind)
        if name != sp.kind:
            self.animals[uid].species = name
            self.tally[f"{sp.kind}/placed"] -= 1
            if not self.tally[f"{sp.kind}/placed"]:
                del self.tally[f"{sp.kind}/placed"]
            self.tally[f"{name}/placed"] += 1
        return uid

    # ----- observation ----------------------------------------------------------------
    def _seen(self, w, owner, pos):
        """The same rule as World._visibility. Predators are no sites, so the World skips them."""
        eyes = w.systems.vision(w, owner)
        return any(u.owner in eyes and not u.inside
                   and hypot(u.x-pos[0], u.y-pos[1]) <= (2. if u.builders_needed else w.spec(u).sight)
                   for u in w.units.values())

    def row(self, handle, a, pos):
        sp = self.species[a.species]
        act = "walk" if a.act == "idle" and a.destination is not None else a.act
        return handle, a.species, sp.behavior, act, pos, a.hp, sp.hp, a.keeper

    def fields(self, w, owner):
        rows = [self.row(-i, self.animals[uid], entry[2])
                for i, (uid, entry) in enumerate(w.players[owner].resources.items(), 1)
                if uid in self.animals and entry[-1] == w.tick and entry[3] > 0]
        rows += sorted(self.row(0, a, a.pos) for a in self.predators.values()
                       if self._seen(w, owner, a.pos))
        return {"livestock": self.public(w, owner), "wildlife": tuple(rows)}

    def referee(self, w):
        """Every animal of the map, in the row format of a seat. Never for a seat."""
        return [(uid, self.row(uid, a, w.nodes[uid].pos)) for uid, a in self.animals.items()
                if w.nodes[uid].amount] + [(0, self.row(0, a, a.pos)) for a in self.predators.values()]

    # ----- one tick -------------------------------------------------------------------
    def finish(self, w):
        self.capture(w)
        for uid, a in self.animals.items():
            if a.live and not w.nodes[uid].amount:
                self._die(a)
        self.clocks = {uid: tick for uid, tick in self.clocks.items() if uid in w.units}
        self._hunt(w)
        self._defend(w)
        bites = []
        for uid, a in self.animals.items():
            if a.live:
                self._act(w, w.nodes[uid], a, bites)
        for a in self.predators.values():
            self._act(w, a, a, bites)
        self._bite(w, bites)
        self.capture(w)

    @staticmethod
    def _die(a):
        a.live, a.keeper, a.target, a.destination, a.path = False, 0, 0, None, ()
        a.hp, a.act = 0, "carcass"

    @staticmethod
    def _nearest(w, rows):
        """Closest unit. An exact tie is drawn, so that no seat number decides it."""
        best = min(d for d, _ in rows)
        tied = [u for d, u in rows if d - best < 1e-9]
        if len(tied) == 1:
            return tied[0]
        return w.rng("wildlife").choice(sorted(tied, key=lambda u: (u.owner, u.id)))

    @staticmethod
    def _exposed(w, u):
        """A unit on open land that an animal can meet."""
        spec = w.spec(u)
        return not (u.inside or u.builders_needed or spec.footprint or spec.medium != "land"
                    or w.players[u.owner].defeated)

    def _hunt(self, w):
        """Workers with a gather order strike in range. All strikes of a tick land together."""
        hits = defaultdict(list)
        for u in w.units.values():
            if (u.order.verb != "gather" or u.returning or not self.holds(u.order.target)
                    or not self._exposed(w, u)):
                continue
            hunter, node = self.hunters.get(u.kind), w.nodes[u.order.target]
            gap = dist(u.pos, node.pos)
            if (hunter is None or gap > min(hunter.range, w.spec(u).sight) + 1e-8
                    or u.cargo and u.cargo_kind != node.kind or self.clocks.get(u.id, 0) > w.tick):
                continue
            hits[node.id].append((gap, u))
        for uid, rows in hits.items():
            a, node = self.animals[uid], w.nodes[uid]
            sp = self.species[a.species]
            for _, u in rows:
                spec, hunter = w.spec(u), self.hunters[u.kind]
                power = spec.attack if hunter.damage is None else hunter.damage
                actual = min(a.hp, max(1, power - sp.armor))
                a.hp -= actual
                self.clocks[u.id] = w.tick + max(1, w.ticks(hunter.reload or spec.reload))
                self.tally[f"{a.species}/strikes"] += 1
                w.event("hunt_strike", u.id, owner=u.owner, target=uid, species=a.species,
                        pos=node.pos, damage=actual, hp=a.hp)
            if a.hp <= 0:
                self._die(a)
                self.tally[f"{a.species}/killed"] += 1
                w.event("wildlife_killed", uid, species=a.species, pos=node.pos,
                        owners=sorted({u.owner for _, u in rows}))
                continue
            foe = self._nearest(w, rows)
            if sp.behavior == "prey":
                self._flee(w, node, a, sp, foe)
            elif a.target not in w.units:
                self._chase(w, a, foe)

    def _defend(self, w):
        """Armed units near a predator use their own weapon clock against it. No order exists for it."""
        if not self.predators:
            return
        hits = defaultdict(list)
        for u in w.units.values():
            spec = w.spec(u)
            if not spec.attack or u.aiming or u.ready > w.tick or not self._exposed(w, u):
                continue
            near = [(gap, key) for key, a in self.predators.items()
                    if spec.minimum <= (gap := dist(u.pos, a.pos)) <= spec.radius + max(
                        spec.reach, self.species[a.species].reach) + 1e-8]
            if near:
                hits[min(near)[1]].append((min(near)[0], u))
        for key, rows in hits.items():
            a = self.predators[key]
            sp = self.species[a.species]
            for _, u in rows:
                spec = w.spec(u)
                actual = min(a.hp, max(1, spec.attack - sp.armor))
                a.hp -= actual
                u.ready = w.tick + max(1, w.ticks(spec.reload))
                self.tally[f"{a.species}/strikes"] += 1
                w.event("wildlife_struck", u.id, owner=u.owner, species=a.species, pos=a.pos,
                        damage=actual, hp=a.hp)
            if a.hp <= 0:
                del self.predators[key]
                self.tally[f"{a.species}/killed"] += 1
                w.event("wildlife_killed", 0, species=a.species, pos=a.pos,
                        owners=sorted({u.owner for _, u in rows}))
            elif a.target not in w.units:
                self._chase(w, a, self._nearest(w, rows))

    @staticmethod
    def _chase(w, a, foe):
        a.target, a.destination, a.path = foe.id, None, ()
        a.facing = w.players[foe.owner].slot.facing or 1

    def _flee(self, w, node, a, sp, threat):
        """Run straight away from the threat, or as close to that as open land allows."""
        side = w.players[threat.owner].slot.facing or 1
        dx, dy = node.pos[0]-threat.x, node.pos[1]-threat.y
        size = hypot(dx, dy)
        dx, dy = (dx/size, dy/size) if size > 1e-9 else (float(side), 0.)
        for part in (1, .5):
            for step in range(5):
                for sign in ((1, -1) if step else (1,)):
                    # Turning toward the seat's own forward direction first keeps mirrored maps equal.
                    turn = sign * side * step * pi / 8
                    end = (node.pos[0] + part*sp.flee_distance*(dx*cos(turn) - dy*sin(turn)),
                           node.pos[1] + part*sp.flee_distance*(dx*sin(turn) + dy*cos(turn)))
                    if (w.grid.contains(end) and w.grid.allows(end, "land")
                            and w.grid.straight(node.pos, end, "land")):
                        a.destination, a.path, a.act = end, (end,), "flee"
                        return

    def _act(self, w, body, a, bites):
        sp = self.species[a.species]
        if sp.behavior == "herd":
            if a.destination is not None:
                self._move(w, body, a)
        elif sp.behavior == "prey":
            if a.destination is None and sp.alarm_radius:
                near = [(gap, u) for u in w.units.values()
                        if (gap := dist(u.pos, body.pos)) <= sp.alarm_radius and self._exposed(w, u)]
                if near:
                    self._flee(w, body, a, sp, self._nearest(w, near))
            self._stride(w, body, a, sp)
        else:
            self._fight(w, body, a, sp, bites)

    def _fight(self, w, body, a, sp, bites):
        if body is a and not w.grid.allows(a.pos, "land"):
            # A foundation can be laid over an animal that is no site. Step aside.
            if free := w.grid.around(a.pos, 6, "land", facing=a.facing):
                a.pos, a.path = free[0], ()
        foe = w.units.get(a.target)
        if a.target and (foe is None or not self._exposed(w, foe)
                         or dist(foe.pos, a.home) > sp.leash + sp.reach):
            foe = None
            self._give_up(w, a)
        if foe is None and sp.behavior == "predator" and w.tick >= a.rest:
            near = [(gap, u) for u in w.units.values()
                    if (gap := dist(u.pos, body.pos)) <= sp.sight and self._exposed(w, u)
                    and dist(u.pos, a.home) <= sp.leash]
            if near:
                foe = self._nearest(w, near)
                self._chase(w, a, foe)
        if foe is not None:
            if dist(body.pos, foe.pos) - w.spec(foe).radius <= sp.reach + 1e-8:
                a.destination, a.path, a.act = None, (), "attack"
                if a.ready <= w.tick:
                    a.ready = w.tick + max(1, w.ticks(sp.reload))
                    bites.append((a, sp, foe.id))
                return
            a.act = "chase"
            if not a.path or dist(a.destination, foe.pos) > .5:
                a.destination = foe.pos
                if not self._plan(w, body, a):
                    self._give_up(w, a)
        if a.destination is not None and not a.path and not self._plan(w, body, a):
            a.destination = None
        self._stride(w, body, a, sp)

    def _give_up(self, w, a):
        """Forget the unit and walk home. Look for no other one for a moment."""
        a.target, a.path, a.act = 0, (), "return"
        a.destination, a.rest = a.home, w.tick + 2*w.hz

    @staticmethod
    def _plan(w, body, a):
        """Animals follow the real obstacles. They belong to no seat, so no map memory applies."""
        end = a.destination
        if not w.grid.allows(end, "land"):
            return False
        a.path = ((end,) if w.grid.straight(body.pos, end, "land")
                  else tuple(w.grid.route(body.pos, end, "land", 0, a.facing)))
        return bool(a.path)

    def _stride(self, w, body, a, sp):
        if a.path:
            self._walk(w, body, a, w.grid, sp.speed)
        if a.destination is None and a.act != "attack" or a.act == "attack" and not a.target:
            a.act = "idle"

    def _bite(self, w, bites):
        fallen = []
        for a, sp, uid in bites:
            victim = w.units[uid]
            power = max(1, sp.attack - w.spec(victim).armor)
            actual = min(victim.hp, power)
            victim.hp -= actual
            self.tally[f"{a.species}/bites"] += 1
            w.event("damage", 0, target=uid, damage=actual, weapon=a.species,
                    overkill=power-actual, hp=victim.hp)
            if actual and victim.hp <= 0:
                fallen.append((a, victim))
        for a, victim in fallen:
            self.tally[f"{a.species}/units_killed"] += 1
            w.kill(victim, 0, reason="wildlife")

    # ----- records --------------------------------------------------------------------
    def state(self):
        def common(a):
            return [a.species, a.keeper, a.live, a.destination, a.path, a.hp, a.home, a.target,
                    a.ready, a.rest, a.act, a.facing]
        return {"config": self.config, "animals": [[uid, *common(a)] for uid, a in sorted(self.animals.items())],
                "predators": [[key, a.pos, *common(a)] for key, a in sorted(self.predators.items())],
                "clocks": sorted(self.clocks.items()), "tally": sorted(self.tally.items()),
                "unplaced": list(self.unplaced), "next": self._next}

    def card(self):
        """What a page must say about these animals: where the numbers come from."""
        return dict(label=self.label, provenance=deepcopy(self.provenance), config=self.config,
                    unplaced=list(self.unplaced), species={name: sp.behavior for name, sp in self.species.items()})

    def report(self, w):
        """Counts per species for the referee, with the origin of the numbers."""
        rows = {}
        for name, sp in self.species.items():
            own = [(uid, a) for uid, a in self.animals.items() if a.species == name]
            counts = {key.rpartition("/")[2]: n for key, n in sorted(self.tally.items())
                      if key.rpartition("/")[0] == name}
            if not counts:
                continue
            alive = sum(a.live for _, a in own) + sum(a.species == name for a in self.predators.values())
            entries = [w.harvest._nodes[uid] for uid, _ in own]
            rows[name] = dict(behavior=sp.behavior, alive=alive, **counts)
            if own:
                rows[name].update(owned=sum(bool(a.keeper) for _, a in own),
                                  food_left=sum(w.nodes[uid].amount for uid, _ in own),
                                  food_collected=sum(e.collected for e in entries),
                                  food_decayed=sum(e.decayed for e in entries))
        return dict(label=self.label, provenance=deepcopy(self.provenance), config=self.config, species=rows,
                    unplaced=list(self.unplaced))

    def audit(self, w):
        try:
            self.verify_rules(w.rules)
        except (ValueError, TypeError) as exc:
            raise AssertionError(str(exc)) from exc
        seen = Counter()
        for uid, a in self.animals.items():
            sp, node = self.species.get(a.species), w.nodes.get(uid)
            if sp is None or sp.behavior == "predator":
                raise AssertionError(f"invalid wildlife species for site {uid}")
            hunted = sp.behavior in HUNTED
            entry = w.harvest._nodes.get(uid)
            if (node is None or entry is None or w.harvest.source(uid) != sp.kind
                    or entry.initial_amount != sp.food
                    or not isinstance(a.home, tuple) or len(a.home) != 2 or not w.grid.contains(a.home)
                    or a.keeper and (hunted or a.keeper not in w.players or not a.live)
                    or sp.behavior == "herd" and a.destination is not None and not a.keeper
                    or a.live and (not node.amount or not w.grid.allows(node.pos, "land"))
                    or not a.live and (a.destination is not None or a.target)
                    or hunted and a.live != (a.hp > 0)
                    or hunted and a.live and node.amount != sp.food):
                raise AssertionError(f"invalid wildlife state for site {uid}")
            seen[a.species] += 1
        for uid in w.nodes:
            src = w.harvest.source(uid)
            if self.tracks(src) and uid not in self.animals:
                raise AssertionError(f"unregistered wildlife site {uid}")
        pred = Counter()
        for a in self.predators.values():
            sp = self.species.get(a.species)
            if (sp is None or sp.behavior != "predator" or a.hp <= 0 or a.keeper
                    or not isinstance(a.home, tuple) or len(a.home) != 2 or not w.grid.contains(a.home)):
                raise AssertionError("invalid predator state")
            pred[a.species] += 1
        for name, sp in self.species.items():
            placed = self.tally.get(f"{name}/placed", 0)
            if sp.behavior == "predator":
                if pred[name] + self.tally.get(f"{name}/killed", 0) != placed:
                    raise AssertionError(f"inconsistent predator placement tally for {name}")
            elif seen[name] != placed:
                raise AssertionError(f"inconsistent wildlife placement tally for {name}")


# ----- opening books ------------------------------------------------------------------
def load(source=None):
    """A complete profile document: the bundled demonstration, a path or a dict."""
    if isinstance(source, dict):
        return deepcopy(source)
    return json.loads(
        Path(source or BUNDLED).read_text(encoding="utf8"),
        parse_constant=_reject_constant,
        object_pairs_hook=_unique_pairs,
    )


def opening(book, profile=None, *, rules=None):
    """A new opening with separate animals in place of the generic animal sites.

    ``book`` is not modified. The result has its own digest, so no result, archive or
    frozen opening can be mistaken for it.
    """
    from .harvest import default_config

    if not isinstance(book, dict):
        raise ValueError("opening book must be an object")
    profile = load(profile)
    _keys(profile, ("schema", "label", "provenance", "species", "hunters", "sources", "replaces", "groups"),
          "wildlife profile")
    systems = book.get("systems") or {}
    if "harvest" not in systems:
        raise ValueError("wildlife needs an opening with the harvest system")
    if "wildlife" in systems or "wildlife" in book:
        raise ValueError("this opening already has wildlife")
    new = deepcopy(book)
    systems = new["systems"]
    herd = systems.pop("livestock", None) or {}
    config = deepcopy({k: v for k, v in profile.items() if k not in ("sources", "replaces", "groups")})
    if rules is not None:
        verify_rules(config.get("provenance"), rules)
    for row in config.get("species", {}).values():
        if isinstance(row, dict) and row.get("behavior") == "herd":
            # A converted opening already knows these two. Never replace a value that is given.
            for key in ("speed", "capture_radius"):
                if key in row and row[key] is None and key in herd:
                    row[key] = herd[key]
    species, _ = parse(config)

    harvest = systems["harvest"] = dict(systems["harvest"] or {})
    if "sources" not in harvest:
        harvest.update({**default_config(), **harvest})
    sources = harvest["sources"] = dict(harvest["sources"])
    like = _keys(profile.get("sources", {}), species, "sources")
    for sp in species.values():
        if sp.name != sp.kind or sp.behavior == "predator" or sp.kind in sources:
            continue
        base = like.get(sp.kind)
        if base not in sources:
            raise UnknownParameter(f"野生动物 {sp.kind} 的采集参数未知：开局没有来源 {base!r}")
        sources[sp.kind] = deepcopy(sources[base])
        if sp.behavior in HUNTED:
            # The kill is played out with hit points. Do not charge for it a second time.
            sources[sp.kind]["prep_seconds"] = 0

    replaced = profile.get("replaces", [])
    if not isinstance(replaced, list) or not all(isinstance(s, str) for s in replaced):
        raise ValueError("replaces must list harvest sources")
    if named := new.get("site_sources"):
        if not isinstance(named, list) or len(named) != len(new.get("sites", [])):
            raise ValueError("site_sources must match sites")
        keep = [i for i, source in enumerate(named) if source not in replaced]
        for key in ("sites", "site_sources", "site_groups", "site_reservations", "site_blocking"):
            if key in new:
                if not isinstance(new[key], list) or len(new[key]) != len(named):
                    raise ValueError(f"{key} must match sites")
                new[key] = [new[key][i] for i in keep]
    systems["wildlife"] = config
    new["wildlife"] = {"groups": deepcopy(profile.get("groups", []))}
    _groups(new["wildlife"], species)
    return new


def _groups(section, species):
    rows = _keys(section, ("groups",), "opening wildlife").get("groups")
    if not isinstance(rows, list):
        raise ValueError("wildlife groups must be a list")
    result = []
    for row in rows:
        _keys(row, _GROUP_KEYS, "wildlife group")
        names = row.get("species")
        names = [names] if isinstance(names, str) else names
        if not isinstance(names, list) or not names or any(n not in species for n in names):
            raise ValueError(f"wildlife group with unknown species {names!r}")
        band = row.get("distance")
        if not isinstance(band, list) or len(band) != 2:
            raise ValueError("wildlife group needs a [nearest, farthest] distance")
        near, far = (number(v) for v in band)
        if not 0 < near <= far:
            raise ValueError("wildlife group distances must increase")
        count, spread = integer(row.get("count"), 1), number(row.get("spread", 2))
        if count > pi * (spread + 1)**2:
            raise ValueError("wildlife group does not fit its spread")
        terrains = row.get("terrains")
        if terrains is not None and (not isinstance(terrains, list) or not terrains):
            raise ValueError("terrains must be a non-empty list")
        result.append((names, count, near, far, spread, terrains))
    return result


def _reachable(grid, start):
    """Land cells joined to a start cell by side steps, past everything placed so far."""
    seen, queue = {start}, deque((start,))
    while queue:
        x, y = queue.popleft()
        for dx, dy in CARDINAL:
            cell = x+dx, y+dy
            if cell not in seen and grid.open(*cell, "land"):
                seen.add(cell)
                queue.append(cell)
    return seen


def populate(w, cfg, homes, section, seed):
    """Place the opening's groups around every home, in each seat's own forward direction.

    All seats get the same offsets wherever the terrain allows it. Otherwise each seat gets
    its own angle at the same distance. A group that does not fit every seat is left out for
    all of them and is recorded. The draws do not touch the World's random streams.
    """
    module = w.livestock
    if not isinstance(module, Wildlife):
        raise ValueError("opening wildlife requires the wildlife system")
    groups = _groups(section, module.species)
    taken = {(floor(u.x), floor(u.y)) for u in w.units.values()}
    taken |= {(floor(n.pos[0]), floor(n.pos[1])) for n in w.nodes.values() if n.amount}
    land = {}
    for k in sorted(homes):
        unit = next((u for u in w.units.values() if u.owner == k and module._exposed(w, u)), None)
        land[k] = _reachable(w.grid, (floor(unit.x), floor(unit.y))) if unit else set()
    # Half a tile from an integral home is a tile center. Mirrored homes give mirrored centers.
    half = {k: tuple(.5 if float(v).is_integer() else 0. for v in home) for k, home in homes.items()}

    def cells(k, points, near):
        (hx, hy), (ax, ay), side = homes[k], half[k], w.players[k].slot.facing
        out = []
        for dx, dy in points:
            pos = hx + side*(dx+ax), hy + dy+ay
            cell = floor(pos[0]), floor(pos[1])
            own = dist(pos, homes[k])
            if (not (1 <= pos[0] <= w.grid.width-1 and 1 <= pos[1] <= w.grid.height-1)
                    or cell not in land[k] or cell in taken or w.grid.rows[cell[1]][cell[0]] != "."
                    or own < near-1.5 or any(dist(pos, h) < own for i, h in homes.items() if i != k)):
                return None
            out.append(pos)
        return out

    stem, local = f"{seed}:wildlife:{cfg.terrain}:{len(cfg.teams)}:{cfg.spacing}", {}
    for index, (names, count, near, far, spread, terrains) in enumerate(groups):
        if terrains is not None and cfg.terrain not in terrains:
            continue
        rng = Random(f"{stem}:{index}")
        # One map has one kind of herd animal, one kind of boar and so on.
        name = local.setdefault(tuple(names), names[int(rng.random()*len(names))])
        r = floor(spread)
        ring = [(x, y) for y in range(-r, r+1) for x in range(-r, r+1) if hypot(x, y) <= spread]
        ring = sorted(ring, key=lambda _: rng.random())[:count]
        if len(ring) < count:
            raise ValueError("wildlife group does not fit its spread")

        def offsets(radius):
            angle = 2*pi*rng.random()
            cx, cy = floor(radius*cos(angle)), floor(radius*sin(angle))
            return [(cx+x, cy+y) for x, y in ring]

        def shared():
            for _ in range(ATTEMPTS):
                points = offsets(near + (far-near)*rng.random())
                found = {k: cells(k, points, near) for k in homes}
                if all(found.values()) and len({p for row in found.values() for p in row}) == count*len(homes):
                    return found
            return None

        def separate():
            for _ in range(ATTEMPTS//10):
                radius, found = near + (far-near)*rng.random(), {}
                for k in homes:
                    for _ in range(ATTEMPTS//10):
                        if row := cells(k, offsets(radius), near):
                            found[k] = row
                            break
                    else:
                        break
                if len(found) == len(homes) and len({p for r in found.values() for p in r}) == count*len(homes):
                    return found
            return None

        found = shared() or separate()
        if found is None:
            module.unplaced.append(f"{name}:{index}")
            w.event("wildlife_unplaced", 0, species=name, group=index, count=count)
            continue
        for row in zip(*(found[k] for k in homes)):
            for pos in row:
                module.add(w, name, pos)
                taken.add((floor(pos[0]), floor(pos[1])))
