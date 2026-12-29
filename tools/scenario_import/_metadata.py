"""Immutable source details without free text or executable payloads."""
from dataclasses import dataclass
from hashlib import sha256

import tools.scenario_ir as ir


@dataclass(frozen=True, slots=True)
class PlayerOptions:
    player_id: int
    architecture: int
    lock_civ: int
    ai_type: int
    color: int
    starting_age: int
    allied_victory: int
    initial_view: tuple[int, int]
    disabled_buildings: tuple[int, ...]
    ore: int
    trade_goods: int


@dataclass(frozen=True, slots=True)
class Victory:
    conquest: int
    ruins: int
    relics: int
    discovery: int
    explored_percent: int
    gold: int
    require_all: int
    mode: int
    score: int
    tenths_of_year: int


@dataclass(frozen=True, slots=True)
class SourceDetails:
    victory: Victory
    players: tuple[PlayerOptions, ...]
    lock_teams: int
    choose_teams: int
    random_start: int
    max_teams: int
    combat_mode: int
    naval_mode: int
    all_techs: int
    secondary_mode: int
    secondary_modes: int
    variable_count: int
    # Per-instruction metadata. Indices are in file order, starting at zero.
    timers_s: tuple[tuple[int, int, int], ...]
    research_effects: tuple[tuple[int, int, int, int], ...]
    task_tiles: tuple[tuple[int, int, int, int], ...]
    selected_object_ids: tuple[tuple[int, int, tuple[int, ...]], ...]
    dependencies: tuple[tuple[str, str], ...]


class Evidence:
    def __init__(self):
        self.issues: set[ir.CompatibilityIssue] = set()
        self.dependencies: list[tuple[str, str]] = []

    def note(self, code, path, message, scopes=ir.SCOPES, status="BLOCKED"):
        self.issues.add(ir.CompatibilityIssue("parser", code, path, status, scopes, message))

    def dependency(self, key: str, payload: bytes, *, explicit=False):
        if explicit or payload.rstrip(b"\0"):
            self.dependencies.append((key, sha256(payload).hexdigest()))

    def xs_digest(self) -> str | None:
        entries = [f"{k}={v}" for k, v in self.dependencies if k.startswith("xs.")]
        return sha256("\n".join(entries).encode("ascii")).hexdigest() if entries else None
