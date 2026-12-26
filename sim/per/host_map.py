"""Declared AI map identity and map size are two independent facts.

A tiny preset on a short test grid still advertises the configured preset
to the PER program. Physical point bounds always come from the real grid.
"""
from functools import lru_cache

from .language import ScriptError


# Codes for the public script interface, not terrain templates.
TYPES = {
    "scenario-map": -1, "arabia": 9, "archipelago": 10, "baltic": 11, "black-forest": 12,
    "coastal": 13, "continental": 14, "crater-lake": 15, "fortress": 16, "gold-rush": 17,
    "highland": 18, "islands": 19, "mediterranean": 20, "migration": 21, "rivers": 22,
    "team-islands": 23, "scandanavia": 25, "mongolia": 26, "yucatan": 27, "salt-marsh": 28,
    "arena": 29, "king-of-the-hill": 30, "oasis": 31, "ghost-lake": 32, "nomad": 33,
    "custom_map": 59, "acropolis": 67, "hideout": 72, "hillfort": 73, "megarandom": 77,
    "mountain-pass": 84, "socotra": 87, "pacific-islands": 114, "four-lakes": 140,
    "amazon-tunnel": 147, "michi": 154, "marketplace": 162, "kawasan": 171,
    "qs-arabia": 190, "graupel": 199, "stranded": 200,
}
SIZES = {
    "miniature-map": 80, "tiny-map": 120, "small-map": 144, "medium-map": 168,
    "normal-map": 200, "large-map": 220, "huge-map": 240, "giant-map": 252,
    "massive-map": 276, "enormous-map": 300, "colossal-map": 320, "incredible-map": 360,
    "monstrous-map": 400, "ludicrous-map": 480, "ludikris-map": 480,
}
# In the DE script API the short name "giant" still means the older 240 preset.
SIZE_NAMES = SIZES | {k: SIZES[k+"-map"] for k in (
    "tiny", "small", "medium", "normal", "large", "ludicrous", "ludikris")} | {"giant": 240}
TYPE_TAGS = {k if k.endswith("-map") else k+"-map": v for k, v in TYPES.items()}
TYPE_TAGS["custom-map"] = TYPES["custom_map"]


@lru_cache(maxsize=128)
def declared(defines):
    """Ignore unrelated script switches such as RANDOM-MAP and LAND-MAP."""
    def one(table, what):
        values = {table[tag] for tag in defines if tag in table}
        if len(values) > 1:
            raise ScriptError(f"conflicting scenario defines for map {what}")
        return next(iter(values), None)

    return one(TYPE_TAGS, "type"), one(SIZES, "size")


def test_map(f, op, token):
    which = int(op == "map-size")
    actual = declared(frozenset(f.script.defines))[which]
    if actual is None:
        f.approximate("map:missing-"+op)
        return False
    value = f.resolve(token)
    if value.lstrip("-").isdigit():
        return actual == f.num(token)
    table = SIZE_NAMES if which else TYPES
    if value not in table:
        f.approximate("map:unknown-"+op+"-operand")
        return False
    return actual == table[value]
