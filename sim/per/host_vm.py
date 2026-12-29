"""One deterministic PER scan. World operations are supplied by a seat adapter."""
from __future__ import annotations

from collections import Counter
from copy import copy, deepcopy
from dataclasses import dataclass, field
from random import Random
import re
from types import MappingProxyType

from ..settlement import current_ai
from . import host_actions
from .host_loader import Script
from .host_trace import Trace
from .host_loops import advance, probe_loops, run_probes
from .host_predicates import decode, matches, next_match, tables
from .language import ScriptError, public_operation
from .register_ops import _MATH, _TESTS, compare, flag32, flag_test, math32, signed
from .xs_host import XS
from .xs_syntax import compile_xs

_LITERAL = re.compile(r"[+-]?\d{1,11}")
# Only operations without diagnostic cases. Division, annotations, bindings
# and invalid addresses still run through the ordinary interpreter.
_UPDATES = {mode + ":" + op: (mode == "g", fn)
            for mode in ("c", "g") for op, fn in _MATH.items()}

# Classify syntax only. Unlike _UPDATES, this never performs an operation.
# Division, flags, diagnostics and writes still use the ordinary interpreter.
_REGISTER_OPS = {
    op: (op.endswith("-sn") or op == "strategic-number",
         op.startswith("up-modify"), op.endswith("-flag"))
    for op in ("up-compare-goal", "up-compare-flag", "up-compare-sn", "up-compare-const",
               "strategic-number", "up-modify-goal", "up-modify-sn", "up-modify-flag")
}
_OPERANDS = {mode + ":" + sign: (mode == "g", sign)
             for mode in ("c", "g")
             for sign in (*_MATH, *_TESTS, "/", "z/", "%/", "mod", "%*")}

_CORE = {"yes": 1, "no": 0, "true": 1, "false": 0, "timer-disabled": 0,
         "timer-triggered": 1, "timer-running": 2, "dark-age": 0, "feudal-age": 1,
         "castle-age": 2, "imperial-age": 3, "post-imperial-age": 4,
         "food": 0, "wood": 1, "stone": 2, "gold": 3,
         "sn-target-player": 249, "sn-focus-player": 251, "sn-focus-player-number": 251}

# Commands valid in both positions execute immediately, including in a later
# failed condition. An exception aborts the entire scan, not one instruction.
BOTH = frozenset(("up-modify-goal", "up-modify-sn", "xs-script-call", "up-get-fact"))
FACTS = BOTH | {"true", "false", "goal", "strategic-number", "up-compare-goal",
                "up-compare-flag", "up-compare-sn", "up-compare-const", "timer-triggered",
                "up-timer-status", "game-time", "random-number", "player-number"}
ACTIONS = BOTH | {"do-nothing", "disable-self", "set-goal", "set-strategic-number",
                  "up-modify-flag", "up-get-indirect-goal", "up-set-indirect-goal",
                  "up-get-rule-id", "up-jump-direct", "up-jump-rule", "up-set-timer",
                  "up-get-timer", "enable-timer", "disable-timer", "up-get-precise-time",
                  "generate-random-number", "up-log-data", "up-change-name"}


_WIDTHS = {
    0: "true false do-nothing disable-self",
    1: "xs-script-call timer-triggered player-number up-get-rule-id up-jump-rule "
       "disable-timer generate-random-number up-change-name",
    2: "goal game-time random-number set-goal set-strategic-number up-jump-direct "
       "enable-timer up-get-precise-time",
    3: "up-compare-goal up-compare-flag up-compare-sn up-compare-const up-modify-goal "
       "up-modify-sn up-modify-flag up-get-fact strategic-number up-timer-status "
       "up-get-indirect-goal up-get-timer",
    4: "up-set-timer up-set-indirect-goal up-log-data",
}
WIDTH = {op: size for size, names in _WIDTHS.items() for op in names.split()}


def integer(token):
    if isinstance(token, int):
        return token
    if _LITERAL.fullmatch(token):
        v = int(token)
        if -(2**31) <= v < 2**31:
            return v
    raise ScriptError(f"expected signed integer, got {token!r}")


def address(n, low=1, high=16000):
    if not low <= n <= high:
        raise ScriptError(f"register {n} outside {low}..{high}")
    return n


@dataclass
class State:
    seat: int
    xs: XS
    random: Random
    trace: Trace
    goals: dict = field(default_factory=dict)
    strategic: dict = field(default_factory=dict)
    timers: dict = field(default_factory=dict)
    disabled: set = field(default_factory=set)
    counters: Counter = field(default_factory=Counter)
    approximations: set = field(default_factory=set)
    memory: dict = field(default_factory=dict)
    roll: int = 0
    ms: int = -1
    passes: int = 0


class Machine:
    """Private state per seat. Mutable registers never belong to the shared Script."""

    def __init__(self, script: Script, *, seat=1, seed=0, budget=100_000, trace=128):
        if type(seat) is not int or seat < 1 or not 1 <= budget <= 4_000_000:
            raise ValueError("invalid seat or execution budget")
        self.script = script
        self.budget = budget
        self.state = State(seat, XS(compile_xs(script.includes), seat, seed),
                           Random(seed), Trace(trace))
        self.resolved = {name: script.resolve(name) for name in script.symbols}
        self._predicates = None

    def __deepcopy__(self, memo):
        clone = object.__new__(type(self))
        memo[id(self)] = clone
        clone.script, clone.budget, clone.resolved = self.script, self.budget, self.resolved
        clone._predicates = self._predicates
        clone.state = deepcopy(self.state, memo)
        return clone

    def scan(self, ms, service=None, *, pc=0, stop=None, until=None, detail=False):
        """Scan to stop or a required return PC, committing only on arrival.

        until allows probing a subroutine with backward jumps in an unmodified
        expanded script. The destination rule itself does not run.
        """
        if type(ms) is not int or ms < 0 or ms < self.state.ms:
            raise ScriptError("PER clock moved backwards")
        rules = self.script.rules
        stop = len(rules) if stop is None else stop
        if not 0 <= pc < stop <= len(rules):
            raise ScriptError("invalid probe boundary")
        if until is not None and (type(until) is not int or not 0 <= until < stop or until == pc):
            raise ScriptError("invalid probe return rule")
        frame = Frame(self, ms, service)
        if service is not None:
            service.begin(frame)
        left = self.budget
        fast = bool(until is None and not detail and getattr(service, "batch_misses", False))
        plans = None
        actions = seed_actions = None
        indexed = {}
        probes = {}
        literals = {}
        if fast and getattr(service, "static_constants", False):
            # The seat and the optional binding table are part of decoding.
            # A changed binding must never reuse a previous scan's operands.
            identity = (frame.seat, service.constants)
            if self._predicates is None or self._predicates[0] != identity:
                decoded = tuple(decode(frame, r, _CORE) for r in rules)
                self._predicates = ((frame.seat, dict(service.constants)), decoded,
                                    tables(rules, decoded), probe_loops(frame, decoded),
                                    MappingProxyType({}), (None,) * len(rules))
            _, plans, indexed, candidates, literals, seed_actions = self._predicates
            if frame._standard:
                # A class-level probe still needs every ordinary host call.
                # Only disable action dispatch shortcuts, leaving the existing
                # literal and condition paths (and their counters) unchanged.
                if type(service).invoke is type(service)._default_invoke:
                    actions = seed_actions
                probes = candidates
                frame._fast = True
                frame._literals = literals.copy()
            disabled = {indexed[p][0] for p in frame.state.disabled if p in indexed}
        loops = Counter()
        native = current_ai()
        if native is not None:
            native = native.session(self, frame, stop, fast=fast, until=until, detail=detail)
        while pc != stop and pc != until:
            if not 0 <= pc < stop:
                raise ScriptError(f"jump outside active rules to {pc}", kind="control-flow")
            if native is not None:
                # What the library cannot finish, it returns untouched to run here.
                pc, left = native.run(pc, left, loops)
                if not 0 <= pc < stop:
                    continue
            table = indexed.get(pc)
            if table and table[0] not in disabled:
                dest = next_match(frame, table, pc, stop)
                skipped = dest-pc
                if 0 < skipped <= left:
                    frame.pc, frame.next, frame.op = dest-1, dest, "goal"
                    frame.state.counters["goal"] += skipped
                    left -= skipped
                    pc = dest
                    continue
            row = rules[pc]
            left -= 1
            if left < 0:
                error = ScriptError(f"{row.location} #{pc}: PER scan budget exceeded", kind="budget")
                error.rule, error.xs_calls = pc, frame.xs_calls
                raise error
            frame.pc, frame.next = pc, pc + 1
            frame._rule = pc
            if pc not in frame.state.disabled:
                try:
                    if (matches(frame, plans[pc]) if plans is not None else
                            all(frame.fact(test) for test in row.facts)):
                        frame.fired.append(pc)
                        if detail:
                            frame.event("fire")
                        # A jump selects the next rule. The current
                        # action list, including disable-self, finishes.
                        prepared = actions[pc] if actions is not None else None
                        if prepared is None:
                            for command in row.actions:
                                frame.dispatch(command, False)
                            if actions is not None:
                                if actions is seed_actions:
                                    actions = list(seed_actions)
                                actions[pc] = host_actions.prepare(frame, row.actions, _UPDATES, ACTIONS)
                        else:
                            host_actions.run(frame, prepared)
                    if frame.jumped and not 0 <= frame.next < len(rules):
                        raise ScriptError(f"invalid jump to {frame.next}", kind="control-flow")
                    frame.jumped = False
                except (ValueError, ArithmeticError, IndexError, KeyError, TypeError) as exc:
                    error = ScriptError(f"{row.location} #{pc} {frame.op}: {exc}",
                                        kind=getattr(exc, "kind", "runtime"),
                                        reason=getattr(exc, "reason", ""))
                    error.rule, error.operation, error.xs_calls = pc, public_operation(frame.op), frame.xs_calls
                    raise error from exc
            if fast and frame.next < pc:
                loops[pc] += 1
                if loops[pc] % 4 == 0:
                    plan = probes.get(pc)
                    if plan and frame.next == plan[0]:
                        # These laps still evaluate every guard and ID. They
                        # consume budget but are not affine batches.
                        laps, steps = run_probes(frame, plan, pc, left, service.objects)
                        loops[pc] += laps
                        left -= steps
                    else:
                        skipped = advance(frame, frame.next, pc, left, service.objects)
                        left -= skipped
                        frame.batched += skipped
            pc = frame.next
        if native is not None:
            native.close()
        frame._rule = None
        if until is not None and pc != until:
            raise ScriptError(f"missing return to rule {until}")
        if service is not None:
            service.finish(frame)
        frame.state.passes += 1
        frame.steps = self.budget - left
        new_actions = actions is not None and actions is not seed_actions
        if frame._fast and (new_actions or len(frame._literals) > len(literals)):
            # Only publish after a successful scan. Forks share immutable
            # operands. The first new row in either fork copies its own table.
            if len(frame._literals) > len(literals):
                literals = MappingProxyType(frame._literals.copy())
            if new_actions:
                seed_actions = tuple(actions)
            self._predicates = (*self._predicates[:4], literals, seed_actions)
        self.state = frame.state
        return frame


class Frame:
    def __init__(self, machine, ms, service):
        from .host_services import Services

        self.script = machine.script
        self.symbols = machine.resolved
        self._literals = {}
        self._standard = type(service) is Services and "invoke" not in vars(service)
        self._fast = False
        state = machine.state
        memo = {}
        if self._standard:
            # Scalar register maps, observed integer tiles and handle IDs
            # need private containers, not a recursive copy of each integer.
            # Preserve any references to them elsewhere in the state graph.
            for table in (state.goals, state.strategic, state.timers, state.counters,
                          state.memory.get("seen"), state.memory.get("handles")):
                if table is not None:
                    memo[id(table)] = table.copy()
            for rng in (state.random, state.xs.random):
                if type(rng) is Random:
                    memo[id(rng)] = copy(rng)
        self.state = deepcopy(state, memo)
        self.state.ms = ms
        self.seat = self.state.seat
        self.goals = self.state.goals
        self.sn = self.state.strategic
        self.ms, self.seconds = ms, ms // 1000
        self.service = service
        self.pc = self.next = self.steps = 0
        self.op = ""
        self.fired = []
        self.jumped = False
        self.xs_calls = 0
        self.batched = 0
        # Diagnostics of this scan only, never part of the persistent State.
        # Count real approximate() calls, without extrapolating batched loops.
        # A first occurrence outside rule execution (begin, finish) is None.
        self.approximation_counts = Counter()
        self.first_approximation = {}
        self._rule = None

    def event(self, name, **fields):
        self.state.trace.add(self.ms, self.seat, self.pc, name, **fields)

    def approximate(self, reason):
        if self.service is None or not self.service.allow_approximate:
            raise ScriptError(f"approximate service required: {reason}",
                              kind="approximate", reason=reason)
        self.state.approximations.add(reason)
        self.approximation_counts[reason] += 1
        self.first_approximation.setdefault(reason, self._rule)

    def resolve(self, token):
        return self.symbols.get(token, token)

    def num(self, token):
        cached = self._literals.get(token)
        if cached is not None:
            return cached
        raw = token
        token = self.resolve(raw)
        if token == "my-player-number":
            return self.seat
        if token in _CORE:
            return _CORE[token]
        # Catalog keys cannot reinterpret rule addresses, registers or literals.
        if (self.service is not None and token in self.service.constants
                and not token.lstrip("+-").isdecimal()):
            return self.service.constants[token]
        if self.service is not None and token.startswith('my-'):
            return self.service.unique(self, token)
        # Some scripts annotate a numeric operand with a dash and words.
        # Do not assume the engine's interpretation in strict mode.
        if self.service is not None and re.fullmatch(r"[0-9]{1,9}-[a-z][a-z0-9-]*", token):
            self.approximate("number:numeric-prefix")
            return integer(token.split("-", 1)[0])
        value = integer(token)
        # Cache only plain literals. Player tokens, dynamic
        # constants and diagnostic coercions still take their original path.
        self._literals[raw] = value
        return value

    def key(self, token):
        return address(self.num(token))

    def strategic_key(self, token):
        key = self.resolve(token)
        if key in ("focus-player", "target-player"):
            self.approximate("register:player-token-as-strategic")
            return 251 if key == "focus-player" else 249
        if key.startswith("sn-") and key not in _CORE and (
                self.service is None or key not in self.service.constants):
            return key
        n = self.num(key)
        if n > 511 and token in self.symbols and n <= 16000:
            self.approximate(f"register:extended-strategic:{n}")
            return ("extended", n)
        return address(n, 0, 511)

    def get(self, goal):
        return self.goals.get(address(goal), -1)

    def put(self, goal, value):
        # Keep conversion before address validation, including on invalid input.
        if type(value) is not int or value < -2147483648 or value > 2147483647:
            value = signed(int(value))
        self.goals[address(goal)] = value

    def value(self, spec, token):
        mode = spec.partition(":")[0] if ":" in spec else "c"
        if mode == "c":
            return self.num(token)
        if mode == "g":
            return self.get(self.key(token))
        if mode == "s":
            return self.sn.get(self.strategic_key(token), 0)
        raise ScriptError(f"invalid operand prefix {spec}")

    def test(self, n, spec, token):
        return compare(n, spec.split(":")[-1], self.value(spec, token))

    def timer(self, token):
        return address(token, 0, 65535)

    def status(self, number):
        expiry = self.state.timers.get(self.timer(number))
        return 0 if expiry is None else 2 if expiry > self.ms else 1

    def fact(self, row):
        op = row[0]
        if op == "not":
            return not self.fact(row[1])
        if op in ("and", "nand"):
            return (self.fact(row[1]) and self.fact(row[2])) == (op == "and")
        if op in ("or", "nor"):
            return (self.fact(row[1]) or self.fact(row[2])) == (op == "or")
        if op in ("xor", "xnor"):
            return (self.fact(row[1]) != self.fact(row[2])) == (op == "xor")
        return bool(self.dispatch(row, True))

    def dispatch(self, row, fact):
        op = row[0]
        self.op = op
        self.state.counters[op] += 1
        if op == "up-modify-goal" and self._fast and len(row) == 4:
            update = _UPDATES.get(row[2])
            if update is not None:
                indirect, fn = update
                dst = self._literals.get(row[1])
                rhs = self._literals.get(row[3])
                if (dst is not None and 1 <= dst <= 16000 and rhs is not None
                        and (not indirect or 1 <= rhs <= 16000)):
                    if indirect:
                        rhs = self.goals.get(rhs, -1)
                    self.put(dst, fn(self.goals.get(dst, -1), rhs))
                    return True
        if op not in (FACTS if fact else ACTIONS):
            if self.service is None:
                raise ScriptError("unknown operation or unsupported position", kind="missing-handler")
            return self.service.invoke(self, row, fact)
        a = row[1:]
        if len(a) != WIDTH[op]:
            raise ScriptError(f"expected {WIDTH[op]} operands, received {len(a)}")
        if op in ("true", "false", "disable-self", "do-nothing"):
            if op == "disable-self":
                self.state.disabled.add(self.pc)
            return op != "false"
        register = _REGISTER_OPS.get(op)
        if register is not None:
            left, spec, target = a
            strategic, modifies, flag = register
            # The right operand can fail or report an approximation before the
            # destination is read. Only reuse plain integers parsed by num().
            rhs = self._literals.get(target) if self._fast else None
            operand = _OPERANDS.get(spec) if rhs is not None else None
            if operand is None:
                rhs = self.value(spec, target)
                sign = spec.split(":")[-1]
            else:
                indirect, sign = operand
                if indirect:
                    rhs = self.get(rhs)
            if op == "up-compare-const":
                return compare(self.num(left), sign, rhs)
            if strategic:
                bank = self.sn
                key = self.strategic_key(left)
                old = bank.get(key, 0)
            else:
                bank = self.goals
                cached = self._literals.get(left) if self._fast else None
                key = self.key(left) if cached is None else address(cached)
                old = bank.get(key, -1)
            if modifies:
                if op == "up-modify-goal" and sign == "/" and rhs == 0:
                    # AIREF's fe-break-point example treats this one command
                    # as a failed write. Do not materialize unset goals, abort
                    # the scan, or infer semantics for other division variants.
                    self.state.counters["skipped-goal-division"] += 1
                    self.event("skipped-goal-division", goal=key)
                elif sign in ("/", "z/", "%/", "mod") and rhs == 0 and self.service is not None:
                    self.approximate("math:zero-divisor-preserve")
                else:
                    bank[key] = (flag32 if flag else math32)(old, sign, rhs)
            else:
                if flag and sign in ("<", ">", "<=", ">="):
                    self.approximate("flag:ordered-bitmask")
                    return compare(signed(old & rhs), sign, rhs)
                return (flag_test if flag else compare)(old, sign, rhs)
        elif op == "goal":
            key, target = a
            return self.get(self.key(key)) == self.num(target)
        elif op == "set-goal":
            key, target = a
            self.put(self.key(key), self.num(target))
        elif op == "set-strategic-number":
            key, target = a
            self.sn[self.strategic_key(key)] = self.num(target)
        elif op == "up-get-indirect-goal":
            spec, ref, dest = a
            self.put(self.key(dest), self.get(self.value(spec, ref)))
        elif op == "up-set-indirect-goal":
            spec, ref, tag, target = a
            self.put(self.value(spec, ref), self.value(tag, target))
        elif op == "up-get-rule-id":
            self.put(self.key(a[0]), self.pc)
        elif op in ("up-jump-rule", "up-jump-direct"):
            if self.jumped:
                raise ScriptError("multiple jumps in one action list")
            self.next = self.pc + 1 + self.num(a[0]) if op == "up-jump-rule" else self.value(*a)
            self.jumped = True
        elif op in ("enable-timer", "disable-timer", "up-set-timer"):
            if op == "up-set-timer":
                tag, key, spec, delay = a
                t, period = self.timer(self.value(tag, key)), self.value(spec, delay)
            else:
                t = self.timer(self.num(a[0]))
                period = -1 if op == "disable-timer" else self.num(a[1])
            if period == -1:
                self.state.timers.pop(t, None)
            elif period >= 0:
                self.state.timers[t] = self.ms + period * 1000
            else:
                raise ScriptError("negative timer")
        elif op == "timer-triggered":
            return self.status(self.num(a[0])) == 1
        elif op == "up-timer-status":
            return self.test(self.status(self.num(a[0])), *a[1:])
        elif op == "up-get-timer":
            tag, token, dest = a
            end = self.state.timers.get(self.timer(self.value(tag, token)))
            self.put(self.key(dest), -1 if end is None else end)
        elif op == "up-get-precise-time":
            origin, dest = map(self.num, a)
            self.put(dest, self.ms - (self.get(origin) if origin else 0))
        elif op == "generate-random-number":
            self.state.roll = self.state.random.randint(1, self.num(a[0]))
        elif op in ("game-time", "random-number"):
            return self.test(self.seconds if op == "game-time" else self.state.roll, *a)
        elif op == "player-number":
            return self.seat == self.num(a[0])
        elif op == "up-get-fact":
            key, _param, dest = a
            if key in ("game-time", "0", "random-number"):
                self.put(self.key(dest), self.state.roll if key == "random-number" else self.seconds)
            elif self.service is not None:
                return self.service.invoke(self, row, fact)
            else:
                raise ScriptError(f"unbound fact {key}")
        elif op == "xs-script-call":
            name = self.resolve(a[0]).strip('"')
            self.xs_calls += 1
            if self.xs_calls > 1024:
                raise ScriptError("too many XS calls")
            result = self.state.xs.call(name, self.goals, self.sn)
            self.event("xs", function=name)
            if fact:
                if result is None:
                    raise ScriptError("void XS function used as a fact")
                return bool(result)
        elif op == "up-log-data":
            self.event(op, value=self.value(*a[2:]))
        elif op == "up-change-name":
            self.event(op)
        return True
