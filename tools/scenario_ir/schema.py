"""Immutable scenario records. Accept inputs only through require_valid or loads."""
from dataclasses import dataclass, fields
from typing import Literal

SCHEMA = "sim.scenario_ir.v1"

Point = tuple[float, float]
Bounds = tuple[int, int, int, int]
EntityRef = AreaRef = Digest = str


class ScenarioIRError(ValueError):
    pass


class ScenarioReferenceError(ScenarioIRError):
    def __init__(self, code, ref):
        self.code = code
        super().__init__(f"{code}: {ref!r}")


class ScenarioCompatibilityError(ScenarioIRError):
    def __init__(self, message, code="IR_VALUE_INVALID"):
        self.code = code
        super().__init__(message)


class Record:
    __slots__ = ()

    def __post_init__(self):
        # Public direct constructors never retain mutable nested containers.
        def check(item):
            if type(item) is tuple:
                for part in item:
                    check(part)
            elif type(item) not in (int, str, float, bool, type(None)) and not isinstance(item, Record):
                raise ScenarioIRError("expected immutable field value")

        for field in fields(self):
            check(getattr(self, field.name))


@dataclass(frozen=True, slots=True)
class ScenarioIdentity(Record):
    family_id: str
    scenario_id: str
    variant_id: str
    parent_digest: Digest | None
    initial_state: Literal["synthetic", "authored_initial", "playable_initial"]


@dataclass(frozen=True, slots=True)
class ScenarioSettings(Record):
    victory: Literal["sandbox", "conquest", "last_standing", "story", "source_other", "unknown"]
    source_limit_s: float | None


@dataclass(frozen=True, slots=True)
class MapSpec(Record):
    width: int
    height: int
    coordinate_system: Literal["xy_top_left_v1"]
    terrain_namespace: Literal["sim.grid.v1", "aoe2de.terrain"]
    terrain: tuple[tuple[str | int, ...], ...]
    heights: tuple[tuple[int, ...], ...]


@dataclass(frozen=True, slots=True)
class TypeRef(Record):
    namespace: Literal["sim.unit", "sim.building", "sim.civ", "sim.tech", "sim.resource",
                       "aoe2de.unit", "aoe2de.civ", "aoe2de.tech"]
    value: str | int


@dataclass(frozen=True, slots=True)
class ResourceStock(Record):
    food: int
    wood: int
    gold: int
    stone: int


@dataclass(frozen=True, slots=True)
class PlayerSpec(Record):
    id: int
    team: int | None
    civ: TypeRef | None
    age: int
    stock: ResourceStock
    pop_cap: int
    techs: tuple[TypeRef, ...]
    control: Literal["unspecified", "human", "ai", "idle"]
    lifecycle: Literal["active", "dormant"]
    facing: int
    disabled_units: tuple[TypeRef, ...] = ()
    disabled_techs: tuple[TypeRef, ...] = ()


@dataclass(frozen=True, slots=True)
class EntitySpec(Record):
    ref: EntityRef
    source_object_id: int | None
    category: Literal["unit", "building", "gaia", "unclassified"]
    owner: int | None
    type: TypeRef
    pos: Point
    hp: float | None
    facing: float | None
    construction: Literal["complete", "foundation", "unknown"]
    garrisoned_in: EntityRef | None
    source_state: int | None = None
    source_z: float | None = None


@dataclass(frozen=True, slots=True)
class ResourceSpec(Record):
    ref: EntityRef
    source_object_id: int | None
    kind: Literal["food", "wood", "gold", "stone"]
    pos: Point
    amount: int
    medium: Literal["land", "water"]
    blocks: bool
    source_type: TypeRef | None
    creation: Literal["standalone", "generated_by_entity"]
    generated_by: EntityRef | None


@dataclass(frozen=True, slots=True)
class RelationSpec(Record):
    source: int
    target: int
    stance: Literal["ally", "neutral", "enemy", "truce"]
    shared_vision: bool


@dataclass(frozen=True, slots=True)
class AreaSpec(Record):
    ref: AreaRef
    shape: Literal["rect"]
    bounds: Bounds


@dataclass(frozen=True, slots=True)
class OrderTarget(Record):
    kind: Literal["entity", "resource", "player"]
    ref: EntityRef | None = None
    id: int | None = None


@dataclass(frozen=True, slots=True)
class InitialOrderSpec(Record):
    owner: int
    actor: EntityRef
    verb: Literal["move", "attack", "gather", "idle"]
    target: OrderTarget | None
    point: Point | None
    item: str


@dataclass(frozen=True, slots=True)
class StoryDescriptor(Record):
    format: Literal["aoe2de.triggers", "sim.story.v1"]
    format_version: str
    trigger_count: int
    condition_count: int
    effect_count: int
    has_xs: bool
    affects_initial_state: Literal["yes", "no", "unknown"]
    program_state: Literal["metadata_only", "available", "partial", "unsupported"]
    program_digest: Digest | None
    dependency_digest: Digest | None


@dataclass(frozen=True, slots=True)
class ScenarioSpec(Record):
    schema: str
    identity: ScenarioIdentity
    seed: int
    hz: int
    settings: ScenarioSettings
    map: MapSpec
    players: tuple[PlayerSpec, ...]
    entities: tuple[EntitySpec, ...]
    resources: tuple[ResourceSpec, ...]
    relations: tuple[RelationSpec, ...]
    areas: tuple[AreaSpec, ...]
    initial_orders: tuple[InitialOrderSpec, ...]
    story: StoryDescriptor | None
