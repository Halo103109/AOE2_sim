"""Identity, immutable per-run data and the canonical v1 save format."""
from __future__ import annotations

from dataclasses import dataclass
import json
import re

from .spec import (MAX_TRIGGERS, MAX_VARIABLES, StoryError, canonical, check_variables,
                   identifier, integer, require)

STATE_SCHEMA = "sim.story_state.v1"
MAX_SAVE_BYTES = 4 * 1024 * 1024
_DIGEST = re.compile("[a-f0-9]{64}")


@dataclass(frozen=True, slots=True)
class Binding:
    scenario_digest: str
    program_digest: str
    manifest_digest: str | None
    contract_version: str
    context_id: str

    def __post_init__(self):
        for name in ("scenario_digest", "program_digest", "manifest_digest"):
            digest = getattr(self, name)
            if name == "manifest_digest" and digest is None:
                continue
            require(type(digest) is str and _DIGEST.fullmatch(digest), "/binding/" + name,
                    "expected lowercase SHA-256")
        identifier(self.contract_version, "/binding/contract_version")
        identifier(self.context_id, "/binding/context_id")


@dataclass(frozen=True, slots=True)
class TriggerState:
    id: str
    starts_at: int | None
    elapsed: int = 0
    count: int = 0
    last_fire: int | None = None

    def __post_init__(self):
        identifier(self.id, "/trigger/id")
        if self.starts_at is not None:
            integer(self.starts_at, "/trigger/starts_at", 0)
        integer(self.elapsed, "/trigger/elapsed", 0)
        integer(self.count, "/trigger/count", 0)
        if self.last_fire is not None:
            integer(self.last_fire, "/trigger/last_fire", 0)
        require((self.count == 0) == (self.last_fire is None), "/trigger/last_fire",
                "inconsistent fire count")


@dataclass(frozen=True, slots=True)
class StoryState:
    binding: Binding
    tick: int
    variables: tuple[tuple[str, int], ...]
    triggers: tuple[TriggerState, ...]
    schema: str = STATE_SCHEMA

    def __post_init__(self):
        require(type(self.schema) is str and self.schema == STATE_SCHEMA, "/schema", "wrong schema")
        require(type(self.binding) is Binding, "/binding", "expected binding")
        integer(self.tick, "/tick", -1)
        check_variables(self.variables)
        require(type(self.triggers) is tuple and len(self.triggers) <= MAX_TRIGGERS
                and all(type(t) is TriggerState for t in self.triggers),
                "/triggers", "invalid trigger states")


def decode_state(raw: bytes) -> StoryState:
    require(type(raw) is bytes, "/", "expected bytes")
    require(len(raw) <= MAX_SAVE_BYTES, "/", "save too large", "STORY_BUDGET")
    try:
        data = json.loads(raw.decode("utf-8"))
        for name, limit in (("variables", MAX_VARIABLES), ("triggers", MAX_TRIGGERS)):
            require(type(data[name]) is list, "/" + name, "expected array", "STORY_SAVE")
            require(len(data[name]) <= limit, "/" + name, "too many entries", "STORY_BUDGET")
        state = StoryState(
            binding=Binding(**data["binding"]), tick=data["tick"], schema=data["schema"],
            variables=tuple(tuple(pair) for pair in data["variables"]),
            triggers=tuple(TriggerState(**t) for t in data["triggers"]),
        )
    except StoryError:
        raise
    except (TypeError, ValueError, KeyError, RecursionError) as exc:
        raise StoryError("STORY_SAVE", "/", "invalid save") from exc
    # Also rejects duplicate keys, omitted defaults, extra fields and alternate encodings.
    require(canonical(state) == raw, "/", "noncanonical save", "STORY_SAVE")
    return state
