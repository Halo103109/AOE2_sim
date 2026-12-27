"""Small declarative scenario format. Placement and orders use names, never engine ids."""
from __future__ import annotations

from contextlib import nullcontext
import json
from pathlib import Path
from .world import World
from .map import Grid
from .model import Order, Slot
from .relations import DIPLOMACY
from .rules import integer


# Seat ids, relic ids and queue indices are public numbers. All entity
# references in a scenario use labels, even when a referee knows an id.
_NUMBERED = DIPLOMACY | {"gate_allow", "gate_revoke", "gate_lock", "gate_unlock",
                         "tribute", "resign", "cancel_job", "take_relic"}


def _label(ids, name):
    if not isinstance(name, str) or name not in ids:
        raise ValueError(f"unknown scenario label {name!r}")
    return ids[name]


def _target(w, ids, owner, verb, ref):
    if verb in _NUMBERED:
        return integer(ref)
    key = _label(ids, ref)
    if verb == "gather":
        handle = w.resource_handle(owner, key)
    elif verb in ("attack", "trade", "heal") and key in w.units and w.units[key].owner != owner:
        handle = w.contact_id(owner, key)
    else:
        return key
    if handle is None:
        raise ValueError("illegal starting order: target outside this seat's observation")
    return handle


def reset(scenario, seed=None, slots=None, *, rules=None, trace=True, town_center_core=None,
          preplaced_mobiles=()):
    """Reset from a dict or JSON path. Return a fresh world with no caller-owned state."""
    if isinstance(scenario, (str, Path)):
        scenario = json.loads(Path(scenario).read_text(encoding="utf8"))
    if not isinstance(scenario,dict) or scenario.get("schema") != "sim.scenario.v1":
        raise ValueError("unsupported scenario format")
    unknown = set(scenario)-{"schema", "map", "slots", "seed", "hz", "victory", "limit_s",
                             "units", "nodes", "orders", "systems"}
    if unknown:
        raise ValueError(f"unknown scenario options: {sorted(unknown)}")
    for section in ("slots","units","nodes","orders"):
        rows = scenario.get(section, [])
        if not isinstance(rows, (list,tuple)) or not all(isinstance(row,dict) for row in rows):
            raise ValueError(f"expected a list of records for {section}")
    layout = scenario["map"]
    if isinstance(layout, dict) and "rows" in layout:
        grid = Grid(**layout)
    else:
        grid = Grid(layout) if isinstance(layout, list) else Grid.plain(**layout)
    if town_center_core is not None:
        kind, dx = town_center_core
        if not isinstance(kind, str) or type(dx) is not int or dx not in (-1, 1):
            raise ValueError("invalid town center collision rule")
        grid.town_center_core = kind, dx
    slot_list = [Slot(**s) for s in scenario["slots"]] if slots is None else list(slots)
    raw_sys = scenario.get("systems")
    if isinstance(raw_sys, dict) and isinstance(raw_sys.get("wildlife"), dict):
        prov = raw_sys["wildlife"].get("provenance")
        if isinstance(prov, dict) and ("release" in prov or "opening" in prov):
            raise ValueError("scenario cannot claim verified wildlife opening release provenance")
    w = World(grid, slot_list, rules=rules, trace=trace,
              seed=scenario.get("seed", 0) if seed is None else seed, hz=scenario.get("hz", 4),
              victory=scenario.get("victory", "sandbox"), limit_s=scenario.get("limit_s", 300),
              systems=scenario.get("systems"))
    # Only an importer can supply this argument. There is no switch in the
    # scenario schema or the unit record that can disable a production rule.
    existing = dict(preplaced_mobiles)
    ids = {}
    def place(row, spawn):
        data = row.copy()
        name = data.pop("label")
        if not isinstance(name, str) or not name or name in ids:
            raise ValueError("scenario requires unique entity labels")
        if name in existing:
            owner, kind = existing.pop(name)
            p = w.players[owner]
            if (spawn != w.spawn or data.keys() - {"owner", "kind", "pos", "hp"}
                    or (data["owner"], data["kind"]) != (owner, kind)
                    or kind not in p.disabled or kind in p.aliases or p.types[kind].footprint):
                raise ValueError("invalid preplaced mobile")
            spawn = w._place_unit
        ids[name] = spawn(**data)
    for row in scenario.get("units", []):
        place(row, w.spawn)
    if existing:
        raise ValueError("missing preplaced mobile")
    nodes = scenario.get("nodes", [])
    batch = len(nodes) >= 256 and any(n.get("blocks") is True for n in nodes)
    with (w.passage.opening_nodes(w) if batch else nullcontext(w.resource)) as resource:
        for row in nodes:
            place(row, resource)
    orders = {}
    for row in scenario.get("orders", []):
        data = row.copy()
        owner = integer(data.pop("owner"), 1)
        if owner not in w.players:
            raise ValueError("unknown scenario seat")
        data["actor"] = _label(ids, data["actor"])
        if "target" in data:
            data["target"] = _target(w, ids, owner, data["verb"], data["target"])
        orders.setdefault(owner, []).append(Order(**data))
    if orders and any(reason for owner, key, reason in w.issue(orders)):
        raise ValueError(f"illegal starting order: {w.events[-1:]}")
    return w
