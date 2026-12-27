"""Optional native decisions for PER/XS scripts and the built-in settlement policy.

Off by default. ``with use_native_ai(path) as ai:`` loads one trusted local
library for the duration of the block, independently of ``use_native``. Python
stays the reference: the library sees only registers and observations the
controller already has, and every rule or search that it does not finish is done
by the ordinary Python code. ``ai.report()`` tells which part ran where.
See ai.md for coverage and the word layouts.
"""
from __future__ import annotations

from array import array
from collections import Counter, OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
import ctypes
from itertools import chain
from math import floor
from struct import pack, unpack
from weakref import finalize

from . import ABI_VERSION, _validate_path

__all__ = ("AI_VERSION", "NativeAI", "current_ai", "python_path", "use_native_ai")

AI_VERSION = 2

_C = {"q": ctypes.c_int64, "d": ctypes.c_double, "B": ctypes.c_uint8, "i": ctypes.c_int32,
      "I": ctypes.c_uint32, "Q": ctypes.c_uint64}
_P = {code: ctypes.POINTER(kind) for code, kind in _C.items()}
_Z, _U64 = ctypes.c_size_t, ctypes.c_uint64
if any(array(code).itemsize != ctypes.sizeof(kind) for code, kind in _C.items()):  # pragma: no cover
    raise ImportError("unsupported integer sizes on this platform")


def _args(codes):
    return tuple(chain.from_iterable((_P[code], _Z) for code in codes))


_SIGNATURES = {
    "aoes_ai_compile": _args("qBQ"),
    "aoes_ai_release": (_U64,),
    "aoes_ai_layout": (_U64, *_args("q")),
    "aoes_ai_scan": (_U64, *_args("qiiqBIqIq")),
    "aoes_ai_sites": _args("qdBBiiddd"),
    "aoes_ai_quotas": _args("dqq"),
    "aoes_ai_targets": _args("ddq"),
}
_FOREIGN, _NEED_ROLL, _NEED_SCRIPT, _BUDGET, _CHUNK, _REFUSED, _LOOP, _NEED_SCRIPT_ROLL = range(1, 9)
_HANDOFF = {_NEED_SCRIPT: "xs-state", _BUDGET: "budget", _LOOP: "service-loop",
            _REFUSED: "error-or-approximation"}
_GOALS, _STRATEGIC = 16001, 512
_KINDS = {"void": 0, "bool": 1, "int": 2, "float": 3, "string": 4}
_BINARY = {op: i for i, op in enumerate(
    ("||", "&&", "==", "!=", "<=", "<", ">=", ">", "+", "-", "*", "/", "%"))}
_SKIPPED = "skipped-goal-division"
_EVENTS = ((_SKIPPED, "goal"), ("xs", "function"), ("up-log-data", "value"), ("up-change-name", ""))
_MAX_WORDS = 1 << 22
_PROGRAMS = 32

_CURRENT: ContextVar[NativeAI | None] = ContextVar("sim_native_ai", default=None)


def current_ai() -> NativeAI | None:
    return _CURRENT.get()


def python_path(reason: str) -> None:
    """Record that a controller without native support ran, if native AI was requested."""
    ai = _CURRENT.get()
    if ai is not None:
        ai._fallback(reason)


def adapted(service) -> bool:
    """Whether this exact service class declares ``native_registers = True``.

    A running native scan replaces ``frame.goals`` and ``frame.sn``. An adapted service reads
    both through the frame, every time, and uses no other frame field that its rule did not
    set. The declaration is not inherited: a subclass may override anything, so it has to
    repeat it. A method replaced on the instance withdraws it.
    """
    cls = type(service)
    return cls.__dict__.get("native_registers") is True and not any(
        callable(getattr(cls, name, None)) for name in vars(service))


def _ptr(buffer, code: str):
    return ctypes.pointer(_C[code].from_buffer(buffer)) if buffer else None


class _Unsupported(Exception):
    """The input cannot be described natively. Python handles it."""


class _Words:
    """Strings by number, and the word stream that refers to them."""

    def __init__(self):
        self.ids, self.names, self.words = {}, [], []

    def id(self, text):
        found = self.ids.get(text)
        if found is None:
            found = self.ids[text] = len(self.names)
            self.names.append(text)
        return found

    def tree(self, row):
        self.words.append(len(row))
        for item in row:
            if isinstance(item, tuple):
                self.tree(item)
            else:
                self.words.append(-1 - self.id(item))

    def expr(self, node):
        out, tag = self.words, node[0]
        if tag == "value":
            value = node[1]
            if type(value) is bool:
                out += (2, int(value))
            elif type(value) is int:
                out += (0, value) if abs(value) <= 1 << 53 else (4,)
            elif type(value) is float:
                out += (1, *unpack("<q", pack("<d", value)))
            else:
                out += (3, self.id(value))
        elif tag == "get":
            out += (5, self.id(node[1]))
        elif tag == "call":
            out += (6, self.id(node[1]), len(node[2]))
            for child in node[2]:
                self.expr(child)
        elif tag == "unary":
            out += (7, "!-+".index(node[1]))
            self.expr(node[2])
        elif tag == "binary":
            out += (8, _BINARY[node[1]])
            self.expr(node[2])
            self.expr(node[3])
        else:
            raise _Unsupported("xs-syntax")

    def maybe(self, node, write):
        self.words.append(int(bool(node)))
        if node:
            write(node)

    def declare(self, node):
        _, kind, name, value, constant = node
        self.words += (_KINDS[kind], self.id(name))
        self.maybe(value, self.expr)
        self.words.append(int(bool(constant)))

    def stmt(self, node):
        tag = node[0]
        if tag == "block":
            self.words += (10, len(node[1]))
            for child in node[1]:
                self.stmt(child)
        elif tag == "return":
            self.words.append(11)
            self.maybe(node[1], self.expr)
        elif tag == "if":
            self.words.append(12)
            self.expr(node[1])
            self.stmt(node[2])
            self.maybe(node[3], self.stmt)
        elif tag == "while":
            self.words.append(13)
            self.expr(node[1])
            self.stmt(node[2])
        elif tag == "declare":
            self.words.append(14)
            self.declare(node)
        elif tag == "set":
            self.words += (15, self.id(node[1]))
            self.expr(node[2])
        elif tag == "execute":
            self.words.append(16)
            self.expr(node[1])
        else:
            raise _Unsupported("xs-syntax")


def _locals(params, body):
    """All names a function can bind. Blocks do not open a scope in this subset."""
    names = dict.fromkeys(row[2] for row in params)
    pending = [body]
    while pending:
        node = pending.pop()
        if not node:
            continue
        if node[0] == "declare":
            names[node[2]] = None
        elif node[0] == "block":
            pending.extend(node[1])
        elif node[0] in ("if", "while"):
            pending.extend(node[2:])
    return names


def _encode(machine, constants, seat):
    """Describe one seat's expanded script. Returns (words, string table)."""
    w = _Words()
    w.id("")
    w.id(_SKIPPED)
    rules = w.words
    rules.append(len(machine.script.rules))
    for rule in machine.script.rules:
        for rows in (rule.facts, rule.actions):
            rules.append(len(rows))
            for row in rows:
                w.tree(row)
    # Only tokens that the rules mention can be resolved, so send no others.
    resolved = [(w.id(name), w.id(target)) for name in list(w.names)
                if (target := machine.resolved.get(name)) is not None]
    library = machine.state.xs.library
    w.words = xs = []
    xs += (1, len(library.globals))
    for _, kind, name, _, constant in library.globals:
        xs += (w.id(name), _KINDS[kind], int(bool(constant)))
    xs.append(len(library.functions))
    xs += [w.id(name) for name in library.functions]
    for kind, params, body in library.functions.values():
        names = _locals(params, body)
        xs += (_KINDS[kind], len(names), *map(w.id, names), len(params))
        for row in params:
            w.declare(row)
        w.stmt(body)
    # Decimal-looking names are always literals, as in Frame.num.
    fixed = [(w.id(name), constants[name]) for name in list(w.names)
             if name in constants and not name.lstrip("+-").isdecimal()]
    raw = [name.encode() for name in w.names]
    head = [1, seat, len(raw), *map(len, raw), len(resolved), *chain.from_iterable(resolved),
            len(fixed), *chain.from_iterable(fixed)]
    return array("q", head + xs + rules), bytearray(b"".join(raw)), w


def _public(operation):
    # sim.per imports the policies that import this module.
    from ..per.language import public_operation
    return public_operation(operation)


def _first(row):
    while row[0] in ("not", "and", "or", "nand", "nor", "xor", "xnor"):
        row = row[1]
    return row[0]


class _Program:
    """A compiled script of one seat, shared by all forks of its controller."""

    def __init__(self, ai, machine, constants, seat, hosted):
        # The strong reference keeps the identity in the cache key unambiguous.
        self.script, self.constants = machine.script, dict(constants)
        self.hosted = hosted
        words, blob, table = _encode(machine, self.constants, seat)
        if hosted:
            words[0] = 2
        self.names, self.ids = table.names, table.ids
        out = array("Q", [0])
        rc = ai._call("compile", _ptr(words, "q"), len(words), _ptr(blob, "B"), len(blob),
                      _ptr(out, "Q"), 1)
        if rc != 1:
            raise RuntimeError(f"aoes_ai_compile failed (error code {rc})")
        self.handle = out[0]
        finalize(self, ai._fns["release"], self.handle)
        rules = len(self.script.rules)
        layout = array("q", bytes(8 * (rules + len(self.names))))
        entry = "spans" if ai.spans else "layout"
        n = ai._call(entry, self.handle, _ptr(layout, "q"), len(layout))
        if n < rules:
            raise RuntimeError(f"aoes_ai_{entry} failed (error code {n})")
        self.named = [self.names[i] for i in layout[rules:n]]
        self.globals = [(row[2], row[1]) for row in machine.state.xs.library.globals]
        why = [None if layout[pc] else "command:" + _public(_first(rule.facts[0]))
               for pc, rule in enumerate(self.script.rules)]
        if ai.spans:
            # A mixed rule may start natively but has estimated length -1.
            # minimum=1 intentionally tries every startable rule.
            self.handoff = [
                reason or ("short-stretch" if ai.minimum > 1 and layout[pc] < ai.minimum else None)
                for pc, reason in enumerate(why)
            ]
            return
        # How many consecutive rules can start natively, and whether one of them may
        # jump back: a short stretch only pays for its call when it is a loop.
        reach = array("q", bytes(8 * (rules + 1)))
        jumps = bytearray(rules + 1)
        for pc in range(rules - 1, -1, -1):
            if layout[pc]:
                reach[pc] = reach[pc + 1] + 1
                jumps[pc] = jumps[pc + 1] or any(
                    row[0] in ("up-jump-rule", "up-jump-direct") for row in self.script.rules[pc].actions)
        for pc in range(rules):
            if jumps[pc]:
                reach[pc] = max(reach[pc], ai.minimum)
        self.handoff = [(reason or "short-stretch") if n < ai.minimum else None
                        for n, reason in zip(reach, why)]


class _Bank(dict):
    """A register dict of a running scan that keeps a dense copy up to date.

    Exists only between the rules of one scan. The committed state is a plain dict.
    """
    __slots__ = ("dense", "limit", "names", "slots", "default", "broken")

    def __init__(self, values, limit, default, names=()):
        super().__init__(values)
        self.limit, self.default, self.names, self.broken = limit, default, names, False
        self.slots = {name: limit + i for i, name in enumerate(names)}
        self.dense = array("i", [default]) * (limit + len(names))
        for key, value in values.items():
            self._mirror(key, value)

    def _mirror(self, key, value):
        slot = key if isinstance(key, int) else self.slots.get(key, -1)
        if not 0 <= slot < (self.limit if isinstance(key, int) else len(self.dense)):
            return  # The program cannot name this register.
        try:
            self.dense[slot] = value
        except (OverflowError, TypeError):
            # Never fail a script for this. The session stops using the copy.
            self.broken = True

    def native(self, pairs):
        for slot, value in zip(pairs[::2], pairs[1::2]):
            self.dense[slot] = value
            dict.__setitem__(self, slot if slot < self.limit else self.names[slot - self.limit], value)

    def __setitem__(self, key, value):
        if (type(key) is int and 0 <= key < self.limit and type(value) is int
                and -(2**31) <= value < 2**31):
            self.dense[key] = value
        else:
            self._mirror(key, value)
        dict.__setitem__(self, key, value)

    def __delitem__(self, key):
        super().__delitem__(key)
        self._mirror(key, self.default)

    def setdefault(self, key, default=None):
        if key not in self:
            self[key] = default
        return self[key]

    def update(self, *args, **kwargs):
        for key, value in dict(*args, **kwargs).items():
            self[key] = value

    def __ior__(self, other):
        self.update(other)
        return self

    def pop(self, key, *default):
        result = super().pop(key, *default)
        self._mirror(key, self.default)
        return result

    def popitem(self):
        key, value = super().popitem()
        self._mirror(key, self.default)
        return key, value

    def clear(self):
        for key in tuple(self):
            del self[key]


def _words(random):
    return array("I", random.getstate()[1])


def _restore(random, words):
    version, _, gauss = random.getstate()
    random.setstate((version, tuple(words), gauss))


class _Session:
    """One running scan. The frame owns all state, this only carries it back and forth."""

    def __init__(self, ai, program, frame, stop, fast):
        self.ai, self.program, self.frame = ai, program, frame
        self.stop, self.fast = stop, fast
        state = frame.state
        self.plain = state.goals, state.strategic
        self.goals = frame.goals = state.goals = _Bank(state.goals, _GOALS, -1)
        self.sn = frame.sn = state.strategic = _Bank(state.strategic, _STRATEGIC, 0, program.named)
        self.disabled, self.known = bytearray(len(program.script.rules)), -1
        self.random = self.script = self.script_random = None
        self.script_calls, self.script_off = frame.xs_calls, False
        # These arrays have a fixed size for this scan. Keep both the owners
        # and the ctypes views alive, never share them with another session.
        self.head = array("q", [0]) * 8
        if program.hosted:
            # Seat-local and observation-local. Only the host's existing
            # roster, active set and stance are visible here, never a World.
            service = frame.service
            players = 0
            for number, owner in service.seat.players.items():
                if 1 <= number <= 8:
                    entry = 1 | (int(owner in service.scan.active) << 1) | (service.stance(owner) << 2)
                    players |= entry << (4 * (number - 1))
            self.head.append(players)
        self.inputs = (program.handle, _ptr(self.head, "q"), len(self.head),
                       _ptr(self.goals.dense, "i"), len(self.goals.dense),
                       _ptr(self.sn.dense, "i"), len(self.sn.dense))
        self.mask = _ptr(self.disabled, "B")
        self.output = None

    def close(self):
        """Back to the frame's own dicts, before anything outside the rules can see the state."""
        frame = self.frame
        for plain, bank in zip(self.plain, (self.goals, self.sn)):
            plain.clear()
            plain.update(bank)
        frame.goals = frame.state.goals = self.plain[0]
        frame.sn = frame.state.strategic = self.plain[1]

    def run(self, pc, left, loops):
        """Advance natively. The rule at the returned position is the caller's to run."""
        handoff = self.program.handoff[pc]
        if handoff:
            self.ai._fallback(handoff)
            return pc, left
        ai, program, frame = self.ai, self.program, self.frame
        if self.goals.broken or self.sn.broken:
            ai._fallback("register-value")
            return pc, left
        state = frame.state
        if len(state.disabled) != self.known:
            for rule in state.disabled:
                self.disabled[rule] = 1
            self.known = len(state.disabled)
        # Services share the PER generator, and a script call can change all XS state.
        self.random = None
        if frame.xs_calls != self.script_calls:
            self.script = self.script_random = None
        while True:
            try:
                timers = array("q", chain.from_iterable(state.timers.items()))
                head = self.head
                head[0], head[1], head[2], head[3] = state.ms, frame.seconds, state.roll, pc
                head[4], head[5], head[6], head[7] = self.stop, left, self.fast, frame.xs_calls
            except (OverflowError, TypeError):
                ai._fallback("register-value")
                return pc, left
            out = ai._scan(self, timers)
            reason, pc, left = out[:3]
            self._apply(out, loops)
            if reason == _CHUNK:
                continue
            if reason == _NEED_ROLL:
                self.random = _words(state.random)
                continue
            if reason == _NEED_SCRIPT and not self.script_off:
                self.script = self._script()
                if self.script is not None:
                    continue
                self.script_off = True
            if reason == _NEED_SCRIPT_ROLL:
                self.script_random = _words(state.xs.random)
                continue
            if reason:
                if reason == _FOREIGN:
                    label = "command:" + _public(program.names[out[6]])
                else:
                    label = _HANDOFF[reason]
                ai._fallback(label)
            return pc, left

    def _script(self):
        xs, ids = self.frame.state.xs, self.program.ids
        out = [len(xs.log)]
        for name, _ in self.program.globals:
            value = xs.values[name][1]
            if type(value) is float:
                out += (3, *unpack("<q", pack("<d", value)))
            elif type(value) is str:
                if value not in ids:
                    return None
                out += (4, ids[value])
            else:
                out += (1 if type(value) is bool else 2, int(value))
        out.append(len(xs.arrays))
        for cells in xs.arrays:
            out.append(len(cells))
            out += cells
        return array("q", out)

    def _apply(self, out, loops):
        frame, state, names = self.frame, self.frame.state, self.program.names
        visited, ran = out[7:9]
        if visited:
            # Leave the frame as the Python loop would: last rule, next rule, last operation.
            frame.pc, frame.next = out[3], out[1]
            if out[0] != _FOREIGN and out[6] >= 0:
                frame.op = names[out[6]]
        state.roll, frame.xs_calls = out[4], out[5]
        self.script_calls = frame.xs_calls
        self.ai._stats["rules_native"] += visited
        self.ai._stats["xs_calls_native"] += ran
        xs, at = state.xs, 9
        while at < len(out):
            tag, size = out[at], out[at + 1]
            data = out[at + 2:at + 2 + size]
            at += 2 + size
            if tag == 1:
                self.goals.native(data)
                # Every written goal is listed, also one that got the same value again.
                for slot in data[::2]:
                    frame.tiles.pop(slot, None)
            elif tag == 2:
                self.sn.native(data)
            elif tag == 3:
                for i in range(0, size, 3):
                    if data[i + 1]:
                        state.timers[data[i]] = data[i + 2]
                    else:
                        state.timers.pop(data[i], None)
            elif tag == 4:
                for rule in data:
                    state.disabled.add(rule)
                    self.disabled[rule] = 1
                self.known = len(state.disabled)
            elif tag == 5:
                frame.fired.extend(data)
            elif tag == 6:
                for i in range(0, size, 2):
                    state.counters[names[data[i]]] += data[i + 1]
            elif tag == 7:
                for i in range(0, size, 3):
                    kind, rule, value = data[i:i + 3]
                    op, fields = _EVENTS[kind]
                    fields = {fields: names[value] if kind == 1 else value} if fields else {}
                    state.trace.add(frame.ms, frame.seat, rule, op, **fields)
            elif tag == 8:
                for i in range(0, size, 2):
                    loops[data[i]] += data[i + 1]
            elif tag == 9:
                _restore(state.random, data)
                self.random = array("I", data)
            elif tag == 10:
                _restore(xs.random, data)
                self.script_random = array("I", data)
            else:
                self.script = None  # Described again when a rule needs it.
                if tag == 11:
                    for i in range(0, size, 3):
                        name, kind = self.program.globals[data[i]]
                        xs.values[name] = kind, self._value(data[i + 1], data[i + 2]), False
                elif tag == 12:
                    if data[0] == len(xs.arrays):
                        xs.arrays.append(data[1:])
                    else:
                        xs.arrays[data[0]][:] = data[1:]
                elif tag == 13:
                    xs.log.extend(pack(f"<{size}i", *data))
                elif tag == 14:
                    for i in range(0, size, 2):
                        xs.messages.append(str(self._value(data[i], data[i + 1]))[:128])
                    del xs.messages[:-32]
                elif tag == 15:
                    xs.default_reads += data[0]

    def _value(self, tag, word):
        if tag == 3:
            return unpack("<d", pack("<q", word))[0]
        return (None, bool(word), word, None, self.program.names[word] if tag == 4 else "")[tag]


class NativeAI:
    """Bound ``aoes_ai_*`` functions with their call counts and fallback reasons."""

    def __init__(self, path, fns, minimum):
        self.path, self._fns, self.minimum = path, fns, minimum
        self.spans = "spans" in fns
        self._calls = dict.fromkeys(("compile", "layout", "scan", "sites", "quotas", "targets"), 0)
        if self.spans:
            self._calls["spans"] = 0
        self._stats = dict.fromkeys(("rules_native", "xs_calls_native", "units_native"), 0)
        self._reasons = Counter()
        self._programs = OrderedDict()
        self._masks = OrderedDict()
        self._room = 1 << 12

    @property
    def calls(self) -> dict[str, int]:
        """Calls that entered the library, including ones that asked for a larger buffer."""
        return dict(self._calls)

    def report(self) -> dict:
        """Counts only. ``python`` names what stayed in Python, by reason.

        Script rules count once per rule run. Controller searches count once per query.
        """
        return dict(calls=self.calls, **self._stats, python=dict(sorted(self._reasons.items())))

    def _fallback(self, reason):
        self._reasons[reason] += 1

    def _call(self, name, *args):
        self._calls[name] += 1
        return self._fns[name](*args)

    def _output(self, name, code, room, *args):
        """Call with an owned output buffer that grows on request. The kernels are pure."""
        while True:
            out = array(code, bytes(8 * room))
            n = self._call(name, *args, _ptr(out, code), room)
            if n >= 0:
                return out[:n].tolist(), room
            if n != -2 or room >= _MAX_WORDS:
                raise RuntimeError(f"aoes_ai_{name} failed (error code {n})")
            room *= 4

    def _scan(self, session, timers):
        # An unsuccessful ABI call leaves all inputs untouched. Reuse output
        # storage within a scan only, and never expose the unwritten tail.
        rng, xs, script_rng = session.random, session.script, session.script_random
        while True:
            if session.output is None:
                session.output = array("q", [0]) * self._room
                session.result = _ptr(session.output, "q")
            size = len(session.output)
            n = self._call(
                "scan", *session.inputs, _ptr(timers, "q"), len(timers), session.mask, len(session.disabled),
                _ptr(rng, "I"), len(rng or ()), _ptr(xs, "q"), len(xs or ()),
                _ptr(script_rng, "I"), len(script_rng or ()), session.result, size)
            if n >= 0:
                return session.output[:n].tolist()
            if n != -2 or size >= _MAX_WORDS:
                raise RuntimeError(f"aoes_ai_scan failed (error code {n})")
            session.output = None
            self._room = size * 4

    def session(self, machine, frame, stop, *, fast=False, until=None, detail=False):
        """Prepare one scan, or say why Python runs all of it."""
        service = frame.service
        if until is not None or detail:
            self._fallback("scan:probe-or-detail")
            return None
        if service is not None and not adapted(service):
            # It may keep registers or read the frame in ways this module cannot know.
            self._fallback("scan:unadapted-service")
            return None
        if service is not None and not getattr(service, "static_constants", False):
            self._fallback("scan:dynamic-constants")
            return None
        constants = service.constants if service is not None else {}
        from ..per.host_services import Services
        hosted = self.spans and type(service) is Services
        key = id(machine.script), frame.seat, service is None, hosted, self.minimum
        program = self._programs.get(key)
        if program is None or program.constants != constants:
            try:
                program = _Program(self, machine, constants, frame.seat, hosted)
            except _Unsupported as exc:
                self._fallback(f"scan:{exc}")
                return None
            self._programs[key] = program
            while len(self._programs) > _PROGRAMS:
                self._programs.popitem(last=False)
        self._programs.move_to_end(key)
        return _Session(self, program, frame, stop, int(fast))

    # Built-in settlement policy. None means that Python has to decide.

    def _mask(self, grid, medium, own):
        """own: only the medium's tiles that nothing occupies, as in Grid.buildable."""
        key = id(grid), medium, own
        entry = self._masks.get(key)
        stamp = grid.revision, len(grid.solid), len(grid.walkable), grid.forest
        if entry is None or entry[0] is not grid or entry[1] != stamp:
            mask = grid.navigation_mask(medium)
            if own:
                for y, row in enumerate(grid.rows):
                    if "=" in row:  # Shallows carry units, never buildings.
                        for x, tile in enumerate(row):
                            if tile == "=":
                                mask[y * grid.width + x] = 0
                for x, y in grid.solid:
                    if 0 <= x < grid.width and 0 <= y < grid.height:
                        mask[y * grid.width + x] = 0
            entry = self._masks[key] = grid, stamp, mask
            while len(self._masks) > _PROGRAMS:
                self._masks.popitem(last=False)
        return entry[2]

    @staticmethod
    def _bounded(values):
        return all(-1e6 <= v <= 1e6 for v in values)

    def sites(self, grid, spec, center, radius, facing, occupied, margin, danger, enemies, defenses):
        """Shortlist [(point, uncertain)] in search order, or None."""
        from ..map import Grid
        if type(grid) is not Grid or not {"open", "buildable"}.isdisjoint(vars(grid)):
            self._fallback("sites:custom-grid")
            return None
        w, h = spec.dimensions
        real = array("d", (*center, danger, spec.footprint))
        rivals = array("d", chain.from_iterable(enemies))
        fire = array("d", chain.from_iterable(defenses))
        if (facing not in (-1, 1) or not 1 <= w <= 64 or not 1 <= h <= 64 or not 0 <= radius <= 256
                or not all(map(self._bounded, (real, rivals, fire)))):
            self._fallback("sites:range")
            return None
        head = array("q", (grid.width, grid.height, facing, floor(center[0] * facing), floor(center[1]),
                           radius, w, h))
        land = self._mask(grid, spec.medium, True)
        shore = self._mask(grid, "land", False) if spec.medium == "water" else None
        taken = array("i", chain.from_iterable(occupied))
        near = array("i", chain.from_iterable(margin))
        out, _ = self._output(
            "sites", "d", 192, _ptr(head, "q"), len(head), _ptr(real, "d"), len(real), _ptr(land, "B"), len(land),
            _ptr(shore, "B"), len(shore or ()), _ptr(taken, "i"), len(taken), _ptr(near, "i"), len(near),
            _ptr(rivals, "d"), len(rivals), _ptr(fire, "d"), len(fire))
        return [((out[i], out[i + 1]), bool(out[i + 2])) for i in range(0, len(out), 3)]

    def quotas(self, kinds, weights, count, capacity, held, wood):
        """The Counter of Decisions.quotas, with the same key order, or None."""
        counts = (count, max(0, wood), *(capacity[k] for k in kinds), *(held[k] for k in kinds))
        if len(kinds) != 4 or kinds[1] != "wood" or not all(type(n) is int and 0 <= n <= 1_000_000 for n in counts):
            self._fallback("quotas:range")
            return None
        load, numbers = array("d", (weights[k] for k in kinds)), array("q", counts)
        out, _ = self._output("quotas", "q", 8, _ptr(load, "d"), 4, _ptr(numbers, "q"), 10)
        result = Counter(wood=out[1])
        for k in out[4:]:
            result[kinds[k]] = out[k]
        return result

    def targets(self, units, rivals):
        """Per unit an index into rivals, -1 for none or -2 if Python has to decide, or None."""
        rows = array("d", chain.from_iterable(units)), array("d", chain.from_iterable(rivals))
        if not all(map(self._bounded, rows)):
            self._fallback("targets:range")
            return None
        n = len(rows[0]) // 6
        out, _ = self._output("targets", "q", max(1, n), _ptr(rows[0], "d"), len(rows[0]),
                              _ptr(rows[1], "d"), len(rows[1]))
        close = out.count(-2)
        self._stats["units_native"] += n - close
        if close:
            self._reasons["targets:close-call"] += close
        return out


def _load(path, minimum) -> NativeAI:
    if type(minimum) is not int or minimum < 1:
        raise ValueError("minimum stretch must be a positive integer")
    path = _validate_path(path)
    lib = ctypes.CDLL(path)
    for name, expected in (("aoes_version", ABI_VERSION), ("aoes_ai_version", AI_VERSION)):
        try:
            fn = getattr(lib, name)
        except AttributeError as exc:
            raise RuntimeError(f"the native library has no {name}; build it from this version") from exc
        fn.argtypes, fn.restype = (), ctypes.c_uint32
        version = fn()
        if type(version) is not int or version != expected:
            raise RuntimeError(f"unsupported {name}: expected {expected}, got {version!r}")
    fns = {}
    for name, argtypes in _SIGNATURES.items():
        fn = getattr(lib, name)
        fn.argtypes, fn.restype = argtypes, ctypes.c_int32
        fns[name.removeprefix("aoes_ai_")] = fn
    spans = getattr(lib, "aoes_ai_spans", None)
    if spans is not None:
        spans.argtypes, spans.restype = _SIGNATURES["aoes_ai_layout"], ctypes.c_int32
        fns["spans"] = spans
    return NativeAI(path, fns, minimum)


@contextmanager
def use_native_ai(path, *, minimum=8):
    """Use a trusted local library for AI decisions within the block.

    ``minimum`` is the number of consecutive native rules worth a call. It changes
    the time and the counts, never a result.
    """
    ai = _load(path, minimum)
    token = _CURRENT.set(ai)
    try:
        yield ai
    finally:
        _CURRENT.reset(token)
