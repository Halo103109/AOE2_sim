"""DE 1.46 single-scenario conversion to the public Rev.2 contract."""
from dataclasses import dataclass
import math
import struct

import tools.scenario_ir as ir

from ._binary import Reader, ScenarioImportError, envelope
from ._metadata import Evidence, PlayerOptions, SourceDetails, Victory
from ._story import read_story


def _players(r, count, evidence):
    r.take(4)  # next object ID
    if r.take(4) != struct.pack("<f", 1.46):
        raise ScenarioImportError("DATA_VERSION")
    r.take(16 * (256 + 4))  # tribe names, string table references
    slots = [r.unpack("5I") for _ in range(16)]
    if (not count or any(a > 1 or human > 1 for a, human, *_ in slots)
            or sum(s[0] for s in slots[:8]) != count or any(s[0] for s in slots[9:])):
        raise ScenarioImportError("PLAYER_LAYOUT")
    locks = r.unpack("16I")
    r.take(9)
    r.string()
    r.take(6 * 4)
    for _ in range(10):  # messages, cinematics, bitmap name
        r.string()
    r.expect(3)
    if r.unpack("Ii") != (0, 0):
        raise ScenarioImportError("BITMAP_UNSUPPORTED")
    r.take(2)
    for _ in range(32):
        r.string()
    # The ninth slot is Gaia, the remaining seven are reserved.
    names = [f"ai.player.{i}" for i in range(1, 9)] + ["ai.player.0"]
    names.extend(f"ai.reserved.{i}" for i in range(7))
    for key in names:
        evidence.dependency(f"{key}.name", r.string())
    for key in names:
        r.take(8)
        evidence.dependency(f"{key}.content", r.string("i"))
    ai_types = r.unpack("16B")
    r.expect(-99, "i")
    resources = [r.unpack("7i") for _ in range(16)]
    return slots, locks, ai_types, resources


def _disabled(r):
    result = []
    for count in r.unpack("16I"):
        if count > r.limits.max_disabled:
            raise ScenarioImportError("COUNT_LIMIT")
        result.append(r.unpack(f"{count}I"))
    return result


def _map(r: Reader, evidence: Evidence):
    for _ in range(2):
        r.expect(b"\x60\x0a", "2s")
        r.string()
    r.expect(b"\x60\x0a", "2s")
    evidence.dependency("xs.name", r.string())
    if any(r.unpack("BB")):
        evidence.note("MOVEMENT_FLAGS", "/settings", "Source movement or drop-off rules unresolved")
    views = [r.unpack("ii") for _ in range(16)]  # Gaia first
    if r.one("B"):
        evidence.note("COOP_LOCK", "/relations", "Co-op alliance lock is not represented")
    r.take(4)  # AI map type
    caps = r.unpack("16I")
    secondary = r.unpack("II")
    r.take(5)
    width, height = r.unpack("ii")
    if (not 1 <= width <= r.limits.max_side or not 1 <= height <= r.limits.max_side
            or width * height > r.limits.max_cells):
        raise ScenarioImportError("MAP_LIMIT")
    # Source i = x + width*y. Unproject the diamond onto the logical grid.
    terrain, heights = [], []
    has_layers = False
    for _ in range(height):
        row = r.take(7 * width)
        terrain.append(tuple(row[0::7]))
        heights.append(tuple(row[1::7]))
        has_layers |= any(layer != -1 for (layer,) in struct.iter_unpack("<5xh", row))
    if has_layers:
        evidence.note("TERRAIN_LAYER", "/map/terrain", "Tile layers require separate mapping")
    grid = ir.MapSpec(width, height, "xy_top_left_v1", "aoe2de.terrain", tuple(terrain), tuple(heights))
    return grid, views, caps, secondary


@dataclass(frozen=True, slots=True)
class _PlayerCopies:
    stock_and_cap: tuple[float, ...]
    allied_victory: int
    interaction: bytes
    ai: tuple[int, ...]


def _units(r: Reader, evidence: Evidence):
    r.expect(9)
    stocks = [r.unpack("7f") for _ in range(8)]
    if not all(math.isfinite(value) for row in stocks for value in row):
        raise ScenarioImportError("NONFINITE")
    r.expect(9)
    copies = []
    for stock in stocks:
        r.string()
        r.take(12)  # camera
        allied_victory = r.one("B")
        interaction = r.take(r.count(9, "H"))
        copies.append(_PlayerCopies(stock, allied_victory, interaction, r.unpack("9I")))
        r.take(4)  # color
        version, extra = r.unpack("fH")
        if version not in (0, 2) or extra:
            raise ScenarioImportError("PLAYER_EXTENSION")
        if version == 2:
            r.take(7)
            r.expect(0, "B")
        r.take(7 + 4)
    entities = []
    for owner in range(9):
        for _ in range(r.count(r.limits.max_objects - len(entities))):
            x, y, z, sid, kind, state, radians, _, parent = r.unpack("fffiHBfHi")
            if not all(map(math.isfinite, (x, y, z, radians))):
                raise ScenarioImportError("NONFINITE")
            if sid < 0 or parent < -1:
                raise ScenarioImportError("OBJECT_ID")
            # Preserve the DE angular reference. No offset, snapping or type inference.
            facing = math.degrees(radians) % 360.0
            entities.append(ir.EntitySpec(
                ref=f"object.{sid}", source_object_id=sid, category="unclassified",
                owner=owner or None, type=ir.TypeRef("aoe2de.unit", kind), pos=(x, y),
                hp=None, facing=0.0 if facing == 360 else facing, construction="unknown",
                garrisoned_in=None if parent == -1 else f"object.{parent}",
                source_state=state, source_z=z))
    if entities:
        evidence.note("OBJECT_MAPPING", "/entities", "Unclassified types, states and resource roles",
                      status="NOT_CHECKED")
        evidence.note("FACING_BASIS", "/entities", "DE angular origin retained; runtime heading unverified",
                      status="NOT_CHECKED")
    return tuple(entities), copies


# Main and interaction codes map to (IR stance, AI code) for distinct player slots.
_STANCES = {0: ("ally", 2), 1: ("neutral", 3), 3: ("enemy", 4)}


def _relations(players, stances, copies, evidence):
    relations = []
    ids = [p.id for p in players]
    for source in ids:
        row = copies[source - 1]
        # Both copies put Gaia first and use the original slot ID even for sparse seats.
        for target, interaction, ai in ((0, 3, 0), (source, 0, 1)):
            if target >= len(row.interaction) or row.interaction[target] != interaction:
                evidence.note("DIPLOMACY_INTERACTION_INVALID", "/relations",
                              f"Invalid or missing interaction marker for slot {source} to {target}")
            if row.ai[target] != ai:
                evidence.note("DIPLOMACY_AI_INVALID", "/relations",
                              f"Invalid AI marker for slot {source} to {target}")
        for target in ids:
            if source == target:
                continue
            pair = f"slot {source} to {target}"
            main = stances[source - 1][target - 1]
            stance, expected_ai = _STANCES.get(main, (None, None))
            if stance is None:
                evidence.note("DIPLOMACY", "/relations", f"Unresolved directed stance for {pair}")
            else:
                relations.append(ir.RelationSpec(source, target, stance, False))
            if target >= len(row.interaction):
                evidence.note("DIPLOMACY_COPIES", "/relations", f"Missing interaction stance for {pair}")
            elif row.interaction[target] not in _STANCES:
                evidence.note("DIPLOMACY_INTERACTION_INVALID", "/relations",
                              f"Invalid interaction stance for {pair}")
            elif stance is not None and row.interaction[target] != main:
                evidence.note("DIPLOMACY_COPIES", "/relations", f"Interaction stance disagrees for {pair}")
            if row.ai[target] not in (2, 3, 4):
                evidence.note("DIPLOMACY_AI_INVALID", "/relations", f"Invalid AI stance for {pair}")
            elif expected_ai is not None and row.ai[target] != expected_ai:
                evidence.note("DIPLOMACY_AI_COPIES", "/relations", f"AI stance disagrees for {pair}")
    return relations


def _types(namespace, ids):
    return tuple(ir.TypeRef(namespace, value) for value in ids)


def decode(data, digest, limits, evidence):
    r, count, trigger_count = envelope(data, limits)
    slots, locks, ai_types, resources = _players(r, count, evidence)
    r.expect(-99, "i")
    victory = Victory(*r.unpack("10I"))
    stances = [r.unpack("16I") for _ in range(16)]
    if any(r.take(11520)):
        evidence.note("INDIVIDUAL_VICTORY", "/settings", "Individual victory data unresolved",
                      ir.SCOPES[1:])
    r.expect(-99, "i")
    allied = r.unpack("16I")
    teams = r.unpack("4B")
    techs, units, buildings = _disabled(r), _disabled(r), _disabled(r)
    modes = r.unpack("3I")
    ages = r.unpack("16I")
    r.expect(-99, "i")
    r.take(28)
    r.expect(trigger_count)
    grid, views, caps, secondary = _map(r, evidence)
    entities, copies = _units(r, evidence)
    story, meta = read_story(r, trigger_count, grid, evidence)

    players, options = [], []
    owners = {e.owner for e in entities}
    for i, (active, human, civ, architecture, _) in enumerate(slots[:8]):
        pid = i + 1
        if not active and pid not in owners:
            continue
        path = f"/players/{len(players)}"
        if not active:
            evidence.note("INACTIVE_OWNER", path, "Objects of an inactive slot retained as dormant")
        if ages[i] not in range(2, 7):
            raise ScenarioImportError("STARTING_AGE")
        if ages[i] == 6 or modes[2]:
            evidence.note("TECH_SET", path + "/techs", "Implicit technology set is unavailable")
        gold, wood, food, stone, ore, goods, color = resources[i]
        if ore or goods:
            evidence.note("EXTRA_STOCK", path + "/stock", "Additional resource fields are nonzero")
        if copies[i].stock_and_cap != (food, wood, gold, stone, ore, goods, caps[i]):
            evidence.note("PLAYER_COPIES", path, "Stock or population copies disagree")
        allied_copy = copies[i].allied_victory
        if allied[i] not in (0, 1):
            evidence.note("ALLIED_VICTORY_INVALID", path, f"Non-binary allied victory for slot {pid}")
        if allied_copy not in (0, 1):
            evidence.note("ALLIED_VICTORY_INVALID", path, f"Non-binary allied victory copy for slot {pid}")
        elif allied[i] in (0, 1) and allied_copy != allied[i]:
            evidence.note("ALLIED_VICTORY_COPIES", path, f"Allied victory copy disagrees for slot {pid}")
        if not human and ai_types[i] not in range(4):
            evidence.note("CONTROL", path + "/control", "Unknown AI setting")
        control = "human" if human else {0: "ai", 1: "ai", 2: "idle", 3: "ai"}.get(
            ai_types[i], "unspecified")
        players.append(ir.PlayerSpec(
            id=pid, team=None, civ=ir.TypeRef("aoe2de.civ", civ), age=ages[i] - 1,
            stock=ir.ResourceStock(food, wood, gold, stone), pop_cap=caps[i], techs=(),
            control=control, lifecycle="active" if active else "dormant", facing=0,
            disabled_units=_types("aoe2de.unit", units[i] + buildings[i]),
            disabled_techs=_types("aoe2de.tech", techs[i])))
        options.append(PlayerOptions(pid, architecture, locks[i], ai_types[i], color,
                                     ages[i], allied[i], views[pid], buildings[i], ore, goods))
    relations = _relations(players, stances, copies, evidence)
    if relations:
        evidence.note("VISION_UNKNOWN", "/relations", "Shared vision not established by stance",
                      status="NOT_CHECKED")
    if any(teams[:3]) or any(modes[:2]) or any(secondary) or any(p.allied_victory for p in options):
        evidence.note("GAME_OPTIONS", "/settings", "Team, allied victory or mode rules need verification",
                      ir.SCOPES[1:])
    if victory.mode == 3:
        evidence.note("TIME_UNIT", "/settings/source_limit_s",
                      "Timed victory in tenths of a game year; seconds unknown", ir.SCOPES[1:])
    elif victory.mode != 1:
        evidence.note("VICTORY_RULES", "/settings/victory", "Source victory rules unresolved", ir.SCOPES[1:])
    details = SourceDetails(victory, tuple(options), *teams, *modes, *secondary, meta.variable_count,
                            tuple(meta.timers), tuple(meta.research), tuple(meta.tasks),
                            tuple(meta.selections), tuple(evidence.dependencies))
    evidence.note("HOST_DEFAULTS", "/identity/initial_state", "Seed and tick rate are tool defaults",
                  ir.SCOPES[1:], "APPROXIMATED")
    identity = ir.ScenarioIdentity("de." + digest, "de." + digest, "base", None, "authored_initial")
    settings = ir.ScenarioSettings("conquest" if victory.mode == 1 else "source_other", None)
    spec = ir.ScenarioSpec(ir.SCHEMA, identity, 0, 4, settings, grid, tuple(players), entities,
                           (), tuple(relations), tuple(meta.areas), (), story)
    return ir.require_valid(spec), details
