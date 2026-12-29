"""Immutable story v1 instructions. All times are integer ticks."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import re
from typing import Iterator

PROGRAM_SCHEMA = "sim.story.v1"
MIN_INT = -(1 << 63)
MAX_INT = (1 << 63) - 1
MAX_TRIGGERS = 4096
MAX_VARIABLES = 4096
MAX_NODES = 65536
MAX_DEPTH = 32
IDENTIFIER = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,127}")
COMPARISONS = ("==", "!=", "<", "<=", ">", ">=")
WRITES = ("set", "add", "sub", "mul", "div", "mod")
_CONDITIONS = {"always": 0, "init": 0, "timer": 1, "compare": 3, "and": None,
               "or": None, "not": 1, "in_area": 1}
_EFFECTS = {**dict.fromkeys(WRITES, 2), "activate": 3, "deactivate": 1, "signal": 1}


class StoryError(ValueError):
    def __init__(self, code: str, path: str, message: str):
        self.code = code
        self.path = path
        super().__init__(f"{code} {path}: {message}")


def require(ok, path, message, code="STORY_INVALID"):
    if not ok:
        raise StoryError(code, path, message)


def integer(value, path, minimum=MIN_INT, maximum=MAX_INT):
    require(type(value) is int and minimum <= value <= maximum, path,
            f"expected integer in [{minimum}, {maximum}]")


def identifier(value, path):
    require(type(value) is str and IDENTIFIER.fullmatch(value), path, "expected identifier")


def canonical(record) -> bytes:
    return json.dumps(asdict(record), sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")


def check_variables(values):
    require(type(values) is tuple, "/variables", "expected tuple")
    require(len(values) <= MAX_VARIABLES, "/variables", "too many variables", "STORY_BUDGET")
    seen = set()
    for i, pair in enumerate(values):
        path = f"/variables/{i}"
        require(type(pair) is tuple and len(pair) == 2, path, "expected (name, value)")
        name, value = pair
        identifier(name, path + "/0")
        require(name not in seen, path, "duplicate variable")
        seen.add(name)
        integer(value, path + "/1")
    return seen


@dataclass(frozen=True, slots=True)
class Target:
    ref: str
    area: str
    seat: int

    def __post_init__(self):
        identifier(self.ref, "/target/ref")
        identifier(self.area, "/target/area")
        integer(self.seat, "/target/seat", 1)


def _check_args(op, args, arities, kind):
    path = "/" + kind
    if type(op) is not str or op not in arities:
        label = repr(op[:128]) if type(op) is str else "non-string"
        raise StoryError("STORY_UNKNOWN_" + kind.upper(), path + "/op", f"unknown {kind} {label}")
    require(type(args) is tuple, path + "/args", "expected tuple")
    arity = arities[op]
    require(len(args) == arity if arity is not None else len(args) >= 2,
            path + "/args", f"wrong number of arguments for {op}")


def _operand(value, path):
    if type(value) is str:
        identifier(value, path)
    else:
        integer(value, path)


@dataclass(frozen=True, slots=True)
class ConditionSpec:
    op: str
    args: tuple = ()

    def __post_init__(self):
        _check_args(self.op, self.args, _CONDITIONS, "condition")
        path = "/condition/args"
        if self.op in ("and", "or", "not"):
            require(all(type(c) is ConditionSpec for c in self.args), path, "expected conditions")
        elif self.op == "timer":
            integer(self.args[0], path + "/0", 0)
        elif self.op == "compare":
            name, op, value = self.args
            identifier(name, path + "/0")
            require(type(op) is str and op in COMPARISONS, path + "/1", "unknown comparison")
            _operand(value, path + "/2")
        elif self.op == "in_area":
            require(type(self.args[0]) is Target, path, "expected target")


@dataclass(frozen=True, slots=True)
class EffectSpec:
    op: str
    args: tuple

    def __post_init__(self):
        _check_args(self.op, self.args, _EFFECTS, "effect")
        path = "/effect/args"
        if self.op == "signal":
            require(type(self.args[0]) is Target, path, "expected target")
            return
        identifier(self.args[0], path + "/0")
        if self.op == "activate":
            integer(self.args[1], path + "/1", 0)
            mode = self.args[2]
            require(type(mode) is str and mode in ("restart", "resume"), path + "/2",
                    "expected restart or resume")
        elif self.op in WRITES:
            value = self.args[1]
            _operand(value, path + "/1")
            require(self.op not in ("div", "mod") or value != 0, path + "/1",
                    "zero divisor", "STORY_DIV_ZERO")


@dataclass(frozen=True, slots=True)
class TriggerSpec:
    id: str
    execution_order: int
    display_order: int
    condition: ConditionSpec
    effects: tuple[EffectSpec, ...]
    enabled: bool = True
    max_fires: int = 1
    cooldown: int = 0

    def __post_init__(self):
        identifier(self.id, "/trigger/id")
        integer(self.execution_order, "/trigger/execution_order", 0)
        integer(self.display_order, "/trigger/display_order", 0)
        require(type(self.enabled) is bool, "/trigger/enabled", "expected boolean")
        integer(self.max_fires, "/trigger/max_fires", 1)
        integer(self.cooldown, "/trigger/cooldown", 0)
        require(type(self.condition) is ConditionSpec, "/trigger/condition", "expected condition")
        require(type(self.effects) is tuple and self.effects
                and all(type(e) is EffectSpec for e in self.effects),
                "/trigger/effects", "expected nonempty tuple of effects")


def _conditions(condition, path, depth=1):
    require(depth <= MAX_DEPTH, path, "condition nesting too deep", "STORY_BUDGET")
    yield path, condition
    if condition.op in ("and", "or", "not"):
        for i, child in enumerate(condition.args):
            yield from _conditions(child, f"{path}/args/{i}", depth + 1)


@dataclass(frozen=True, slots=True)
class StorySpec:
    variables: tuple[tuple[str, int], ...]
    triggers: tuple[TriggerSpec, ...]
    schema: str = PROGRAM_SCHEMA

    def __post_init__(self):
        require(type(self.schema) is str and self.schema == PROGRAM_SCHEMA, "/schema", "wrong schema")
        variables = check_variables(self.variables)
        require(type(self.triggers) is tuple, "/triggers", "expected tuple")
        require(len(self.triggers) <= MAX_TRIGGERS, "/triggers", "too many triggers", "STORY_BUDGET")
        ids = set()
        for i, trigger in enumerate(self.triggers):
            path = f"/triggers/{i}"
            require(type(trigger) is TriggerSpec, path, "expected trigger")
            require(trigger.id not in ids, path + "/id", "duplicate trigger")
            ids.add(trigger.id)

        for count, (path, instruction) in enumerate(self.instructions(), 1):
            require(count <= MAX_NODES, path, "too many instructions", "STORY_BUDGET")
            op, args = instruction.op, instruction.args
            if op in ("activate", "deactivate"):
                require(args[0] in ids, path + "/args/0", "unknown trigger", "STORY_REF")
            elif op == "compare" or op in WRITES:
                for index in (0, len(args) - 1):
                    if type(args[index]) is str:
                        require(args[index] in variables, f"{path}/args/{index}",
                                "unknown variable", "STORY_REF")

    def instructions(self) -> Iterator[tuple[str, ConditionSpec | EffectSpec]]:
        """Walk every node in source order, including short-circuited branches."""
        for i, trigger in enumerate(self.triggers):
            path = f"/triggers/{i}"
            yield from _conditions(trigger.condition, path + "/condition")
            for j, effect in enumerate(trigger.effects):
                yield f"{path}/effects/{j}", effect

    @property
    def program_digest(self) -> str:
        return sha256(canonical(self)).hexdigest()
