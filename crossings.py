"""Read-only ship manifest: pair each passenger's transport boardings with landings.

``summarize(world)`` replays a traced World's ``spawn``/``boarded``/``unloaded``/
``death``/``removed`` events and judges every voyage against the immutable terrain
rows with ``sim.islands.component`` plus 4-connected land+shallows reachability.
Garrisons share the board/unload events and are only counted as exclusions.
Nothing is written to the world; the result is plain JSON.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from math import floor, isfinite

from .islands import component
from .map import CARDINAL, TILES

TRACKED = ("spawn", "boarded", "unloaded", "death", "removed")
OUTCOMES = ("cross_island", "same_island", "lost_at_sea", "removed", "aboard_at_end", "unknown")
_SEA_LOSS_REASONS = frozenset(("carrier_lost", "combat"))
_REMOVED_DEATH_REASONS = frozenset(("resigned", "dismissed", "removed", "cleared", "eliminated", "deleted"))


def _refuse(reason, **detail):
    return {"status": "unverifiable", "reason": reason, **detail}


def _is_int(value):
    return type(value) is int


def _is_nonneg_int(value):
    return type(value) is int and value >= 0


def _is_pos_int(value):
    return type(value) is int and value > 0


def _valid_point(point):
    return (
        isinstance(point, (list, tuple))
        and len(point) == 2
        and all(type(v) in (int, float) and isfinite(v) for v in point)
    )


def _valid_grid(grid):
    for attr in ("rows", "width", "height", "contains"):
        if not hasattr(grid, attr):
            return False
    if not callable(grid.contains):
        return False
    rows, width, height = grid.rows, grid.width, grid.height
    if not _is_pos_int(width) or not _is_pos_int(height):
        return False
    if not isinstance(rows, (list, tuple)) or len(rows) != height:
        return False
    return all(isinstance(row, str) and len(row) == width and not (set(row) - TILES) for row in rows)


def _verify(world):
    """Refuse when the input or trace cannot account for every relevant event."""
    for attr in ("grid", "events", "counts", "units", "players", "tick"):
        if not hasattr(world, attr):
            return _refuse("not_a_world", missing=attr)
    trace = getattr(world, "trace", False)
    if type(trace) is not bool:
        return _refuse("invalid_world", field="trace")
    if not trace:
        return _refuse("trace_disabled")
    if not _is_nonneg_int(world.tick):
        return _refuse("invalid_world", field="tick")
    hz = getattr(world, "hz", None)
    if hz is not None and (type(hz) not in (int, float) or not isfinite(hz) or hz <= 0):
        return _refuse("invalid_world", field="hz")
    if not _valid_grid(world.grid):
        return _refuse("invalid_world", field="grid")
    if not isinstance(world.units, Mapping):
        return _refuse("invalid_world", field="units")
    for uid, unit in world.units.items():
        if (
            not _is_pos_int(uid)
            or not isinstance(getattr(unit, "kind", None), str)
            or not _is_nonneg_int(getattr(unit, "inside", None))
            or not _is_nonneg_int(getattr(unit, "capacity_used", None))
        ):
            return _refuse("invalid_world", field="units")
    if not isinstance(world.players, Mapping):
        return _refuse("invalid_world", field="players")
    for pid, player in world.players.items():
        if not _is_int(pid) or not isinstance(getattr(player, "types", None), Mapping):
            return _refuse("invalid_world", field="players")
    rules = getattr(world, "rules", None)
    if rules is not None and not isinstance(getattr(rules, "types", None), Mapping):
        return _refuse("invalid_world", field="rules")
    if not isinstance(world.counts, Mapping):
        return _refuse("invalid_world", field="counts")
    for k in TRACKED:
        if not _is_nonneg_int(world.counts.get(k, 0)):
            return _refuse("invalid_world", field="counts")
    if not isinstance(world.events, (list, tuple)):
        return _refuse("invalid_world", field="events")
    if any(not isinstance(e, dict) for e in world.events):
        return _refuse("malformed_events")
    seen = Counter()
    ticks = []
    for e in world.events:
        kind = e.get("event")
        if not isinstance(kind, str):
            return _refuse("malformed_events")
        seen[kind] += 1
        ticks.append(e.get("tick"))
    gaps = {k: [seen[k], world.counts.get(k, 0)] for k in TRACKED if seen[k] != world.counts.get(k, 0)}
    if gaps:
        return _refuse("incomplete_events", traced_vs_counted=gaps)
    if any(not _is_nonneg_int(t) or t > world.tick for t in ticks) or ticks != sorted(ticks):
        return _refuse("unordered_events")
    for e in world.events:
        kind = e["event"]
        if kind not in TRACKED:
            continue
        tick = e["tick"]
        if not _is_pos_int(e.get("actor")):
            return _refuse("malformed_events", event=kind, tick=tick)
        if kind in ("boarded", "unloaded") and not _is_pos_int(e.get("carrier")):
            return _refuse("malformed_events", event=kind, tick=tick)
        if kind == "spawn":
            if not _is_nonneg_int(e.get("garrison", 0)):
                return _refuse("malformed_events", event=kind, tick=tick)
            if "owner" in e and e["owner"] is not None and not _is_int(e["owner"]):
                return _refuse("malformed_events", event=kind, tick=tick)
            if "kind_name" in e and e["kind_name"] is not None and not isinstance(e["kind_name"], str):
                return _refuse("malformed_events", event=kind, tick=tick)
        if kind in ("death", "removed"):
            if "reason" in e and e["reason"] is not None and not isinstance(e["reason"], str):
                return _refuse("malformed_events", event=kind, tick=tick)
        if kind in ("spawn", "unloaded") and "pos" in e and e["pos"] is not None:
            if not _valid_point(e["pos"]):
                return _refuse("malformed_events", event=kind, tick=tick)
    return None


class _Land:
    """Land component labels from the static rows only, never occupancy or forests."""

    def __init__(self, grid):
        self.grid = grid
        self.cells = {}
        self.walkable = {}
        self.has_shallows = any("=" in row for row in grid.rows)

    def label(self, pos):
        if pos is None or not _valid_point(pos):
            return None
        cell = (floor(pos[0]), floor(pos[1]))
        if not (0 <= cell[0] < self.grid.width and 0 <= cell[1] < self.grid.height):
            return None
        if not self.grid.contains(pos):
            return None
        if cell not in self.cells:
            try:
                land = component(self.grid, pos)
            except ValueError:
                return None  # off the map, or not on '.' land
            name = list(min(land, key=lambda c: (c[1], c[0])))
            for c in land:
                self.cells[c] = name
        return self.cells[cell]

    def _walk_label(self, cell):
        """4-connected component over static land+shallows ('.' and '=').

        Grid forbids diagonal corner cuts, so any overland walk stays within one
        cardinal component of {'.', '='}.
        """
        if cell not in self.walkable:
            rows = self.grid.rows
            w, h = self.grid.width, self.grid.height
            seen = {cell}
            frontier = [cell]
            while frontier:
                x, y = frontier.pop()
                for dx, dy in CARDINAL:
                    nx, ny = x + dx, y + dy
                    if (
                        0 <= nx < w
                        and 0 <= ny < h
                        and (nx, ny) not in seen
                        and rows[ny][nx] in (".", "=")
                    ):
                        seen.add((nx, ny))
                        frontier.append((nx, ny))
            name = min(seen, key=lambda c: (c[1], c[0]))
            for c in seen:
                self.walkable[c] = name
        return self.walkable[cell]

    def judge(self, origin, landing):
        if origin is None or landing is None:
            return "unknown", "no_origin" if origin is None else "landing_not_on_land"
        if origin == landing:
            return "same_island", "same_component"
        if self.has_shallows and self._walk_label(tuple(origin)) == self._walk_label(tuple(landing)):
            return "unknown", "connected_by_shallows"
        return "cross_island", "different_component"


def summarize(world):
    """Per-seat crossing totals, every voyage, every transport's manifest."""
    refusal = _verify(world)
    if refusal:
        return refusal
    land = _Land(world.grid)
    rules = getattr(world, "rules", None)
    rules_types = rules.types if rules is not None else {}
    born = {}         # id -> (owner, kind) from spawn events
    anchor = {}       # passenger -> (component label, evidence)
    trip = {}         # passenger -> open voyage dict
    trips, unpaired = [], []
    ships = {}        # transport id -> manifest counters
    discrepancy = set()
    unknown_carrier_trip = False
    excluded = Counter()
    crew = {}         # virtual crew created by spawn(garrison=...), never boarded

    def identity(uid):
        owner, kind = born.get(uid, (None, None))
        live = world.units.get(uid)
        if live is not None:
            if owner is None and _is_int(getattr(live, "owner", None)):
                owner = live.owner
            kind = live.kind
        return owner, kind

    def spec(uid):
        owner, kind = identity(uid)
        if kind is None:
            return None
        if owner in world.players:
            found = world.players[owner].types.get(kind)
            if found is not None:
                return found
        return rules_types.get(kind)

    def is_ship(uid):
        s = spec(uid)
        if s is None or not all(hasattr(s, attr) for attr in ("transport", "speed", "medium")):
            return None
        return bool(s.transport and s.speed and s.medium == "water")

    def manifest(cid):
        if cid not in ships:
            owner, kind = identity(cid)
            ships[cid] = {
                "owner": owner,
                "kind": kind,
                "boarded": 0,
                "unloaded": 0,
                "lost": 0,
                "removed": 0,
                "unknown": 0,
                "aboard": 0,
                "sunk": None,
                "removed_at": None,
            }
        return ships[cid]

    def close(pid, outcome, why, tick=None, pos=None, landing=None):
        t = trip.pop(pid)
        t.update(
            outcome=outcome,
            ended=tick,
            landing=landing,
            landing_pos=list(pos) if pos is not None else None,
        )
        t["evidence"].append(why)
        trips.append(t)

    def close_discrepant(pid, why, tick=None):
        cid = trip[pid]["carrier"]
        if cid in ships:
            discrepancy.add(cid)
            ships[cid]["unknown"] += 1
            ships[cid]["aboard"] -= 1
        close(pid, "unknown", why, tick)

    for e in world.events:
        kind, uid, tick = e["event"], e["actor"], e["tick"]
        if kind == "spawn":
            owner = e.get("owner")
            owner = owner if _is_int(owner) else None
            kind_name = e.get("kind_name")
            kind_name = kind_name if isinstance(kind_name, str) and kind_name else None
            born[uid] = (owner, kind_name)
            crew[uid] = e.get("garrison", 0)
            here = land.label(e.get("pos"))
            if here is not None:
                anchor[uid] = (here, f"spawn@{tick}")
            else:
                anchor.pop(uid, None)
        elif kind == "boarded":
            cid = e["carrier"]
            ship = is_ship(cid)
            if ship is False:
                excluded["garrison_boarded"] += 1
                continue
            if uid in trip:
                close_discrepant(uid, f"reboarded@{tick}", tick)
            origin, source = anchor.get(uid, (None, "no_known_land"))
            owner, pkind = identity(uid)
            _, ckind = identity(cid)
            trip[uid] = {
                "passenger": uid,
                "seat": owner,
                "kind": pkind,
                "carrier": cid,
                "carrier_kind": ckind,
                "boarded": tick,
                "origin": origin,
                "evidence": [source],
            }
            if ship is None:
                unknown_carrier_trip = True
                trip[uid]["evidence"].append("carrier_kind_unknown")
            else:
                m = manifest(cid)
                m["boarded"] += 1
                m["aboard"] += 1
        elif kind == "unloaded":
            cid = e["carrier"]
            pos = e.get("pos")
            here = land.label(pos)
            ship = is_ship(cid)
            if ship is False:
                excluded["garrison_unloaded"] += 1
                anchor.pop(uid, None)
                if here is not None:  # leaving a building is a real, known position
                    anchor[uid] = (here, f"garrison_exit@{tick}")
                continue
            open_trip = trip.get(uid)
            if open_trip is None or open_trip["carrier"] != cid:
                if open_trip is not None:
                    close_discrepant(uid, f"landed_from_other_carrier@{tick}", tick)
                if ship:
                    discrepancy.add(cid)
                owner, pkind = identity(uid)
                unpaired.append({
                    "passenger": uid,
                    "seat": owner,
                    "kind": pkind,
                    "carrier": cid,
                    "tick": tick,
                    "evidence": "unload_without_board",
                })
            else:
                outcome, why = land.judge(open_trip["origin"], here)
                if ship is None:
                    outcome, why = "unknown", "carrier_kind_unknown"
                close(uid, outcome, why, tick, pos, here)
            if ship:
                m = manifest(cid)
                m["unloaded"] += 1
                m["aboard"] -= 1
            anchor.pop(uid, None)
            if here is not None:
                anchor[uid] = (here, f"unload@{tick}")
        elif kind == "death":
            reason = e.get("reason")
            reason = reason if isinstance(reason, str) and reason else None
            if uid in ships:
                if reason in _SEA_LOSS_REASONS:
                    ships[uid]["sunk"] = tick
                elif reason in _REMOVED_DEATH_REASONS:
                    ships[uid]["removed_at"] = tick
            if uid in trip:
                cid = trip[uid]["carrier"]
                if cid not in ships:
                    tag = f"death:{reason}@{tick}" if reason else f"death_reason_unknown@{tick}"
                    close(uid, "unknown", tag, tick)
                elif reason in _SEA_LOSS_REASONS:
                    ships[cid]["lost"] += 1
                    ships[cid]["aboard"] -= 1
                    close(uid, "lost_at_sea", f"death:{reason}@{tick}", tick)
                elif reason in _REMOVED_DEATH_REASONS:
                    ships[cid]["removed"] += 1
                    ships[cid]["aboard"] -= 1
                    close(uid, "removed", f"death:{reason}@{tick}", tick)
                else:
                    ships[cid]["unknown"] += 1
                    ships[cid]["aboard"] -= 1
                    tag = f"death:{reason}@{tick}" if reason else f"death_reason_unknown@{tick}"
                    close(uid, "unknown", tag, tick)
            anchor.pop(uid, None)
        elif kind == "removed":
            reason = e.get("reason")
            reason = reason if isinstance(reason, str) and reason else None
            if uid in ships:
                ships[uid]["removed_at"] = tick
            if uid in trip:
                cid = trip[uid]["carrier"]
                tag = f"removed:{reason}@{tick}" if reason else f"removed@{tick}"
                if cid not in ships:
                    close(uid, "unknown", tag, tick)
                else:
                    ships[cid]["removed"] += 1
                    ships[cid]["aboard"] -= 1
                    close(uid, "removed", tag, tick)
            anchor.pop(uid, None)

    for pid in sorted(trip):
        cid = trip[pid]["carrier"]
        live = world.units.get(pid)
        carrier_live = world.units.get(cid)
        if cid not in ships:
            close(pid, "unknown", "carrier_kind_unknown")
        elif live is not None and carrier_live is not None and live.inside == cid:
            close(pid, "aboard_at_end", f"inside@{world.tick}")
        else:
            close_discrepant(pid, "final_state_disagrees")

    aboard_by_ship = Counter()
    for live in world.units.values():
        if live.inside and is_ship(live.inside) is True:
            aboard_by_ship[live.inside] += 1
            if live.inside not in ships:
                manifest(live.inside)
    for cid, live in world.units.items():
        if cid not in ships and is_ship(cid) is True and live.capacity_used != crew.get(cid, 0):
            manifest(cid)
            discrepancy.add(cid)

    for cid, m in ships.items():
        live = world.units.get(cid)
        m["crew"] = crew.get(cid, 0)
        m["capacity_used"] = live.capacity_used if live is not None else None
        conserved = (
            m["aboard"] >= 0
            and m["boarded"] == m["unloaded"] + m["lost"] + m["removed"] + m["unknown"] + m["aboard"]
        )
        if live is None:
            matches_live = m["aboard"] == 0 and aboard_by_ship[cid] == 0
        else:
            matches_live = (
                m["aboard"] == aboard_by_ship[cid]
                and m["aboard"] + m["crew"] == live.capacity_used
            )
        m["balanced"] = conserved and matches_live and cid not in discrepancy

    trips.sort(key=lambda t: (t["boarded"], t["passenger"]))
    seats = {}

    def seat(owner):
        return seats.setdefault(
            str(owner),
            {**dict.fromkeys(OUTCOMES, 0), "unpaired_unloads": 0, "passengers": []},
        )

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
        "excluded": {
            "garrison_boarded": excluded["garrison_boarded"],
            "garrison_unloaded": excluded["garrison_unloaded"],
        },
        "balanced": (
            all(m["balanced"] for m in ships.values())
            and not unpaired
            and not unknown_carrier_trip
        ),
    }
