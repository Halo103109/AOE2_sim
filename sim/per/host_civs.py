"""Optional bindings from the local civilization table and the paired game index."""
from __future__ import annotations

from .host_scenario import civ_name
from .language import ScriptError


def _identifier(row, key, *, line=False):
    value = row.get(key) if isinstance(row, dict) else None
    if (type(value) is not int or not -(2**31) < value < 2**31
            or (value >= 0 if line else value <= 0)):
        raise ScriptError(f"invalid civilization identifier {key}")
    return value


def _research(index, number, owner):
    tech = index.get("research", {}).get(str(number))
    if _identifier(tech, "civ_id") != owner:
        raise ScriptError(f"research {number} belongs to a different civilization")
    return tech


def bind(index, data, names, known):
    """Use explicit seats only. A data name alone does not grant playable units.

    Technology slots in civilizations.json are not in a consistent age order.
    Refuse ambiguous pairs instead of returning a stale or guessed ID.
    """
    rows = data.get("civilization_list") if isinstance(data, dict) else None
    if (not isinstance(index, dict) or not isinstance(rows, list)
            or not isinstance(names, (list, tuple)) or not names):
        raise ScriptError("expected local civilization table, matching index and labels")
    source = index.get("civilizations", {})
    if not isinstance(source, dict) or not isinstance(index.get("research"), dict):
        raise ScriptError("missing civilization or research index")
    out, ids = {}, set()
    for name in names:
        if not isinstance(name, str) or not name.isascii() or not name.isalpha():
            raise ScriptError("invalid civilization label")
        label = civ_name(name)
        owner = _identifier(source.get(name), "id")
        if (owner >= len(rows) or label in out or owner in ids
                or known.get(label, owner) != owner):
            raise ScriptError(f"ambiguous civilization {name}")
        row = rows[owner]
        if not isinstance(row, dict) or not isinstance(row.get("internal_name"), str):
            raise ScriptError(f"missing civilization {name}")
        internal = civ_name(row["internal_name"])
        if internal != label or row.get("era") != "base":
            raise ScriptError(f"civilization index mismatch for {name}")
        base = _identifier(row, "unique_unit_id")
        elite = _identifier(row, "elite_unique_unit_id")
        line = _identifier(row, "unique_unit_line", line=True)
        upgrade = _identifier(row, "unique_unit_upgrade_id")
        _research(index, upgrade, owner)
        techs = {}
        for slot in ("unique_tech_id_1", "unique_tech_id_2"):
            number = _identifier(row, slot)
            age = _research(index, number, owner).get("age")
            if type(age) is not int or age not in (3, 4) or age in techs or number == upgrade:
                raise ScriptError(f"unresolved unique technology ages for {name}")
            techs[age] = number
        if base == elite:
            raise ScriptError(f"identical base and elite unit for {name}")
        out[label] = (owner, {"my-unique-unit": base, "my-elite-unique-unit": elite,
                              "my-unique-unit-line": line, "my-unique-unit-upgrade": upgrade,
                              "my-unique-research": techs[4], "my-unique-research-castle": techs[3],
                              "my-second-unique-research": techs[3]})
        ids.add(owner)
    return out
