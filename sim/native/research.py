"""Optional native research, civilization modifiers and upgrades (``aoes_research_*``).

Off by default. ``use_research`` turns it on for a block, with a library that
``use_native`` has already loaded from an explicit local path::

    with use_native(path) as api, use_research(api) as research:
        ...
        print(research.report())

Python stays the authority. The kernels only compute: payment, events, receipts
and random numbers never leave Python. Each method returns None when the kernel
cannot reproduce Python exactly. The caller then runs its Python code, and the
reason is counted in ``fallbacks``. ``strict=True`` raises ``Unsupported`` instead.
"""
from __future__ import annotations

from array import array
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
import ctypes
from dataclasses import replace
from math import isfinite
import struct
from weakref import WeakKeyDictionary

from . import NativeAPI, _U64_TYPE, current as _native

__all__ = ("RESEARCH_VERSION", "Research", "Unsupported", "current", "use_research")

RESEARCH_VERSION = 1

# The order is part of the interface. See ``research.md`` and ``src/research.rs``.
ATTRIBUTES = ("hp", "attack", "armor", "shield", "sight", "speed", "reach", "seconds", "windup",
              "reload", "projectile", "accuracy", "capacity", "garrison", "transport", "housing",
              "shots", "work_multiplier")
_ATTR = {name: i for i, name in enumerate(ATTRIBUTES)}
_RESOURCE = {"food": 0, "wood": 1, "gold": 2, "stone": 3}
_VERDICTS = ("", "queue_unavailable", "unknown_or_outdated_tech", "duplicate_tech", "locked",
             "resources")
_COMPLETE, _RESEARCHED, _QUEUED, _DISABLED = 1, 2, 4, 8
_EXACT = 1 << 53        # every smaller integer converts to a double without rounding
_WORD = (1 << 64) - 1

_W = ctypes.POINTER(ctypes.c_uint64)
_B = ctypes.POINTER(ctypes.c_uint8)
_Z = ctypes.c_size_t
_SIGNATURES = {
    "profile": (_W, _Z, _W, _Z, _W, _Z, _W, _Z),
    "admit": (_W, _Z, _W, _Z, _B, _Z, _W, _Z),
    "reach": (_W, _Z, _W, _Z, _B, _Z, _W, _Z, _B, _Z),
    "convert": (_W, _Z, _W, _Z, _W, _Z),
}
_NONE64 = ctypes.pointer(ctypes.c_uint64(0))
_NONE8 = ctypes.pointer(ctypes.c_uint8(0))
_BITS = struct.Struct("=d")
_RAW = struct.Struct("=Q")

_CURRENT: ContextVar[Research | None] = ContextVar("sim_native_research", default=None)


class Unsupported(RuntimeError):
    """The kernel cannot give Python's exact result for this input."""


def current() -> Research | None:
    """The active research kernels in this context, or None for plain Python."""
    return _CURRENT.get()


# ---------------------------------------------------------------------------
# Words
# ---------------------------------------------------------------------------

def _integer(value) -> int:
    if type(value) is not int or not -_EXACT <= value <= _EXACT:
        raise Unsupported("integer_range")
    return value & _WORD


def _number(value) -> tuple[int, int]:
    if type(value) is float:
        if not isfinite(value):
            raise Unsupported("not_finite")
        return 1, _RAW.unpack(_BITS.pack(value))[0]
    return 0, _integer(value)


def _signed(word: int) -> int:
    return word - (1 << 64) if word >> 63 else word


def _decode(tag: int, word: int):
    return _BITS.unpack(_RAW.pack(word))[0] if tag else _signed(word)


def _flag(word: int) -> int:
    if word > 1:
        raise ValueError(f"flag {word}")
    return word


def _index(table, key) -> int:
    try:
        return table[key]
    except KeyError:
        raise Unsupported("unknown_name") from None


def _words(values) -> array:
    return array(_U64_TYPE, values)


def _p64(buf):
    return ctypes.pointer(ctypes.c_uint64.from_buffer(buf)) if buf else _NONE64


def _p8(buf):
    return ctypes.pointer(ctypes.c_uint8.from_buffer(buf)) if buf else _NONE8


# ---------------------------------------------------------------------------
# Rules, encoded once per Rules object
# ---------------------------------------------------------------------------

class _Tables:
    """Flat copy of one immutable ``Rules``. Raises ``Unsupported`` if it cannot be exact."""

    def __init__(self, rules):
        self.types, self.techs = tuple(rules.types), tuple(rules.techs)
        self.type_ids = {name: i for i, name in enumerate(self.types)}
        self.tech_ids = {name: i for i, name in enumerate(self.techs)}
        self.items = self.types + self.techs
        self.ids = {name: i for i, name in enumerate(self.items)}
        self.groups = {}
        for spec in rules.types.values():
            self.groups.setdefault(spec.group, len(self.groups))
        self.supplies = tuple(rules.supplies)
        self.supply_ids = {name: i for i, name in enumerate(self.supplies)}
        self.rate_names = tuple(rules.rates)
        self.factions = {}
        self.stats = self._stats(rules)
        self.graph = self._graph(rules)
        # Offsets of the rows in a profile result.
        self.rows, at = [], 0
        for spec in rules.types.values():
            self.rows.append(at)
            at += 5 + 2 * len(ATTRIBUTES) + 2 * (len(spec.attacks) + len(spec.armors))
        self.tech_rows = at
        self.rate_rows = at + 7 * len(self.techs)
        self.size = self.rate_rows + 8 + len(self.supplies) + 1 + 2 * len(self.types)

    def _pairs(self, rows, keys):
        rows = dict(rows)
        out = [len(rows)]
        for key, value in rows.items():
            out += (_index(keys, key), *_number(value))
        return out

    def _amounts(self, rows):
        rows = tuple(rows)
        return [len(rows), *(x for name, n in rows for x in (_index(self.supply_ids, name), _integer(n)))]

    def _effects(self, effects):
        out = [len(effects)]
        for effect in effects:
            out.append(len(effect.targets))
            for name in effect.targets:
                # Same precedence as civilizations.affected.
                if name in self.type_ids:
                    out += (0, self.type_ids[name])
                elif name in self.tech_ids:
                    out += (1, self.tech_ids[name])
                else:
                    out += (2, _index(self.groups, name.removeprefix("group:")))
            out += self._pairs(effect.add, _ATTR)
            out += self._pairs(effect.multiply, _ATTR)
            out += self._pairs(effect.cost, _RESOURCE)
        return out

    def _stats(self, rules):
        out = [int(bool(rules.extended)), len(self.types), len(self.techs), len(self.groups),
               len(self.supplies)]
        for spec in rules.types.values():
            out += (self.groups[spec.group], int(spec.footprint > 0), int(bool(spec.gathers)),
                    int(spec.pierce), int(spec.pop > 0), *_number(spec.minimum))
            for attr in ATTRIBUTES:
                out += _number(getattr(spec, attr))
            out += map(_integer, spec.cost)
            for vector in (spec.attacks, spec.armors):
                out.append(len(vector))
                for key, value in vector:
                    out += (_integer(key), *_number(value))
        for tech in rules.techs.values():
            out += _number(tech.seconds)
            out += map(_integer, tech.cost)
            # Rules.apply accepts a group or a type and ignores any other name.
            hits = [(kind, table[name]) for name in tech.groups
                    for kind, table in ((0, self.type_ids), (2, self.groups)) if name in table]
            out += (len(hits), *(x for row in hits for x in row))
            out += self._pairs(tech.changes, _ATTR)
            out += (len(tech.upgrades), *(self.type_ids[n] for pair in tech.upgrades for n in pair))
            out += self._effects(tech.effects)
            out += self._pairs(tech.rates, _RESOURCE)
            out += self._amounts(tech.supplies)
        for name in _RESOURCE:
            out += _number(rules.rates[name])
        out += (_integer(amount) for _, amount in rules.supplies.values())
        return _words(out)

    def _graph(self, rules):
        rows = []
        for item in (*rules.types.values(), *rules.techs.values()):
            sites = [n for n in (item.producer, *item.producers) if n]
            is_tech = not hasattr(item, "hp")
            row = [_integer(item.age), _integer(item.new_age) if is_tech else 0,
                   int(not is_tech and item.footprint > 0),
                   int(not is_tech and item.medium == "water")]
            for names in (sites, item.requires, item.requires_any):
                row += (len(names), *(self.ids[n] for n in names))
            row += (_integer(item.min_required), len(item.bypass_any),
                    *(self.ids[n] for n in item.bypass_any))
            rows.append(row)
        out, at = [len(self.types), len(self.techs)], 2 + len(rows)
        for row in rows:
            out.append(at)
            at += len(row)
        return _words(out + [x for row in rows for x in row])

    def faction(self, rules, civ):
        """Encoded modifiers of one known civilization, or six empty sections."""
        found = self.factions.get(civ)
        if found is None:
            if not civ:
                found = _words([0] * 6)
            else:
                faction = rules.civilizations[civ]
                out = [len(faction.disabled), *(self.ids[n] for n in faction.disabled)]
                out += (len(faction.replacements),
                        *(self.type_ids[n] for pair in faction.replacements for n in pair))
                out += self._effects(faction.effects)
                out += self._pairs(faction.rates, _RESOURCE)
                out += self._amounts(faction.starting_supplies)
                out.append(len(faction.on_research))
                for tech, effects in faction.on_research:
                    out += (self.tech_ids[tech], *self._effects(effects))
                found = _words(out)
            self.factions[civ] = found
        return found


# ---------------------------------------------------------------------------
# Kernels
# ---------------------------------------------------------------------------

class Research:
    """Bound kernels with counters. Holds no game state, only encoded rules."""

    def __init__(self, api: NativeAPI, *, strict: bool = False):
        lib = api._lib
        version = getattr(lib, "aoes_research_version", None)
        if version is None:
            raise RuntimeError("this native library has no research kernels, rebuild it from sim/native")
        version.argtypes, version.restype = (), ctypes.c_uint32
        if (got := version()) != RESEARCH_VERSION:
            raise RuntimeError(f"unsupported research version: expected {RESEARCH_VERSION}, got {got!r}")
        self._fns = {}
        for name, argtypes in _SIGNATURES.items():
            fn = getattr(lib, "aoes_research_" + name)
            fn.argtypes, fn.restype = argtypes, ctypes.c_int32
            self._fns[name] = fn
        self.strict = strict
        self._calls = dict.fromkeys(_SIGNATURES, 0)
        self._done = dict.fromkeys(_SIGNATURES, 0)
        self._fallbacks = Counter()
        self._tables: WeakKeyDictionary = WeakKeyDictionary()

    @property
    def calls(self) -> dict[str, int]:
        """Calls that entered the native function."""
        return dict(self._calls)

    @property
    def completed(self) -> dict[str, int]:
        """Native results that were used."""
        return dict(self._done)

    @property
    def fallbacks(self) -> dict[str, int]:
        """``kernel/reason`` for each time Python had to do the work."""
        return dict(self._fallbacks)

    def report(self) -> dict:
        return dict(version=RESEARCH_VERSION, calls=self.calls, completed=self.completed,
                    fallbacks=self.fallbacks)

    def _refuse(self, kernel, reason):
        self._fallbacks[f"{kernel}/{reason}"] += 1
        # A rule error is not a gap in the kernel: Python raises its own exception.
        if self.strict and reason != "invalid":
            raise Unsupported(f"{kernel}: {reason}")

    def _run(self, kernel, *args):
        """Status >= 0, or None after counting a fallback. Corruption is never hidden.

        The caller counts the call as completed, once it has checked the whole result.
        """
        self._calls[kernel] += 1
        status = self._fns[kernel](*args)
        if type(status) is int and status in (-3, -4):
            return self._refuse(kernel, "unsupported" if status == -3 else "invalid")
        if type(status) is not int or not (0 <= status < len(_VERDICTS) if kernel == "admit" else status == 1):
            raise RuntimeError(f"aoes_research_{kernel} failed with status {status!r}")
        return status

    def _read(self, kernel, decode):
        """Decode one whole result, then count it. Nothing of the world has changed yet."""
        try:
            result = decode()
        except (IndexError, KeyError, ValueError, OverflowError) as exc:
            raise RuntimeError(f"aoes_research_{kernel} returned a malformed result: {exc}") from exc
        self._done[kernel] += 1
        return result

    def _table(self, rules):
        found = self._tables.get(rules)
        if found is None:
            try:
                found = _Tables(rules)
            except Unsupported as exc:
                found = str(exc)
            self._tables[rules] = found
        if isinstance(found, str):
            raise Unsupported(found)
        return found

    def profile(self, rules, civ, researched):
        """``Rules.profile`` as one call, or None. Pass a sequence, not an iterator:
        the caller needs the same names again when this returns None."""
        try:
            table = self._table(rules)
            if (civ and civ not in rules.civilizations) or any(n not in table.tech_ids for n in researched):
                return self._refuse("profile", "invalid")
            faction = table.faction(rules, civ)
            order = _words([table.tech_ids[name] for name in researched])
        except Unsupported as exc:
            return self._refuse("profile", exc)
        stats = table.stats
        out = _words(bytes(8 * table.size))
        if self._run("profile", _p64(stats), len(stats), _p64(faction), len(faction),
                     _p64(order), len(order), _p64(out), len(out)) is None:
            return None
        return self._read("profile", lambda: self._profile(rules, civ, table, out))

    @staticmethod
    def _profile(rules, civ, table, out):
        types, techs = dict(rules.types), dict(rules.techs)
        for name, at in zip(table.types, table.rows):
            if _flag(out[at]):
                types[name] = _spec(types[name], out, at + 1)
        for i, name in enumerate(table.techs):
            at = table.tech_rows + 7 * i
            if _flag(out[at]):
                techs[name] = replace(techs[name], seconds=_decode(out[at + 1], out[at + 2]),
                                      cost=tuple(map(_signed, out[at + 3:at + 7])))
        at = table.rate_rows
        rates = {name: _decode(out[at + 2 * k], out[at + 2 * k + 1])
                 for name in table.rate_names for k in (_RESOURCE[name],)}
        at += 8
        supplies = {name: (kind, _signed(out[at + i]))
                    for i, (name, (kind, _)) in enumerate(rules.supplies.items())}
        at += len(supplies)
        rows = out[at + 1:at + 1 + 2 * out[at]]
        if len(rows) != 2 * out[at]:
            raise ValueError("too many upgrade lines")
        aliases = {table.types[a]: table.types[b] for a, b in zip(rows[::2], rows[1::2])}
        disabled = frozenset(rules.civilizations[civ].disabled) if civ else frozenset()
        return types, techs, rates, supplies, aliases, disabled

    def _flags(self, table, disabled):
        flags = bytearray(len(table.items))
        for name in disabled:
            flags[_index(table.ids, name)] |= _DISABLED
        return flags

    def _aliases(self, table, aliases):
        out = _words(range(len(table.items)))
        for name, target in aliases.items():
            out[_index(table.ids, name)] = _index(table.ids, target)
        return out

    def admit(self, w, p, u, name):
        """Reason for refusing a research order, "" to accept it, or None. Pays nothing."""
        try:
            table = self._table(w.rules)
            ids = table.ids
            flags = self._flags(table, p.disabled)
            for tech in p.techs:
                flags[_index(ids, tech)] |= _RESEARCHED
            for v in w.units.values():
                if v.owner == u.owner:
                    if not v.builders_needed:
                        flags[_index(ids, v.kind)] |= _COMPLETE
                    for job in v.queue:
                        flags[_index(ids, job.item)] |= _QUEUED
            item = p.definitions.get(name)
            price = (0, 0, 0, 0) if item is None else item.cost
            state = _words([int(u.builders_needed > 0), len(u.queue), ids.get(name, _WORD),
                            _index(table.type_ids, u.kind), _integer(p.age),
                            *map(_integer, price), *map(_integer, p.stock)])
            aliases = self._aliases(table, p.aliases)
        except Unsupported as exc:
            return self._refuse("admit", exc)
        graph = table.graph
        status = self._run("admit", _p64(graph), len(graph), _p64(aliases), len(aliases),
                           _p8(flags), len(flags), _p64(state), len(state))
        return None if status is None else self._read("admit", lambda: _VERDICTS[status])

    def reach(self, rules, aliases, disabled, start, max_age, allow_water):
        """The set that ``progression.reachable_items`` finds from known ``start`` types, or None."""
        try:
            table = self._table(rules)
            flags = self._flags(table, disabled)
            state = _words([int(bool(allow_water)), int(max_age is not None),
                            _integer(0 if max_age is None else max_age),
                            *(_index(table.type_ids, name) for name in sorted(start))])
            lines = self._aliases(table, aliases)
        except Unsupported as exc:
            return self._refuse("reach", exc)
        graph, out = table.graph, bytearray(len(table.items))
        if self._run("reach", _p64(graph), len(graph), _p64(lines), len(lines), _p8(flags), len(flags),
                     _p64(state), len(state), _p8(out), len(out)) is None:
            return None
        return self._read("reach", lambda: frozenset(
            name for name, known in zip(table.items, out) if _flag(known)))

    def convert(self, w, p, before):
        """Move one seat's units and queues to ``p.types``. Returns the changed ids, or None.

        Nothing is written before the whole result has been read back and checked.
        """
        after, aliases = p.types, p.aliases
        own = [u for u in w.units.values() if u.owner == p.slot.id]
        try:
            table = self._table(w.rules)
            ids, kinds = table.ids, []
            for name in table.types:
                target = aliases.get(name, name)
                old, new = before[name], after[target]
                kinds += (_index(table.type_ids, target), int(old is not new and old != new),
                          _integer(old.hp), _integer(new.hp), _integer(old.pop), _integer(new.pop),
                          _integer(old.housing), _integer(new.housing))
            units = []
            for u in own:
                units += (_index(table.type_ids, u.kind), *_number(u.hp), int(not u.builders_needed),
                          len(u.queue))
                for job in u.queue:
                    units += (_index(ids, job.item), _integer(job.pop))
        except Unsupported as exc:
            return self._refuse("convert", exc)
        kinds, units = _words(kinds), _words(units)
        out = _words(bytes(8 * (sum(4 + 2 * len(u.queue) for u in own) + 3)))
        if self._run("convert", _p64(kinds), len(kinds), _p64(units), len(units),
                     _p64(out), len(out)) is None:
            return None
        rows, totals = self._read("convert", lambda: self._converted(table, own, out))
        changed = []
        for u, (kind, hp, moved, jobs) in zip(own, rows):
            u.kind = kind
            if hp != u.hp or type(hp) is not type(u.hp):
                u.hp = hp
            if moved:
                changed.append(u.id)
            for job, (item, pop) in zip(u.queue, jobs):
                job.item, job.pop = item, pop
        p.pop += totals[0]
        p.housing += totals[1]
        p.reserved += totals[2]
        return changed

    @staticmethod
    def _converted(table, own, out):
        """``([(kind, hp, changed, [(item, pop)])], (pop, housing, reserved))``, or an error."""
        rows, at, reserved = [], 0, 0
        for u in own:
            kind, hp = table.types[out[at]], _decode(_flag(out[at + 1]), out[at + 2])
            if not (isfinite(hp) and hp > 0):
                raise ValueError(f"hit points {hp!r}")
            moved = _flag(out[at + 3])
            at += 4
            jobs = []
            for job in u.queue:
                item, pop = table.items[out[at]], _signed(out[at + 1])
                if (item in table.type_ids) != (job.item in table.type_ids) or pop < 0:
                    raise ValueError(f"queued {item!r} with population {pop}")
                jobs.append((item, pop))
                reserved += pop - job.pop
                at += 2
            rows.append((kind, hp, moved, jobs))
        totals = tuple(map(_signed, out[at:]))
        if len(totals) != 3 or totals[2] != reserved:
            raise ValueError(f"totals {totals} for {reserved} more reserved population")
        return rows, totals


def _spec(spec, out, at):
    changes = {}
    for attr in ATTRIBUTES:
        changes[attr] = _decode(out[at], out[at + 1])
        at += 2
    changes["cost"] = tuple(map(_signed, out[at:at + 4]))
    at += 4
    for key in ("attacks", "armors"):
        rows = []
        for number, _ in getattr(spec, key):
            rows.append((number, _decode(out[at], out[at + 1])))
            at += 2
        changes[key] = tuple(rows)
    return replace(spec, **changes)


@contextmanager
def use_research(api: NativeAPI | None = None, *, strict: bool = False):
    """Use the research kernels of ``api`` (default: the active ``use_native`` library)."""
    api = _native() if api is None else api
    if not isinstance(api, NativeAPI):
        raise TypeError("use_research needs the NativeAPI returned by use_native")
    if type(strict) is not bool:
        raise TypeError("strict must be a boolean")
    research = Research(api, strict=strict)
    token = _CURRENT.set(research)
    try:
        yield research
    finally:
        _CURRENT.reset(token)
