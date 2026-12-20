"""Read-only ship manifest: pair each passenger's transport boardings with landings.

``summarize(world)`` replays a traced World's ``spawn``/``boarded``/``unloaded``/
``death`` events and judges every voyage against the immutable terrain rows with
``sim.islands.component``. Garrisons share the board/unload events and are only
counted as exclusions. Nothing is written to the world; the result is plain JSON.
"""
from __future__ import annotations

from collections import Counter
from math import floor

from .islands import component

TRACKED = ("spawn", "boarded", "unloaded", "death")
OUTCOMES = ("cross_island", "same_island", "lost_at_sea", "aboard_at_end", "unknown")


def _refuse(reason, **detail):
    return {"status": "unverifiable", "reason": reason, **detail}


def _verify(world):
    """Refuse when the trace cannot account for every relevant event."""
    for attr in ("grid", "events", "counts", "units", "players", "tick"):
        if not hasattr(world, attr):
            return _refuse("not_a_world", missing=attr)
    if not getattr(world, "trace", False):
        return _refuse("trace_disabled")
    seen = Counter(e.get("event") for e in world.events if isinstance(e, dict))
    gaps = {k: [seen[k], world.counts[k]] for k in TRACKED if seen[k] != world.counts[k]}
    if gaps:
        return _refuse("incomplete_events", traced_vs_counted=gaps)
    ticks = [e.get("tick") for e in world.events]
    if any(type(t) is not int for t in ticks) or ticks != sorted(ticks):
        return _refuse("unordered_events")
    return None


class _Land:
    """Land component labels from the static rows only, never occupancy or forests."""

    def __init__(self, grid):
        self.grid = grid
        self.cells = {}
        # Shallows join land masses that component() keeps apart, so a change of
        # component across '=' cannot prove a crossing.
        self.shallows = any("=" in row for row in grid.rows)

    def label(self, pos):
        if pos is None:
            return None
        cell = (floor(pos[0]), floor(pos[1]))
        if cell not in self.cells:
            try:
                land = component(self.grid, pos)
            except ValueError:
                return None  # off the map, or not on '.' land
            name = list(min(land, key=lambda c: (c[1], c[0])))
            for c in land:
                self.cells[c] = name
        return self.cells[cell]

    def judge(self, origin, landing):
        if origin is None or landing is None:
            return "unknown", "no_origin" if origin is None else "landing_not_on_land"
        if origin == landing:
            return "same_island", "same_component"
        if self.shallows:
            return "unknown", "shallows_present"
        return "cross_island", "different_component"


def summarize(world):
    """Per-seat crossing totals, every voyage, every transport's manifest."""
    refusal = _verify(world)
    if refusal:
        return refusal
    land = _Land(world.grid)
    born = {}       # id -> (owner, kind) from spawn events
    anchor = {}     # passenger -> (component label, evidence)
    trip = {}       # passenger -> open voyage dict
    trips, unpaired = [], []
    ships = {}      # transport id -> manifest counters
    excluded = Counter()
    crew = {}       # virtual crew created by spawn(garrison=...), never boarded

    def spec(uid):
        owner, kind = born.get(uid, (None, None))
        live = world.units.get(uid)
        kind = live.kind if live is not None else kind
        if kind is None or owner not in world.players:
            return None
        types = world.players[owner].types
        return types.get(kind) or world.rules.types.get(kind)

    def is_ship(uid):
        s = spec(uid)
        if s is None:
            return None
        return bool(s.transport and s.speed and s.medium == "water")

    def manifest(cid):
        if cid not in ships:
            owner, kind = born.get(cid, (None, None))
            ships[cid] = {"owner": owner, "kind": kind, "boarded": 0, "unloaded": 0,
                          "lost": 0, "aboard": 0, "sunk": None}
        return ships[cid]

    def close(pid, outcome, why, tick=None, pos=None, landing=None):
        t = trip.pop(pid)
        t.update(outcome=outcome, ended=tick, landing=landing,
                 landing_pos=list(pos) if pos is not None else None)
        t["evidence"].append(why)
        trips.append(t)

    for e in world.events:
        kind, uid, tick = e["event"], e["actor"], e["tick"]
        if kind == "spawn":
            born[uid] = (e["owner"], e["kind_name"])
            crew[uid] = e.get("garrison", 0)
            here = land.label(e["pos"])
            if here is not None:
                anchor[uid] = (here, f"spawn@{tick}")
        elif kind == "boarded":
            cid = e["carrier"]
            ship = is_ship(cid)
            if ship is False:
                excluded["garrison_boarded"] += 1
                continue
            if uid in trip:
                close(uid, "unknown", f"reboarded@{tick}")
            origin, source = anchor.get(uid, (None, "no_known_land"))
            owner, pkind = born.get(uid, (None, None))
            trip[uid] = {"passenger": uid, "seat": owner, "kind": pkind, "carrier": cid,
                         "carrier_kind": born.get(cid, (None, None))[1], "boarded": tick,
                         "origin": origin, "evidence": [source]}
            if ship is None:
                trip[uid]["evidence"].append("carrier_kind_unknown")
            else:
                manifest(cid)["boarded"] += 1
                manifest(cid)["aboard"] += 1
        elif kind == "unloaded":
            cid = e["carrier"]
            here = land.label(e.get("pos"))
            ship = is_ship(cid)
            if ship is False:
                excluded["garrison_unloaded"] += 1
                if here is not None:  # leaving a building is a real, known position
                    anchor[uid] = (here, f"garrison_exit@{tick}")
                continue
            open_trip = trip.get(uid)
            if open_trip is None or open_trip["carrier"] != cid:
                if open_trip is not None:
                    close(uid, "unknown", f"landed_from_other_carrier@{tick}")
                owner, pkind = born.get(uid, (None, None))
                unpaired.append({"passenger": uid, "seat": owner, "kind": pkind,
                                 "carrier": cid, "tick": tick, "evidence": "unload_without_board"})
            else:
                outcome, why = land.judge(open_trip["origin"], here)
                if ship is None:
                    outcome, why = "unknown", "carrier_kind_unknown"
                close(uid, outcome, why, tick, e.get("pos"), here)
            if ship:
                manifest(cid)["unloaded"] += 1
                manifest(cid)["aboard"] -= 1
            anchor.pop(uid, None)
            if here is not None:
                anchor[uid] = (here, f"unload@{tick}")
        elif kind == "death":
            if uid in ships:
                ships[uid]["sunk"] = tick
            if uid in trip:
                cid = trip[uid]["carrier"]
                if cid in ships:
                    ships[cid]["lost"] += 1
                    ships[cid]["aboard"] -= 1
                close(uid, "lost_at_sea", f"death:{e.get('reason')}@{tick}", tick)
            anchor.pop(uid, None)

    for pid in sorted(trip):
        live = world.units.get(pid)
        if live is not None and live.inside == trip[pid]["carrier"]:
            close(pid, "aboard_at_end", f"inside@{world.tick}")
        else:
            close(pid, "unknown", "final_state_disagrees")

    for cid, m in ships.items():
        live = world.units.get(cid)
        m["crew"] = crew.get(cid, 0)
        m["capacity_used"] = live.capacity_used if live is not None else None
        m["balanced"] = m["boarded"] == m["unloaded"] + m["lost"] + m["aboard"] and (
            live is None and m["aboard"] == 0 or live is not None
            and m["aboard"] + m["crew"] == live.capacity_used)

    trips.sort(key=lambda t: (t["boarded"], t["passenger"]))
    seats = {}

    def seat(owner):
        return seats.setdefault(str(owner), {**dict.fromkeys(OUTCOMES, 0),
                                             "unpaired_unloads": 0, "passengers": []})

    for k in sorted(world.players):
        seat(k)
    for t in trips:
        row = seat(t["seat"])
        row[t["outcome"]] += 1
        if t["passenger"] not in row["passengers"]:
            row["passengers"].append(t["passenger"])
    for u in unpaired:
        seat(u["seat"])["unpaired_unloads"] += 1
    return {
        "status": "ok",
        "tick": world.tick,
        "hz": getattr(world, "hz", None),
        "seats": seats,
        "trips": trips,
        "unpaired": unpaired,
        "carriers": {str(k): ships[k] for k in sorted(ships)},
        "excluded": {"garrison_boarded": excluded["garrison_boarded"],
                     "garrison_unloaded": excluded["garrison_unloaded"]},
        "balanced": all(m["balanced"] for m in ships.values()),
    }
