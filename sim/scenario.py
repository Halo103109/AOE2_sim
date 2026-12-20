"""Small declarative scenario format. Placement and orders use names, never engine ids."""
from __future__ import annotations

import json
from pathlib import Path
from .world import World
from .map import Grid
from .model import Order, Slot


def reset(scenario, seed=None, slots=None, *, rules=None, trace=True):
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
    grid = Grid(layout) if isinstance(layout, list) else Grid.plain(**layout)
    slot_list = [Slot(**s) for s in scenario["slots"]] if slots is None else list(slots)
    w = World(grid, slot_list, rules=rules, trace=trace,
              seed=scenario.get("seed", 0) if seed is None else seed, hz=scenario.get("hz", 4),
              victory=scenario.get("victory", "sandbox"), limit_s=scenario.get("limit_s", 300),
              systems=scenario.get("systems"))
    ids = {}
    for row, spawn in [(row, w.spawn) for row in scenario.get("units", [])] + [
            (row, w.resource) for row in scenario.get("nodes", [])]:
        data = row.copy()
        name = data.pop("label")
        if not isinstance(name, str) or not name or name in ids:
            raise ValueError("scenario requires unique entity labels")
        ids[name] = spawn(**data)
    orders = {}
    for row in scenario.get("orders", []):
        data = row.copy()
        data["actor"] = ids[data["actor"]]
        if "target" in data:
            data["target"] = ids[data["target"]]
            if data["verb"] == "gather":
                data["target"] = w.resource_handle(data["owner"], data["target"]) or 0
        orders.setdefault(data.pop("owner"), []).append(Order(**data))
    if orders and any(reason for owner, key, reason in w.issue(orders)):
        raise ValueError(f"illegal starting order: {w.events[-1:]}")
    return w
