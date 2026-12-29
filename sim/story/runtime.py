"""One atomic, deterministic check per integer tick. No world or I/O."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
import operator
from typing import Protocol

from .spec import (MAX_INT, MIN_INT, WRITES, ConditionSpec, StoryError, StorySpec,
                   Target, TriggerSpec, canonical, identifier, integer, require)
from .state import Binding, StoryState, TriggerState, decode_state


class Facts(Protocol):
    """A pure lookup against one immutable world snapshot."""

    def in_area(self, tick: int, target: Target) -> bool: ...


@dataclass(frozen=True, slots=True)
class Budget:
    max_operations: int = 65536
    max_intents: int = 1024

    def __post_init__(self):
        integer(self.max_operations, "/budget/max_operations", 1)
        integer(self.max_intents, "/budget/max_intents", 0)


@dataclass(frozen=True, slots=True)
class Intent:
    binding: Binding
    tick: int
    ordinal: int
    trigger_id: str
    effect_index: int
    target: Target
    op: str = field(init=False, default="signal")

    def __post_init__(self):
        require(type(self.binding) is Binding, "/intent/binding", "expected binding")
        integer(self.tick, "/intent/tick", 0)
        integer(self.ordinal, "/intent/ordinal", 0)
        identifier(self.trigger_id, "/intent/trigger_id")
        integer(self.effect_index, "/intent/effect_index", 0)
        require(type(self.target) is Target, "/intent/target", "expected target")


@dataclass(frozen=True, slots=True)
class Receipt:
    intent: Intent
    accepted: bool
    code: str

    def __post_init__(self):
        require(type(self.intent) is Intent, "/receipt/intent", "expected intent")
        require(type(self.accepted) is bool, "/receipt/accepted", "expected boolean")
        identifier(self.code, "/receipt/code")


@dataclass(frozen=True, slots=True)
class StepResult:
    state: StoryState
    fired: tuple[str, ...]
    intents: tuple[Intent, ...]

    def check_receipts(self, receipts: tuple[Receipt, ...]) -> None:
        """Check correspondence only. Even an accepted receipt does not imply settlement."""
        require(type(receipts) is tuple and len(receipts) == len(self.intents),
                "/receipts", "expected one receipt per intent", "STORY_RECEIPT")
        for i, receipt in enumerate(receipts):
            require(type(receipt) is Receipt and receipt.intent == self.intents[i],
                    f"/receipts/{i}", "intent mismatch", "STORY_RECEIPT")


_COMPARE = {"==": operator.eq, "!=": operator.ne, "<": operator.lt, "<=": operator.le,
            ">": operator.gt, ">=": operator.ge}


def _arithmetic(op, left, right, path):
    if op == "set":
        value = right
    elif op == "add":
        value = left + right
    elif op == "sub":
        value = left - right
    elif op == "mul":
        value = left * right
    elif op in ("div", "mod"):
        require(right != 0, path, "zero divisor", "STORY_DIV_ZERO")
        # Truncate toward zero, without a float conversion even at the i64 limits.
        quotient = abs(left) // abs(right)
        if (left < 0) != (right < 0):
            quotient = -quotient
        value = quotient if op == "div" else left - quotient * right
    else:
        raise StoryError("STORY_UNKNOWN_EFFECT", path, op)
    require(MIN_INT <= value <= MAX_INT, path, "integer overflow", "STORY_OVERFLOW")
    return value


class _Cycle:
    """Private scratch data. Commit by returning a new snapshot only after the last effect."""

    def __init__(self, state, tick, budget, facts):
        self.binding = state.binding
        self.tick = tick
        self.budget = budget
        self.facts = facts
        self.operations = 0
        self.values = dict(state.variables)
        self.triggers = {}
        self.intents = []
        self.fired = []
        # Accrue the preceding active interval before any same-tick close/pause.
        for t in state.triggers:
            if t.starts_at is not None and t.starts_at < tick:
                t = replace(t, elapsed=t.elapsed + 1)
            self.triggers[t.id] = t

    def charge(self, path):
        self.operations += 1
        require(self.operations <= self.budget.max_operations, path,
                "operation budget exceeded", "STORY_BUDGET")

    def operand(self, value):
        return self.values[value] if type(value) is str else value

    def test(self, condition: ConditionSpec, elapsed: int, path: str) -> bool:
        self.charge(path)
        op, args = condition.op, condition.args
        if op == "always":
            return True
        if op == "init":
            return self.tick == 0
        if op == "timer":
            return elapsed >= args[0]
        if op == "compare":
            name, cmp, value = args
            return _COMPARE[cmp](self.values[name], self.operand(value))
        if op == "in_area":
            require(self.facts is not None, path, "missing fact provider", "STORY_FACT")
            try:
                answer = self.facts.in_area(self.tick, args[0])
            except Exception as exc:
                raise StoryError("STORY_FACT", path, "fact unavailable") from exc
            require(type(answer) is bool, path, "expected boolean fact", "STORY_FACT")
            return answer
        if op == "not":
            return not self.test(args[0], elapsed, path + "/args/0")
        if op in ("and", "or"):
            combine = all if op == "and" else any
            return combine(self.test(c, elapsed, f"{path}/args/{i}") for i, c in enumerate(args))
        raise StoryError("STORY_UNKNOWN_CONDITION", path, op)

    def apply(self, program, name, index, effect):
        path = f"/triggers/{name}/effects/{index}"
        self.charge(path)
        op, args = effect.op, effect.args
        if op in WRITES:
            key, value = args
            self.values[key] = _arithmetic(op, self.values[key], self.operand(value), path)
        elif op == "signal":
            require(len(self.intents) < self.budget.max_intents, path,
                    "intent budget exceeded", "STORY_BUDGET")
            self.intents.append(Intent(self.binding, self.tick, len(self.intents), name,
                                       index, args[0]))
        elif op == "deactivate":
            key, = args
            self.triggers[key] = replace(self.triggers[key], starts_at=None)
        elif op == "activate":
            key, delay, mode = args
            target = self.triggers[key]
            if target.starts_at is not None or target.count == program[key].max_fires:
                return
            start = self.tick + max(1, delay)
            require(start <= MAX_INT, path, "activation tick overflow", "STORY_OVERFLOW")
            self.triggers[key] = replace(target, starts_at=start,
                                         elapsed=0 if mode == "restart" else target.elapsed)
        else:
            raise StoryError("STORY_UNKNOWN_EFFECT", path, op)

    def run(self, program: dict[str, TriggerSpec]) -> StepResult:
        for name, spec in program.items():
            path = f"/triggers/{name}"
            self.charge(path)
            t = self.triggers[name]
            if t.starts_at is None or t.starts_at > self.tick:
                continue
            if t.last_fire is not None and self.tick - t.last_fire < spec.cooldown:
                continue
            if not self.test(spec.condition, t.elapsed, path + "/condition"):
                continue

            self.fired.append(name)
            count = t.count + 1
            self.triggers[name] = replace(t, elapsed=0, count=count, last_fire=self.tick,
                                          starts_at=None if count == spec.max_fires else t.starts_at)
            for i, effect in enumerate(spec.effects):
                self.apply(program, name, i, effect)

        state = StoryState(self.binding, self.tick, tuple(self.values.items()),
                           tuple(self.triggers.values()))
        return StepResult(state, tuple(self.fired), tuple(self.intents))


@dataclass(frozen=True, slots=True)
class StoryRuntime:
    program: StorySpec
    binding: Binding
    budget: Budget = Budget()
    _order: tuple[TriggerSpec, ...] = field(init=False, repr=False)

    def __post_init__(self):
        require(type(self.program) is StorySpec, "/program", "expected story program")
        require(type(self.binding) is Binding and self.binding.program_digest == self.program.program_digest,
                "/binding", "program digest mismatch", "STORY_BINDING")
        require(type(self.budget) is Budget, "/budget", "expected budget")
        order = sorted(self.program.triggers, key=lambda t: (t.execution_order, t.id))
        object.__setattr__(self, "_order", tuple(order))

    def initial(self) -> StoryState:
        triggers = tuple(TriggerState(t.id, 0 if t.enabled else None) for t in self._order)
        return StoryState(self.binding, -1, self.program.variables, triggers)

    def _check(self, state):
        require(type(state) is StoryState, "/", "expected state")
        require(state.binding == self.binding, "/binding", "input mismatch", "STORY_BINDING")
        if state.tick == -1:
            require(state == self.initial(), "/", "invalid pre-initialization state")
            return
        require(tuple(k for k, _ in state.variables) == tuple(k for k, _ in self.program.variables),
                "/variables", "variable names or order differ")
        require(len(state.triggers) == len(self._order), "/triggers", "wrong number of triggers")
        for i, (t, spec) in enumerate(zip(state.triggers, self._order)):
            path = f"/triggers/{i}"
            require(t.id == spec.id, path, "trigger ID or order differs")
            require(t.count <= spec.max_fires, path, "fire limit exceeded")
            if t.count == spec.max_fires:
                require(t.starts_at is None and t.elapsed == 0, path, "exhausted trigger enabled")
            if t.last_fire is not None:
                earliest = (t.count - 1) * max(1, spec.cooldown)
                require(earliest <= t.last_fire <= state.tick, path, "impossible last fire tick")
            since_fire = state.tick - (t.last_fire or 0)
            require(t.elapsed <= since_fire, path, "impossible elapsed time")
            if t.starts_at is not None:
                require(t.elapsed >= min(since_fire, state.tick - t.starts_at), path,
                        "missing active time")

    def step(self, state: StoryState, tick: int, facts: Facts | None = None) -> StepResult:
        self._check(state)
        integer(tick, "/tick", 0)
        require(tick == state.tick + 1, "/tick", "expected next tick", "STORY_TICK")
        return _Cycle(state, tick, self.budget, facts).run({t.id: t for t in self._order})

    def save(self, state: StoryState) -> bytes:
        self._check(state)
        return canonical(state)

    def restore(self, raw: bytes) -> StoryState:
        state = decode_state(raw)
        self._check(state)
        return state

    def fork(self, state: StoryState) -> StoryState:
        self._check(state)
        return replace(state)  # All nested records are immutable.
