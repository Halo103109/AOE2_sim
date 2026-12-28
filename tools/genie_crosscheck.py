"""Compare selected fields of an already checked genieutils-py object offline."""

import difflib
import subprocess
import zlib

RAMS = (1258, 35, 422, 548)


def _unit(civ, slot):
    unit = civ.units[slot]
    if unit is None or unit.id != slot:
        raise ValueError("missing or mismatched unit")
    return unit


def _rows(dat, civ, resource):
    player = dat.civs[civ]
    yield "tables", len(dat.civs), len(dat.unit_headers), len(dat.effects), len(dat.techs)
    yield "civ", civ, player.tech_tree_id, player.team_bonus_id
    for slot in RAMS:
        unit = _unit(player, slot)
        combat, production = unit.type_50, unit.creatable
        if unit.type != 70 or combat is None or production is None:
            raise ValueError("expected creatable")
        yield ("ram", slot, unit.type, unit.class_, unit.copy_id, unit.base_id, unit.enabled,
               unit.disabled, unit.hit_points, unit.speed, combat.base_armor)
        for attack in combat.attacks:
            yield "attack", slot, attack.class_, attack.amount
        for armour in combat.armours:
            yield "armour", slot, armour.class_, armour.amount
        for cost in production.resource_costs:
            yield "cost", slot, cost.type, cost.amount, cost.flag
        for place in production.train_locations:
            yield "train", slot, place.unit_id, place.train_time, place.button_id, place.hot_key_id

    obj = _unit(dat.civs[0], resource)
    yield ("object", resource, obj.type, obj.class_, obj.hit_points, obj.dead_unit_id,
           obj.resource_capacity, obj.resource_decay, obj.resource_gather_group,
           obj.obstruction_type, obj.obstruction_class, obj.collision_size_x, obj.collision_size_y)
    for storage in obj.resource_storages:
        yield "storage", resource, storage.type, storage.amount, storage.flag

    effects = set()
    for index, effect in enumerate(dat.effects):
        for pos, cmd in enumerate(effect.effect_commands):
            if cmd.a in RAMS or cmd.b in RAMS:
                yield "command", index, pos, cmd.type, cmd.a, cmd.b, cmd.c, cmd.d
                effects.add(index)
    for index, tech in enumerate(dat.techs):
        if tech.effect_id in effects:
            yield "tech", index, tech.effect_id, tech.civ, tech.required_tech_count
            for required in tech.required_techs:
                yield "requires", index, required
            for cost in tech.resource_costs:
                yield "research_cost", index, cost.type, cost.amount, cost.flag
            for place in tech.research_locations:
                yield ("research", index, place.location_id, place.research_time,
                       place.button_id, place.hot_key_id)


def compare(probe, raw: bytes, dat, *, civ: int, resource: int) -> list[str]:
    """Return matching rows or raise. raw must be the original inflated bytes for dat."""
    if raw[:8] != b"VER 8.9\0" or dat.version != "VER 8.9":
        raise ValueError("probe is pinned to VER 8.9")
    if civ < 0 or resource < 0:
        raise ValueError("negative slot")

    def render(value):
        return format(value, ".9g") if isinstance(value, float) else str(value)

    expected = [" ".join(map(render, row)) for row in _rows(dat, civ, resource)]
    # Rewrap the original bytes, never a Python serialization of the parsed fields.
    result = subprocess.run(
        [probe, str(civ), str(resource)], input=zlib.compress(raw, wbits=-15),
        capture_output=True, check=True, timeout=120,
    )
    actual = result.stdout.decode("ascii").splitlines()
    if actual != expected:
        diff = difflib.unified_diff(expected, actual, "genieutils-py", "Tapsa", lineterm="")
        raise ValueError("\n".join(diff))
    return expected
