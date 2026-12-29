"""Decode original v1 program fixtures, independently of any scenario format."""
import json

from .spec import (MAX_DEPTH, MAX_NODES, MAX_TRIGGERS, MAX_VARIABLES, ConditionSpec,
                   EffectSpec, StoryError, StorySpec, Target, TriggerSpec, require)


def _unique(pairs):
    result = {}
    for name, value in pairs:
        require(name not in result, "/", "duplicate key")
        result[name] = value
    return result


def _array(value, path):
    require(type(value) is list, path, "expected array")
    return value


def _instruction(data, cls, depth=1):
    require(depth <= MAX_DEPTH, "/condition", "condition nesting too deep", "STORY_BUDGET")
    require(type(data) is dict and data.keys() == {"op", "args"}, "/instruction",
            "expected op and args")
    op = data["op"]
    args = _array(data["args"], "/instruction/args")
    if op in ("and", "or", "not") and cls is ConditionSpec:
        args = [_instruction(child, cls, depth + 1) for child in args]
    elif op in ("in_area", "signal") and len(args) == 1:
        args = [Target(**args[0])]
    return cls(op, tuple(args))


def _trigger(data):
    require(type(data) is dict, "/triggers", "expected trigger object")
    condition = _instruction(data.pop("condition"), ConditionSpec)
    effects = _array(data.pop("effects"), "/effects")
    require(len(effects) <= MAX_NODES, "/effects", "too many effects", "STORY_BUDGET")
    return TriggerSpec(**data, condition=condition,
                       effects=tuple(_instruction(e, EffectSpec) for e in effects))


def load_program(raw: bytes) -> StorySpec:
    """Accept UTF-8 JSON. Digest the validated, default-expanded program."""
    require(type(raw) is bytes, "/", "expected bytes")
    require(len(raw) <= 16 * 1024 * 1024, "/", "program too large", "STORY_BUDGET")
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        require(type(data) is dict and data.keys() == {"schema", "variables", "triggers"},
                "/", "expected schema, variables and triggers")
        variables = _array(data["variables"], "/variables")
        triggers = _array(data["triggers"], "/triggers")
        require(len(variables) <= MAX_VARIABLES and len(triggers) <= MAX_TRIGGERS,
                "/", "program too large", "STORY_BUDGET")
        return StorySpec(tuple(tuple(_array(p, "/variables")) for p in variables),
                         tuple(_trigger(t) for t in triggers), data["schema"])
    except StoryError:
        raise
    except (TypeError, KeyError, ValueError, RecursionError) as exc:
        raise StoryError("STORY_INVALID", "/", "malformed program") from exc
