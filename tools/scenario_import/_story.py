"""Read DE trigger envelopes and spatial anchors without evaluating any instruction."""
from dataclasses import dataclass, field
from hashlib import sha256

import tools.scenario_ir as ir

from ._binary import Reader, ScenarioImportError
from ._metadata import Evidence


@dataclass
class Story:
    variable_count: int = 0
    areas: list[ir.AreaSpec] = field(default_factory=list)
    timers: list[tuple[int, int, int]] = field(default_factory=list)
    research: list[tuple[int, int, int, int]] = field(default_factory=list)
    tasks: list[tuple[int, int, int, int]] = field(default_factory=list)
    selections: list[tuple[int, int, tuple[int, ...]]] = field(default_factory=list)

    def rectangle(self, ref, coords, grid, evidence):
        if coords == (-1,) * 4:
            return
        x1, y1, x2, y2 = coords
        if not (0 <= x1 <= x2 < grid.width and 0 <= y1 <= y2 < grid.height):
            evidence.note("TRIGGER_AREA", "/areas", "Unresolved trigger rectangle", ir.SCOPES[1:])
            return
        if len(self.areas) >= ir.DEFAULT_LIMITS.max_areas:
            raise ScenarioImportError("COUNT_LIMIT")
        self.areas.append(ir.AreaSpec(ref, "rect", (x1, y1, x2 + 1, y2 + 1)))


def _order(r, n):
    if set(r.unpack(f"{n}I")) != set(range(n)):
        raise ScenarioImportError("DISPLAY_ORDER")


def _files(r, evidence):
    evidence.dependency("xs.path", r.string())
    evidence.dependency("xs.content", r.string("i"))
    has_ai = r.count(1)
    r.take(4)
    if has_ai:
        for i in range(r.count(r.limits.max_files)):
            evidence.dependency(f"ai.file.{i}.name", r.string("i"))
            evidence.dependency(f"ai.file.{i}.content", r.string("i"))
    if r.pos != len(r.data):
        raise ScenarioImportError("TRAILING_BYTES")


def read_story(r: Reader, total: int, grid: ir.MapSpec, evidence: Evidence):
    start = r.pos
    if r.one("d") != 2.6:
        raise ScenarioImportError("TRIGGER_VERSION")
    r.take(1)
    r.expect(total, "i")
    meta = Story()
    conditions = effects = selections = 0
    for t in range(total):
        r.take(26)  # flags, string table references, objective order
        for _ in range(3):
            r.string("i")
        count = r.count(r.limits.max_instructions - effects - conditions, "i")
        effects += count
        for i in range(count):
            e = r.unpack("54i")
            if e[1] != 52:
                raise ScenarioImportError("EFFECT_LAYOUT")
            message = r.string("i")
            r.string("i")  # sound
            if not -1 <= e[6] <= r.limits.max_selections - selections:
                raise ScenarioImportError("COUNT_LIMIT")
            if e[6] > 0:
                selections += e[6]
                meta.selections.append((t, i, r.unpack(f"{e[6]}i")))
            if e[0] == 55:
                evidence.dependency(f"xs.effect.{t}.{i}", message, explicit=True)
            if e[0] == 2:
                meta.research.append((t, i, e[9], e[11]))
            if e[0] == 12 and e[16:18] != (-1, -1):
                if 0 <= e[16] < grid.width and 0 <= e[17] < grid.height:
                    meta.tasks.append((t, i, e[16], e[17]))
                else:
                    evidence.note("TRIGGER_TARGET", "/story", "Unresolved task tile", ir.SCOPES[1:])
            meta.rectangle(f"trigger.{t}.effect.{i}", e[18:22], grid, evidence)
        _order(r, count)
        count = r.count(r.limits.max_instructions - effects - conditions, "i")
        conditions += count
        for i in range(count):
            c = r.unpack("29i")
            if c[1] != 27:
                raise ScenarioImportError("CONDITION_LAYOUT")
            function = r.string("i")
            evidence.dependency(f"xs.condition.{t}.{i}", function, explicit=c[0] == 25)
            if c[0] == 10:
                meta.timers.append((t, i, c[9]))
            meta.rectangle(f"trigger.{t}.condition.{i}", c[11:15], grid, evidence)
        _order(r, count)
    _order(r, total)
    r.take(1028)
    meta.variable_count = r.count(r.limits.max_instructions)
    for _ in range(meta.variable_count):
        r.take(4)
        r.string("i")
    r.take(9)
    digest = sha256(r.data[start:r.pos]).hexdigest()
    _files(r, evidence)
    if any(key.startswith("ai.") for key, _ in evidence.dependencies):
        evidence.note("AI_DEPENDENCY", "/players", "AI dependencies were not executed", ir.SCOPES[1:])
    xs = evidence.xs_digest()
    if xs:
        evidence.note("XS_DEPENDENCY", "/story/has_xs", "XS dependency was not evaluated", ir.SCOPES[1:])
    if not (total or meta.variable_count or xs):
        return None, meta
    evidence.note("OPENING_UNKNOWN", "/story", "Trigger and script effects not applied", ir.SCOPES[1:])
    evidence.note("STORY_METADATA", "/story/program_state", "No executable program",
                  ir.SCOPES[2:], "UNSUPPORTED")
    return ir.StoryDescriptor("aoe2de.triggers", "2.6", total, conditions, effects, bool(xs),
                              "unknown", "metadata_only", digest, xs), meta
