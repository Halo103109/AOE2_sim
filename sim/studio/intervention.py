"""Manual changes to a paused world, for a trusted local referee only.

``amend(world, change)`` never touches its input. It returns an amended deep copy and a
JSON summary, or raises without any effect. Two exact JSON objects are accepted::

    {"op": "add", "owner": 1, "kind": "knight", "points": [[8.5, 9.5], ...]}
    {"op": "move", "units": [{"owner": 1, "id": 4294967297, "pos": [8.5, 9.5]}, ...]}

``id`` is ``Own.id`` as listed in that seat's own observation, never a contact handle.
Neither summaries nor error messages contain unit ids: rows follow the input order.

Placement follows the engine's movement rules: the centre must be on an open cell of the
unit's medium, and mobile units must not overlap. A batch is judged by its final layout, so
units may swap places. Technology, cost and population limits are not checked, exactly like
``World.spawn``. Added units still count towards the population.

A moved unit becomes idle. It keeps its health, cooldown, cargo, stance and passengers.
Clocks, random streams, resources, statistics and past events are preserved. Observations
cached by a caller are stale afterwards. A recorded session cannot replay a change that is
missing from its log.
"""
from __future__ import annotations

from copy import deepcopy
from math import hypot

from ..economy import audit
from ..model import Order
from ..world import World

MAX_UNITS = 100
_EDGE = 1e-9    # two bodies may touch


def amend(world, change):
    """Return ``(new_world, summary)``. Bad requests raise ValueError."""
    if not isinstance(world, World):
        raise TypeError("expected a World")
    if type(change) is not dict or type(change.get("op")) is not str:
        raise ValueError("expected an object with an op")
    apply = {"add": _add, "move": _move}.get(change["op"])
    if apply is None:
        raise ValueError("op must be add or move")
    if world.outcome is not None:
        raise ValueError("the game is over")
    w = deepcopy(world)
    # Record pending sightings before anything moves. The result must not depend on
    # whether the caller happened to observe the paused world first.
    w._refresh()
    summary = apply(w, change)
    w._aura_specs = None
    w._dirty = True
    w._refresh()
    if w.systems is not None and w.systems.objectives is not None:
        w.systems.objectives.sync(w)
    try:
        audit(w)
    except AssertionError as exc:
        # Audit messages contain referee ids. Keep them in the chained cause only.
        raise RuntimeError("the amended world violates an engine invariant") from exc
    return w, summary


def _keys(row, names, label):
    if type(row) is not dict or set(row) != set(names):
        raise ValueError(f"{label} needs exactly the fields {', '.join(names)}")


def _batch(rows, label):
    if type(rows) is not list or not 1 <= len(rows) <= MAX_UNITS:
        raise ValueError(f"{label} must be a list of 1 to {MAX_UNITS} entries")
    return rows


def _seat(w, owner):
    if type(owner) is not int or owner not in w.players:
        raise ValueError("unknown owner")
    if w.players[owner].defeated:
        raise ValueError("owner is defeated")
    return w.players[owner]


def _point(w, value, label):
    # Compare before converting: a huge JSON integer does not fit in a float.
    if (type(value) is not list or len(value) != 2
            or any(type(v) not in (int, float) for v in value)
            or not (0 <= value[0] < w.grid.width and 0 <= value[1] < w.grid.height)):
        raise ValueError(f"{label} needs a finite position on the map")
    return float(value[0]) + 0., float(value[1]) + 0.    # no negative zero


def _mobile(spec):
    return bool(spec.speed) and not spec.footprint


def _place(w, bodies, moved=frozenset()):
    """Check final ``(label, point, spec)`` rows against terrain, others and each other."""
    fixed = []
    for u in w.units.values():
        if not u.inside and u.id not in moved:
            spec = w.spec(u)
            if not spec.footprint:      # structures are part of the grid
                fixed.append((u.x, u.y, spec.radius))
    for label, point, spec in bodies:
        if not w.grid.allows(point, spec.medium):
            raise ValueError(f"{label} is on impassable terrain")
        if any(hypot(point[0]-x, point[1]-y) < spec.radius + r - _EDGE for x, y, r in fixed):
            raise ValueError(f"{label} overlaps another unit")
        fixed.append((*point, spec.radius))


def _add(w, change):
    _keys(change, ("op", "owner", "kind", "points"), "add")
    owner, kind = change["owner"], change["kind"]
    p = _seat(w, owner)
    kind = p.aliases.get(kind, kind) if type(kind) is str else None
    spec = p.types.get(kind)
    if spec is None or kind in p.disabled or not _mobile(spec):
        raise ValueError("kind must be a mobile unit available to the owner")
    points = [_point(w, value, f"points[{i}]")
              for i, value in enumerate(_batch(change["points"], "points"))]
    _place(w, [(f"points[{i}]", point, spec) for i, point in enumerate(points)])
    for point in points:
        w.spawn(owner, kind, point)
    return dict(op="add", tick=w.tick, owner=owner, kind=kind, count=len(points),
                points=[list(point) for point in points])


def _move(w, change):
    _keys(change, ("op", "units"), "move")
    plan, bodies = {}, []
    for i, row in enumerate(_batch(change["units"], "units")):
        label = f"units[{i}]"
        _keys(row, ("owner", "id", "pos"), label)
        p = _seat(w, row["owner"])
        u = w.units.get(row["id"]) if type(row["id"]) is int else None
        if u is None or u.owner != row["owner"]:
            raise ValueError(f"{label} is not a unit of its owner")
        if u.id in plan:
            raise ValueError(f"{label} is a duplicate")
        spec = p.types[u.kind]
        if not _mobile(spec) or u.builders_needed:
            raise ValueError(f"{label} is not a finished mobile unit")
        if u.inside:
            raise ValueError(f"{label} is garrisoned")
        plan[u.id] = u, _point(w, row["pos"], label)
        bodies.append((label, plan[u.id][1], spec))
    _place(w, bodies, plan.keys())
    rows = []
    for u, point in plan.values():
        before = u.pos
        _release(w, u)
        u.x, u.y = point
        w.event("repositioned", u.id, owner=u.owner, previous=before, pos=point)
        rows.append({"owner": u.owner, "kind": u.kind,
                     "from": [float(v) for v in before], "to": list(point)})
    _carry(w, plan)
    return dict(op="move", tick=w.tick, count=len(rows), units=rows)


def _release(w, u):
    """Drop the current order and every module's reference to it, as a new command would."""
    before = u.order
    u.assign(Order(u.id, "idle"))
    for p in w.players.values():
        p.work_seen.pop(u.id, None)     # it no longer builds beside the old site
    systems = w.systems
    if systems is None:
        return
    systems.replaced(w, u, before)      # forfeits an open trade route
    if systems.posture:
        # An already idle soldier can still be walking back to its old post.
        systems.posture.anchors.pop(u.id, None)
        systems.posture.routes.pop(u.id, None)
    if systems.objectives:
        systems.objectives._aim.pop(u.id, None)


def _carry(w, moved):
    """Passengers and relics share the position of their carrier."""
    touched = set(moved)
    for rider in w.units.values():
        host, seen = rider, set()
        while host.inside in w.units and host.id not in seen:
            seen.add(host.id)
            host = w.units[host.inside]
        if host is not rider and host.id in moved:
            rider.x, rider.y = host.pos
            touched.add(rider.id)
    if w.systems is not None and w.systems.objectives:
        for relic in w.systems.objectives._relics.values():
            if relic.state == "carried" and relic.carrier in touched:
                relic.pos = w.units[relic.carrier].pos
