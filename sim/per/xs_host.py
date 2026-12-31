"""Seat-local interpreter for the XS subset used by our PER host.

XS helpers receive integer registers and a bounded in-memory log only. A
failed call raises ScriptError. The PER scan owns commit/rollback.
"""
from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass, field
from math import acos, cos, sin, sqrt, isfinite
import operator
from random import Random
from struct import pack, unpack

from .host_scenario import LEVELS, difficulty
from .language import ScriptError
from .xs_syntax import Library

_DEFAULT = {"bool": False, "int": 0, "float": 0., "string": ""}
_TEST = {"==": operator.eq, "!=": operator.ne, ">": operator.gt, "<": operator.lt,
         ">=": operator.ge, "<=": operator.le}
_CALC = {"+": operator.add, "-": operator.sub, "*": operator.mul,
         "/": operator.truediv, "%": operator.mod}
_MATH = {"sin": sin, "cos": cos, "acos": acos, "sqrt": sqrt, "abs": abs}
_DIFFICULTIES = {"cDifficulty" + name.capitalize(): value for name, value in LEVELS.items()}
_ARITY = {
    "xsGetDifficulty": 0,
    "xsGetGoal": 1, "xsSetGoal": 2, "xsGetStrategicNumber": 1, "xsSetStrategicNumber": 2,
    "xsGetRandomNumberMax": 1, "xsArrayCreateInt": 3, "xsArrayResizeInt": 2,
    "xsArrayGetSize": 1, "xsArrayGetInt": 2, "xsArraySetInt": 3,
    "xsSetContextPlayer": 1, "xsCreateFile": 1, "xsWriteInt": 1, "xsCloseFile": 0,
    "xsChatData": 1,
}
MAX_ARRAY = 65536
MAX_LOG = 4 * 1024 * 1024


def _builtin_arity(name):
    return 1 if name in _MATH or name in _DEFAULT else _ARITY.get(name)


def _ast_calls(tree):
    """Parsed AST only: instructions in string literals and comments are not calls."""
    pending = [tree]
    while pending:
        node = pending.pop()
        if not node:
            continue
        if node[0] == "call":
            yield node[1], len(node[2])
        pending.extend(x for x in node if isinstance(x, tuple))


def reachable_call_gaps(library, roots):
    """Conservatively visit both branches, omitted defaults and transitive callees.

    Arity is part of a call site: a supplied default is not evaluated. No XS
    expression is executed. Reverse propagation handles recursive graphs without
    imposing an artificial nesting limit or re-walking each root's entire tree.
    """
    start = {(root, 0) for root in roots if root in library.functions}
    pending, visited = list(start), set()
    callers, reasons, blocks = defaultdict(set), defaultdict(set), {}
    while pending:
        site = pending.pop()
        if site in visited:
            continue
        visited.add(site)
        name, argc = site
        if name not in library.functions:
            arity = _builtin_arity(name)
            if arity is None:
                reasons[site].add("unsupported XS call")
            elif arity != argc:
                reasons[site].add("XS operand count")
            continue
        _, params, body = library.functions[name]
        defaults = [p[3] for p in params[argc:]]
        if argc > len(params) or any(term is None for term in defaults):
            reasons[site].add("XS operand count")
            continue
        if name not in blocks:
            blocks[name] = set(_ast_calls(body))
        children = blocks[name].union(_ast_calls(tuple(defaults)))
        for child in children:
            callers[child].add(site)
            if child not in visited:
                pending.append(child)
    queue = deque(reasons)
    while queue:
        site = queue.popleft()
        for parent in callers[site]:
            if reasons[site] - reasons[parent]:
                reasons[parent].update(reasons[site])
                queue.append(parent)
    return {root: sorted(reasons[root, 0]) for root, _ in start}


def _convert(kind, value):
    if kind == "string" and isinstance(value, str):
        return value
    if not isinstance(value, (float, int)):
        raise ScriptError("XS expected a numeric value")
    if kind == "int":
        n = int(value)
        if -(2**31) <= n < 2**31:
            return n
        raise ScriptError("XS integer overflow")
    if kind == "float":
        x = unpack("<f", _operate(pack, "<f", value))[0]
        if isfinite(x):
            return x
        raise ScriptError("nonfinite XS value")
    if kind == "bool":
        return bool(value)
    raise ScriptError("XS type mismatch")


def _operate(function, *values):
    """Apply one operator or float packing to script values. Its faults belong to the script.

    Only this call is guarded. The same exception types raised anywhere else in
    the interpreter during global setup are engine errors and must stay visible.
    """
    try:
        return function(*values)
    except (ArithmeticError, TypeError) as error:
        raise ScriptError(str(error), kind="xs") from error


def _index(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ScriptError(f"invalid XS index {value!r}")
    return value


@dataclass
class XS:
    library: Library
    seat: int
    seed: int = 0
    values: dict = field(default_factory=dict, init=False)
    arrays: list = field(default_factory=list, init=False)
    default_reads: int = field(default=0, init=False)
    log: bytearray = field(default_factory=bytearray, init=False)
    messages: list = field(default_factory=list, init=False)

    def __post_init__(self):
        self.random = Random(self.seed)
        call = _Call(self, {}, {}, 100_000)
        for row in self.library.globals:
            pending = [row[3]] if row[3] else []
            while pending:
                term = pending.pop()
                if term[0] == "call":
                    raise ScriptError("XS global initializer must be constant")
                pending.extend(child for child in term[1:] if isinstance(child, tuple))
            call.execute(row, self.values)

    def call(self, name, goals, strategic, *, limit=100_000, defines=()):
        """Synchronous PER call. Time and memory limits are independent per seat."""
        call = _Call(self, goals, strategic, limit, defines)
        try:
            value = call.function(name, ())
        except (ArithmeticError, TypeError, ValueError, RecursionError) as error:
            raise ScriptError(f"XS {name}: {error}", kind=getattr(error, "kind", "xs")) from error
        if call.open or call.context != -1:
            raise ScriptError(f"XS {name}: log or context left open")
        return value


class _Return(Exception):
    pass


class _Call:
    def __init__(self, state, goals, strategic, limit, defines=()):
        self.defines = defines
        self.state = state
        self.goals = goals
        self.strategic = strategic
        self.left = limit
        self.depth = 0
        self.open = False
        self.context = -1

    def charge(self):
        self.left -= 1
        if self.left < 0:
            raise ScriptError("XS instruction budget exhausted")

    def builtin(self, name, args):
        if name in _MATH and len(args) == 1:
            return _convert("float", _MATH[name](args[0]))
        if name in _DEFAULT and len(args) == 1:
            return _convert(name, args[0])
        if _builtin_arity(name) != len(args):
            raise ScriptError(f"unsupported XS function or arity: {name}", kind="missing-xs")
        if name == "xsGetDifficulty":
            return difficulty(self.defines)
        s = self.state
        if name in ("xsGetGoal", "xsSetGoal", "xsGetStrategicNumber", "xsSetStrategicNumber"):
            goal = name.endswith("Goal")
            slot = _index(args[0], 1 if goal else 0, 16000 if goal else 511)
            target = self.goals if goal else self.strategic
            if name.startswith("xsGet"):
                return target.get(slot, -1 if goal else 0)
            target[slot] = _convert("int", args[1])
        elif name == "xsGetRandomNumberMax":
            return s.random.randrange(_index(args[0], 1, 2**31-1))
        elif name == "xsArrayCreateInt":
            size = _index(args[0], 0, MAX_ARRAY)
            if len(s.arrays) >= 256 or sum(map(len, s.arrays)) + size > MAX_ARRAY:
                raise ScriptError("XS array limit exceeded")
            s.arrays.append([_convert("int", args[1])] * size)
            return len(s.arrays)-1
        elif name.startswith("xsArray"):
            # Out-of-range integer reads return the type default, never
            # Python negative indexing. Writes remain fail-closed.
            if (name == "xsArrayGetInt" and all(type(n) is int for n in args)
                    and (not 0 <= args[0] < len(s.arrays)
                         or not 0 <= args[1] < len(s.arrays[args[0]]))):
                s.default_reads += 1
                return 0
            a = s.arrays[_index(args[0], 0, len(s.arrays)-1)]
            if name == "xsArrayGetSize":
                return len(a)
            if name == "xsArrayResizeInt":
                n = _index(args[1], 0, MAX_ARRAY)
                if sum(map(len, s.arrays)) - len(a) + n > MAX_ARRAY:
                    raise ScriptError("XS array limit exceeded")
                del a[n:]
                a.extend([0] * (n - len(a)))
                return True
            i = _index(args[1], 0, len(a)-1)
            if name == "xsArrayGetInt":
                return a[i]
            a[i] = _convert("int", args[2])
            return True
        elif name == "xsSetContextPlayer":
            if args[0] not in (s.seat, -1):
                raise ScriptError("XS cross-seat context")
            self.context = args[0]
        elif name == "xsCreateFile":
            if self.context != s.seat or self.open or args[0] is not True:
                raise ScriptError("only a seat-local append log is available")
            self.open = True
            return True
        elif name == "xsWriteInt":
            if not self.open or self.context != s.seat or len(s.log) >= MAX_LOG:
                raise ScriptError("XS log unavailable or full")
            s.log.extend(pack("<i", _convert("int", args[0])))
        elif name == "xsCloseFile":
            if not self.open:
                raise ScriptError("XS log was not open")
            self.open = False
        elif name == "xsChatData":
            # Diagnostics never go to the UI.
            s.messages.append(str(args[0])[:128])
            del s.messages[:-32]

    def function(self, name, args):
        if self.depth >= 20:
            raise ScriptError("excess XS call depth")
        if name not in self.state.library.functions:
            if not self.depth:
                raise ScriptError(f"undeclared function {name}", kind="missing-xs")
            return self.builtin(name, args)
        kind, parameters, block = self.state.library.functions[name]
        if len(args) > len(parameters):
            raise ScriptError("extra XS arguments")
        self.depth += 1
        local = {}
        for i, row in enumerate(parameters):
            if i < len(args):
                local[row[2]] = (row[1], _convert(row[1], args[i]), False)
            elif row[3]:
                self.execute(row, local)
            else:
                raise ScriptError(f"missing XS argument for {name}")
        value = None
        try:
            self.execute(block, local)
        except _Return as result:
            value = result.args[0]
        self.depth -= 1
        if kind != "void":
            return _convert(kind, value)
        if value is not None:
            raise ScriptError("value returned from void XS function")

    def expr(self, node, local):
        self.charge()
        tag, a, *rest = node
        if tag == "value":
            return _convert("float", a) if type(a) is float else a
        if tag == "get":
            item = local.get(a, self.state.values.get(a))
            if item is None:
                if a in _DIFFICULTIES:
                    return _DIFFICULTIES[a]
                raise ScriptError(f"unknown XS variable {a}")
            return item[1]
        if tag == "call":
            return self.function(a, tuple(self.expr(x, local) for x in rest[0]))
        left = self.expr(rest[0], local)
        if tag == "unary":
            if a == "!":
                return not left
            return _operate(operator.neg if a == "-" else operator.pos, left)
        if a == "&&":
            return bool(left and self.expr(rest[1], local))
        if a == "||":
            return bool(left or self.expr(rest[1], local))
        right = self.expr(rest[1], local)
        if a in _TEST:
            return _operate(_TEST[a], left, right)
        if not isinstance(left, (int, float)) or not isinstance(right, (int, float)):
            raise ScriptError("non-numeric XS arithmetic")
        real = type(left) is float or type(right) is float
        return _convert("float" if real else "int", _operate(_CALC[a], left, right))

    def execute(self, node, local):
        self.charge()
        op = node[0]
        if op == "block":
            for child in node[1]:
                self.execute(child, local)
        elif op == "return":
            raise _Return(self.expr(node[1], local) if node[1] else None)
        elif op == "if":
            branch = node[2] if self.expr(node[1], local) else node[3]
            if branch:
                self.execute(branch, local)
        elif op == "while":
            while self.expr(node[1], local):
                self.execute(node[2], local)
        elif op == "declare":
            _, kind, name, expr, const = node
            val = self.expr(expr, local) if expr else _DEFAULT[kind]
            local[name] = kind, _convert(kind, val), const
        elif op == "set":
            _, name, expr = node
            scope = local if name in local else self.state.values
            if name not in scope or scope[name][2]:
                raise ScriptError(f"XS write to undeclared or constant name {name}")
            kind = scope[name][0]
            scope[name] = kind, _convert(kind, self.expr(expr, local)), False
        else:
            self.expr(node[1], local)
