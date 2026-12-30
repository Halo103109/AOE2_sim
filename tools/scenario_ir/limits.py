"""Tool limits, independent of the engine's session budget."""
from dataclasses import dataclass, fields


@dataclass(frozen=True, slots=True)
class IRLimits:
    max_bytes: int = 67_108_864
    max_cells: int = 4_194_304
    max_players: int = 64
    max_entities: int = 32_768
    max_resources: int = 32_768
    max_total_objects: int = 65_536
    max_areas: int = 4_096
    max_orders: int = 32_768
    max_relations: int = 4_096
    max_techs_per_player: int = 4_096
    max_string_length: int = 4_096
    max_depth: int = 48
    max_issues: int = 256

    def __post_init__(self):
        for field in fields(self):
            value = getattr(self, field.name)
            if type(value) is not int or value < 1:
                raise ValueError(field.name)


DEFAULT_LIMITS = IRLimits()
