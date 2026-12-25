"""Optional native damage settlement: ``with use_combat(path) as kernel:``.

The kernel in ``src/combat.rs`` computes direct damage, launch elevation, scatter and
one whole tick of settlement. This adapter packs the frozen tick, then commits the
returned rows through the ordinary ``World`` event log, HP fields and ``World.kill``.
Python stays the default and the reference. ``use_native`` alone never enables this.

Nothing is downgraded silently. Input that the kernel does not cover raises
``UnsupportedCombat``. With ``fallback=True`` that calculation runs in Python instead
and ``kernel.fallbacks`` counts it by reason. A native error always raises.
See ``combat.md`` for the covered paths.
"""
from __future__ import annotations

from array import array
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
import ctypes
from dataclasses import replace
from math import isfinite
from types import SimpleNamespace
from weakref import WeakKeyDictionary

from . import (ABI_VERSION, _DOUBLE_P, _U64_TYPE, _UINT8_P, _UINT64_P, _double_ptr, _u8_ptr,
               _u64_ptr, _validate_path)

__all__ = ("COMBAT_VERSION", "CombatKernel", "UnsupportedCombat", "current", "use_combat")

COMBAT_VERSION = 1
_SPEC, _TERM, _BLAST, _OUT = 19, 3, 14, 11
_KEEP, _MISS, _IMPACT, _SPLASH, _END, _DAMAGE, _FALLEN = range(7)
_RESULTS = ("hit", "indirect", "miss")
_FALLOFF = {"flat": 0, "linear": 1, "quadratic": 2}
_FRIENDLY = {"none": 0, "own": 1, "all": 2}
_MODES = {"line": 0, "ground": 1, "pierce": 2}
_WORDS = {"structures": -1.0, "mobile": -2.0, "water": -3.0, "land": -4.0}
_TERM_INT = 1 << 40     # bounds an integer rule value, so that every sum stays exact
_VALUE_INT = 1 << 53    # bounds an integer HP or damage value
_TABLE_LIMIT = 512      # distinct weapon and armour profiles kept between ticks
_OBJECT_LIMIT = 8192    # Spec objects recognised by identity; auras make new ones each tick

_I32, _U32, _F64, _SIZE = ctypes.c_int32, ctypes.c_uint32, ctypes.c_double, ctypes.c_size_t
_D, _U, _B = (_DOUBLE_P, _SIZE), (_UINT64_P, _SIZE), (_UINT8_P, _SIZE)
_SIGNATURES = {
    "damage": (_U32, *_D, *_D, *_U, *_D),
    "elevate": (_F64, ctypes.c_uint8, *_D, *_D, _SIZE, _SIZE, _F64, _F64, _F64, _F64, *_D),
    "scatter": (_F64,) * 7 + (_I32, *_D),
    "settle": (_U32, *_D, *_D, *_D, *_D, *_U, *_D, *_B, *_D, *_D, *_D, *_D, _SIZE, _SIZE, *_D),
}

_CURRENT: ContextVar[CombatKernel | None] = ContextVar("sim_native_combat", default=None)


def current() -> CombatKernel | None:
    """The settlement kernel enabled in this context, or None for plain Python."""
    return _CURRENT.get()


class UnsupportedCombat(RuntimeError):
    """The kernel does not cover this input. ``reason`` is a stable short name.

    Raised in the middle of ``World.step``. Go on from an earlier snapshot, not from
    the world that raised.
    """

    def __init__(self, reason, detail=""):
        super().__init__(f"native combat does not cover {reason}" + (f": {detail}" if detail else ""))
        self.reason = reason


def _num(value, limit=_TERM_INT):
    """``(value, is_int)``. The type is kept because ``6`` and ``6.0`` digest differently."""
    if type(value) is float and isfinite(value):
        return value, 0.0
    if type(value) is int and -limit <= value <= limit:
        return float(value), 1.0
    raise UnsupportedCombat("number_range", repr(value))


def _back(value, is_int):
    return int(value) if is_int else value


def _d(buf):
    return _double_ptr(buf), len(buf)


class CombatKernel:
    """Bound ``aoes_combat_*`` functions, call counters and caches of immutable rules.

    Holds no world state. Use one kernel per thread.
    """

    def __init__(self, path, lib, functions, fallback=False):
        from .. import battlefield, bursts, combat, deviation, incoming, map as maps, model, projectiles, rules
        self._path, self._lib, self._fn = path, lib, functions
        self.fallback = fallback
        self._oracle = SimpleNamespace(damage=combat.damage, miss_point=deviation.miss_point)
        self._Battlefield, self._attacker_spec = battlefield.Battlefield, battlefield._attacker_spec
        self._Projectiles, self._Flight = projectiles.Projectiles, projectiles.Flight
        self._Incoming, self._Grid, self._Spec = incoming.Incoming, maps.Grid, rules.Spec
        self._shots = frozenset((model.Shot, battlefield.FieldShot, bursts.BurstShot,
                                 projectiles.Flight, bursts.BurstFlight))
        self._flags = int(sum([1e16, 1.0, -1e16]) == 1.0)   # Python 3.12 compensates
        self._keys = {}
        self._heights = WeakKeyDictionary()
        self._forget()
        self._reset()
        self._probe()
        self._forget()
        self._reset()

    # ----- counters ----------------------------------------------------------------
    def _reset(self):
        self._calls = dict.fromkeys(_SIGNATURES, 0)
        self._work = dict.fromkeys(("pairs", "reused", "shots", "hits", "deaths", "idle"), 0)
        self._fallbacks = Counter()

    @property
    def path(self):
        return self._path

    @property
    def calls(self):
        """Native functions really entered, by name. The load-time self-check is excluded."""
        return dict(self._calls)

    @property
    def work(self):
        """What those calls covered.

        ``pairs`` counts attacker/defender pairs computed, ``reused`` pairs answered from
        the kernel's earlier result, ``shots``, ``hits`` and ``deaths`` settled items, and
        ``idle`` ticks with shots in flight but none to settle, hence no native call.
        """
        return dict(self._work)

    @property
    def fallbacks(self):
        """Calculations left to Python, by reason. Always empty unless ``fallback=True``."""
        return dict(self._fallbacks)

    def _refuse(self, exc):
        if not self.fallback:
            raise exc
        self._fallbacks[exc.reason] += 1

    # ----- immutable tables --------------------------------------------------------
    def _forget(self):
        self._specs, self._terms = array("d"), array("d")
        self._blasts, self._groups = array("d"), array("d")
        self._objects, self._profiles, self._weapons, self._pairs = {}, {}, {}, {}

    def _trim(self):
        """Between calculations only: row numbers are in use during one."""
        if (len(self._profiles) > _TABLE_LIMIT or len(self._weapons) > _TABLE_LIMIT
                or len(self._objects) > _OBJECT_LIMIT):
            self._forget()

    def _key(self, value):
        """Small positive number for a name or class. Equal values share one."""
        return float(self._keys.setdefault(value, len(self._keys) + 1))

    def _spec(self, spec):
        """Row number of a profile. Rows are shared by content, types included."""
        known = self._objects.get(id(spec))
        if known is not None:
            return known[1]
        if type(spec) is not self._Spec:
            raise UnsupportedCombat("custom_spec", type(spec).__name__)
        head = (*_num(spec.attack), *_num(spec.armor), *_num(spec.shield), float(spec.pierce),
                float(spec.medium == "water"), float(spec.reach), float(spec.footprint),
                float(spec.radius), self._key(spec.group), self._key(spec.name))
        lists = tuple(tuple((self._key(k), *_num(v)) for k, v in rows)
                      for rows in (spec.attacks, spec.armors, spec.bonus))
        row = self._profiles.get((head, lists))
        if row is None:
            row = self._profiles[head, lists] = len(self._profiles)
            self._specs.extend(head)
            for rows in lists:
                self._specs.extend((len(self._terms) // _TERM, len(rows)))
                for term in rows:
                    self._terms.extend(term)
        self._objects[id(spec)] = spec, row     # holding the object keeps its id unique
        return row

    def _blast(self, weapon):
        known = self._weapons.get(id(weapon))
        if known is None:
            row = len(self._weapons)
            self._blasts.extend((
                weapon.radius, weapon.inner_radius, _FALLOFF[weapon.falloff], weapon.scale,
                weapon.edge_scale, _FRIENDLY[weapon.friendly_fire], weapon.friendly_scale,
                weapon.self_damage, weapon.on_miss == "splash", weapon.miss_scale,
                weapon.min_damage, weapon.distance == "center",
                len(self._groups), len(weapon.target_groups)))
            self._groups.extend(_WORDS[g] if g in _WORDS else self._key(g)
                                for g in weapon.target_groups)
            known = self._weapons[id(weapon)] = weapon, row
        return known[1]

    def _elevation(self, bf, grid):
        """``(rule, heights, width, height)`` of an active modifier on a plain grid."""
        if type(grid) is not self._Grid or "elevation" in vars(grid):
            raise UnsupportedCombat("custom_elevation", type(grid).__name__)
        known = self._heights.get(grid)
        if known is None or known[0] is not grid.heights:
            cells = array("d", (_num(v)[0] for row in grid.heights for v in row))
            known = self._heights[grid] = grid.heights, cells
        rule = bf.elevation
        return (array("d", (rule.high_multiplier, rule.low_multiplier, rule.threshold,
                            rule.min_damage)), known[1], grid.width, grid.height)

    @staticmethod
    def _plain(module, cls, reason):
        """The kernel stands in for the methods of exactly this class. A subclass, or a method
        replaced on the instance to listen in, would never be called: leave those to Python."""
        if type(module) is not cls:
            raise UnsupportedCombat("custom_" + reason, type(module).__name__)
        for name in vars(module):
            if callable(getattr(cls, name, None)):
                raise UnsupportedCombat("patched_" + reason, name)

    def _supported(self, bf):
        if bf is not None:
            self._plain(bf, self._Battlefield, "battlefield")

    # ----- native calls ------------------------------------------------------------
    def _call(self, name, *args):
        self._calls[name] += 1
        status = self._fn[name](*args)
        if type(status) is not int or status < 0 and not (name == "settle" and status == -2):
            raise RuntimeError(f"aoes_combat_{name} failed (status {status!r})")
        return status

    def _damage(self, pairs):
        """Compute the given ``(attacker, defender)`` rows in one call and remember them."""
        flat = array(_U64_TYPE, (row for pair in pairs for row in pair))
        out = array("d", bytes(8 * len(flat)))
        self._call("damage", self._flags, *_d(self._specs), *_d(self._terms),
                   _u64_ptr(flat), len(flat), *_d(out))
        self._work["pairs"] += len(pairs)
        for i, pair in enumerate(pairs):
            self._pairs[pair] = _back(out[2*i], out[2*i + 1])

    def damage(self, a, b):
        """``combat.damage(a, b)`` for two effective specs."""
        self._trim()
        pair = self._spec(a), self._spec(b)
        if pair in self._pairs:
            self._work["reused"] += 1
        else:
            self._damage([pair])
        return self._pairs[pair]

    def _elevate(self, elevation, origin, point, amount):
        rule, heights, width, height = elevation
        out = array("d", bytes(16))
        value, is_int = _num(amount, _VALUE_INT)
        self._call("elevate", value, int(is_int), *_d(rule), *_d(heights), width, height,
                   *origin, *point, *_d(out))
        return _back(*out)

    # ----- hooks of sim.combat and sim.projectiles ------------------------------------
    def prepare(self, committed):
        """Batch the direct damage of every volley accepted in this tick."""
        self._trim()
        try:
            pairs = {(self._spec(spec), self._spec(them)): None for _, _, spec, them in committed}
        except UnsupportedCombat as exc:
            self._refuse(exc)
            return
        missing = [pair for pair in pairs if pair not in self._pairs]
        if missing:
            self._damage(missing)

    def nominal(self, w, bf, source, target, spec, them):
        """Damage frozen at launch, elevation included. None leaves it to Python."""
        try:
            self._supported(bf)
            elevation = (self._elevation(bf, w.grid)
                         if bf is not None and bf.elevation is not None and bf.elevation.active else None)
            amount = self.damage(spec, them)
            if elevation is not None:
                amount = self._elevate(elevation, source.pos, target.pos, amount)
            return amount
        except UnsupportedCombat as exc:
            return self._refuse(exc)

    def miss_point(self, origin, aim, *, spread, angle, radial, facing=1):
        """``deviation.miss_point``: where a missile that missed its accuracy roll lands."""
        out = array("d", bytes(16))
        self._call("scatter", *origin, *aim, spread, angle, radial, facing, *_d(out))
        return out[0], out[1]

    def resolve(self, w, bf):
        """Settle this tick. False leaves an unsupported tick, still untouched, to Python."""
        self._trim()
        try:
            packed = self._pack(w, bf)
        except UnsupportedCombat as exc:
            self._refuse(exc)
            return False
        if packed is None:
            self._work["idle"] += bool(w.shots)
            w.shots = list(w.shots)
            return True
        acting, units, buffers, elevation = packed
        out = self._settle(buffers, elevation, 4 * len(acting) + 2 * len(units) + 16)
        self._commit(w, bf, acting, units, out)
        return True

    def _pack(self, w, bf):
        """Copy what this tick's settlement reads. None when no shot acts yet."""
        self._supported(bf)
        systems, tick = getattr(w, "systems", None), w.tick
        missiles = (systems.projectiles if systems else None) or None
        if missiles is not None:
            self._plain(missiles, self._Projectiles, "projectiles")
        incoming = systems.incoming if systems else None
        if incoming:
            self._plain(incoming, self._Incoming, "incoming")
        weapons = bf.weapons if bf is not None else {}
        acting, wide, flying = [], False, False
        for place, shot in enumerate(w.shots):
            if type(shot) not in self._shots:
                raise UnsupportedCombat("custom_shot", type(shot).__name__)
            flight = missiles is not None and isinstance(shot, self._Flight)
            if shot.start < tick if flight else shot.due <= tick:
                acting.append((place, shot, flight))
                wide = wide or flight or shot.kind in weapons
                flying = flying or flight
        if not acting:
            return None
        if wide:
            units = list(w.units.values())
        else:
            # Direct hits only. Nobody but the aimed units can be affected.
            aimed = dict.fromkeys(shot.target for _, shot, _ in acting)
            units = [w.units[key] for key in aimed if key in w.units]
        places = {u.id: i for i, u in enumerate(units)}
        seats = {owner: i for i, owner in enumerate(w.players)}
        before = missiles.before if missiles is not None else {}
        bodies = array("d")
        for u in units:
            x, y = u.pos
            bodies.extend((x, y, *before.get(u.id, (x, y)), *_num(u.hp, _VALUE_INT),
                           u.inside != 0, seats[u.owner], self._spec(w.spec(u))))
        try:
            ids = array(_U64_TYPE, places)
        except (OverflowError, TypeError) as exc:
            raise UnsupportedCombat("unit_id_range", str(exc)) from None
        rows, struck = array("d"), array("d")
        for _, shot, flight in acting:
            if shot.owner not in seats:
                raise UnsupportedCombat("unknown_owner", repr(shot.owner))
            blast = weapons.get(shot.kind)
            attacker = -1
            if flight or blast is not None:
                frozen = getattr(shot, "attacker", None)
                spec = self._attacker_spec(w, shot) if frozen is None else frozen
                attacker = -1 if spec is None else self._spec(spec)
            rows.extend((flight, places.get(shot.target, -1), places.get(shot.source, -1),
                         seats[shot.owner], *_num(shot.damage, _VALUE_INT), *shot.aim, shot.radius,
                         attacker, -1 if blast is None else self._blast(blast)))
            if flight:
                cfg = missiles.weapon(shot.kind)
                if cfg is None:
                    raise UnsupportedCombat("unconfigured_missile", shot.kind)
                live = [places[key] for key in shot.struck if key in places]
                rows.extend((_MODES[cfg.mode], *_num(cfg.incidental), tick - shot.start,
                             tick >= shot.due, shot.duration, *shot.origin, len(struck), len(live),
                             len(shot.struck), shot.target in shot.struck))
                struck.extend(live)
            else:
                rows.extend((0,) * 12)
        allies = bytearray(len(seats) ** 2)
        if wide:
            for owner in dict.fromkeys(shot.owner for _, shot, _ in acting):
                for other, i in seats.items():
                    allies[seats[owner] * len(seats) + i] = bool(w.allied(owner, other))
        elevation = array("d"), array("d"), 0, 0
        if flying and bf is not None and bf.elevation is not None and bf.elevation.active:
            elevation = self._elevation(bf, w.grid)
        return acting, units, (ids, bodies, allies, rows, struck), elevation

    def _settle(self, buffers, elevation, capacity):
        ids, bodies, allies, rows, struck = buffers
        rule, heights, width, height = elevation
        while True:
            out = array("d", bytes(8 * _OUT * capacity))
            n = self._call(
                "settle", self._flags, *_d(self._specs), *_d(self._terms), *_d(self._blasts),
                *_d(self._groups), _u64_ptr(ids), len(ids), *_d(bodies), _u8_ptr(allies), len(allies),
                *_d(rows), *_d(struck), *_d(rule), *_d(heights), width, height, *_d(out))
            if n >= 0:
                if n > capacity:
                    raise RuntimeError(f"aoes_combat_settle returned {n} rows for {capacity}")
                return [out[i:i + _OUT] for i in range(0, n * _OUT, _OUT)]
            capacity *= 2   # the calculation is pure, so it can simply run again

    def _commit(self, w, bf, acting, units, out):
        """Write the native decisions through the same calls, in the same order, as Python."""
        systems = getattr(w, "systems", None)
        missiles = systems.projectiles if systems else None
        incoming = systems.incoming if systems else None
        incoming = incoming if incoming and incoming.threat_mode else None
        weapons = bf.weapons if bf is not None else {}
        classify = bool(weapons or missiles and (missiles.weapons or missiles.default))
        marks = [{} if getattr(shot, "burst", None) is None
                 else {"burst": shot.burst, "segment": shot.segment} for _, shot, _ in acting]
        struck, kept, fallen = {}, {}, []
        missed, spread = set(), set()
        self._work["shots"] += len(acting)
        rows, pending = iter(out), True

        def flying_on():
            settled = {place for place, _, _ in acting} - kept.keys()
            return [kept.get(i, shot) for i, shot in enumerate(w.shots) if i not in settled]

        for row in rows:
            op, s = int(row[0]), int(row[1])
            place, shot, flight = acting[s]
            if op == _DAMAGE:
                if pending:
                    w.shots, pending = flying_on(), False
                victim = units[int(row[2])]
                actual = _back(row[3], row[4])
                if row[9]:
                    spread.add(s)
                victim.hp = _back(row[7], row[8])
                if actual and incoming is not None:
                    incoming.damage(w, shot, victim)
                w.event("damage", shot.source, target=victim.id, damage=actual, weapon=shot.kind,
                        overkill=_back(row[5], row[6]), hp=victim.hp,
                        **({"splash": bool(row[9])} if classify else {}), **marks[s])
                self._work["hits"] += 1
            elif op == _FALLEN:
                fallen.append((units[int(row[2])], shot.source))
            elif op == _MISS:
                missed.add(s)
                w.event("miss", shot.source, target=shot.target,
                        **({"missile": shot.key} if flight else {}), **marks[s])
            elif op == _IMPACT:
                uid = None if row[2] < 0 else units[int(row[2])].id
                extras = [next(rows) for _ in range(int(row[9]))]
                point = shot.aim if row[5] == 1 else shot.origin if row[5] == 2 else (row[6], row[7])
                weapon, result = weapons.get(shot.kind), _RESULTS[int(row[10])]
                radius = weapon.radius if weapon else 0
                if uid is not None:
                    struck[s] = struck.get(s, shot.struck) + (uid,)
                if weapon:
                    bf.arrived(shot, _back(row[3], row[4]), result, len(missiles.impacts))
                missiles.impacts.append(dict(point=point, owner=shot.owner, result=result, radius=radius))
                w.event("impact", shot.source, missile=shot.key, owner=shot.owner, target=uid,
                        intended=shot.target, mode=missiles.weapon(shot.kind).mode, point=point,
                        fraction=row[8], result=result, radius=radius, damage=_back(row[3], row[4]),
                        splash=tuple((units[int(e[2])].id, _back(e[3], e[4])) for e in extras), **marks[s])
            elif op == _KEEP:
                kept[place] = replace(shot, struck=struck[s]) if s in struck else shot
            elif op == _END:
                w.event("flight_end", shot.source, owner=shot.owner, missile=shot.key,
                        contacts=int(row[2]), **marks[s])
            else:
                raise RuntimeError(f"aoes_combat_settle returned unknown row {op}")
        if pending:
            w.shots = flying_on()
        if weapons and bf.arrivals is not None:
            # Missiles were reported at their impact rows. These are the shots that never flew.
            for s, (_, shot, flight) in enumerate(acting):
                if not flight:
                    direct = s not in missed and shot.damage > 0
                    bf.arrived(shot, shot.damage,
                               "hit" if direct else "indirect" if s in spread else "miss")
        for victim, source in fallen:
            if victim.id in w.units:
                self._work["deaths"] += 1
                w.kill(victim, source)

    # ----- load-time self-check -------------------------------------------------------
    def _probe(self):
        """Refuse a library whose arithmetic differs from this Python's on fixed samples.

        ``sum``, ``round`` and the platform's sine and cosine can change between Python
        versions and systems.
        """
        Spec = self._Spec
        base = Spec("probe", 10, group="foot", attack=7, armor=2, shield=.1)
        specs = [base, replace(base, attack=.3, pierce=True), replace(base, attack=.7, armor=.1),
                 replace(base, bonus=(("foot", .1), ("probe", .2), ("other", 9), ("foot", 3))),
                 replace(base, attacks=((3, .1), (4, 2), (11, 125)), armors=((4, 1), (11, 0), (3, 0))),
                 replace(base, attacks=((1, 1e15), (2, .3), (3, 7), (4, .1), (5, .7)),
                         armors=tuple((i, 0) for i in range(1, 6))),
                 replace(base, attacks=((3, 0), (4, 4)), armors=((3, 3), (4, 3), (11, -3)))]
        for a in specs:
            for b in specs:
                self._agree("damage", self.damage(a, b), self._oracle.damage(a, b))
        grid = self._Grid.plain(4, 2)
        grid.heights = ((0, 1, 3, 3), (0, 2, 3, 3))
        w = SimpleNamespace(grid=grid)
        bf = self._Battlefield({"elevation": {"high_multiplier": 1.2345678912, "low_multiplier": .7,
                                              "threshold": .3, "min_damage": .5}})
        elevation = self._elevation(bf, grid)
        for amount in (1, 7, 1/1024, 3/1024, .1, 6.02, 12345678.123456789, 98765432109.875):
            for origin, point in (((.5, .5), (3.5, .5)), ((3.5, 1.5), (1.0, 1.0)), ((1.5, .5), (1.5, .5))):
                self._agree("elevate", self._elevate(elevation, origin, point, amount),
                            bf.adjust_at(w, origin, point, amount))
        for i in range(64):
            args = (i * .37, 3.1), (7.3 - i * .21, i * .11)
            draw = dict(spread=.25 + i / 90, angle=i / 64, radial=(i * 37 % 64) / 64, facing=(1, -1)[i % 2])
            self._agree("scatter", self.miss_point(*args, **draw), self._oracle.miss_point(*args, **draw))

    @staticmethod
    def _agree(name, got, expected):
        if repr(got) != repr(expected):
            raise RuntimeError(f"native {name} differs from this Python: {got!r}, expected {expected!r}")


def _load(path, fallback):
    path = _validate_path(path)
    lib = ctypes.CDLL(path)
    functions = {}
    try:
        for name, restype in (("aoes_version", _U32), ("aoes_combat_version", _U32)):
            functions[name] = getattr(lib, name)
            functions[name].argtypes, functions[name].restype = (), restype
        for name, argtypes in _SIGNATURES.items():
            functions[name] = getattr(lib, "aoes_combat_" + name)
            functions[name].argtypes, functions[name].restype = argtypes, _I32
    except AttributeError as exc:
        raise RuntimeError("this native library has no combat settlement; rebuild it from the "
                           "current sources, or keep using it with use_native only") from exc
    found = functions.pop("aoes_version")(), functions.pop("aoes_combat_version")()
    if found != (ABI_VERSION, COMBAT_VERSION):
        raise RuntimeError(f"unsupported native versions: expected {(ABI_VERSION, COMBAT_VERSION)}, got {found}")
    return CombatKernel(path, lib, functions, fallback)


@contextmanager
def use_combat(library, *, fallback=False):
    """Settle combat natively inside the block. Independent of ``use_native``; nest both freely.

    ``library`` is the absolute path of a trusted local build, or a kernel returned by an
    earlier ``use_combat``, whose counters then go on.
    """
    if type(fallback) is not bool:
        raise TypeError("fallback must be a boolean")
    if isinstance(library, CombatKernel):
        if fallback != library.fallback:
            raise ValueError("an open kernel keeps its own fallback setting")
        kernel = library
    else:
        kernel = _load(library, fallback)
    token = _CURRENT.set(kernel)
    try:
        yield kernel
    finally:
        _CURRENT.reset(token)
