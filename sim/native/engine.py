"""Pack a single simulation tick. No player data or engine handles persist here."""
from __future__ import annotations

from array import array
from itertools import chain


def visibility(api, world, sources=None):
    """Return the same seen(seat, position) predicate as the Python spatial buckets.

    Contacts and livestock last seen *elsewhere* still need their old positions
    tested. Multiple observers and remembered contacts often share a point, so
    request each once. Every seat reads only its own row of the answer.
    """
    seats = {owner: i for i, owner in enumerate(world.players)}
    watches = array("d")
    points = {}
    for unit in world.units.values():
        if unit.inside:
            continue
        radius = 2.0 if unit.builders_needed else world.spec(unit).sight
        watches.extend((seats[unit.owner], unit.x, unit.y, radius))
        points[unit.pos] = None
    for p in world.players.values():
        for old in p.memory.values():
            points[old.pos] = None
    # An animal can walk away from the spot a seat remembers. Other resources
    # never move, and an empty memory is never tested again.
    if world.livestock:
        for p in world.players.values():
            for uid in world.livestock.animals:
                row = p.resources.get(uid)
                if row and row[3]:
                    points[row[2]] = None
    for node in world.nodes.values():
        points[node.pos] = None
    for x, y in sorted(world.passage.static):
        points[x + .5, y + .5] = None

    indices = {point: i for i, point in enumerate(points)}
    data = api.visible(watches, array("d", chain.from_iterable(points)), len(seats))
    offsets = {owner: seat * len(points) for owner, seat in seats.items()}
    if sources is None:
        def seen(owner, point):
            return data[offsets[owner] + indices[point]]
    else:
        # Shared vision is one hop. Never propagate a partner's merged mask.
        rows = {k: tuple(offsets[i] for i in ids) for k, ids in sources.items()}

        def seen(owner, point):
            idx = indices[point]
            return any(data[start + idx] for start in rows[owner])

    return seen


def steering(api, w, moves, sidestep):
    """Keep spatial iteration in insertion order and event delivery in order of proposals."""
    ids, bodies, offsets = array("Q"), array("d"), {}
    for u in w.units.values():
        if u.inside:
            continue
        spec = w.spec(u)
        if spec.footprint:
            continue
        dest = moves.get(u.id)
        x, y = dest if dest is not None else u.pos
        offsets[u.id] = 5 * len(ids)
        ids.append(u.id)
        bodies.extend((u.x, u.y, x, y, spec.radius, spec.speed,
                       w.players[u.owner].slot.facing, dest is not None, spec.medium == "water"))
    # Every proposal sees the full set of neighbors. A shared movement
    # calculation only applies to seats with the same physical gate rights.
    results = {}
    changes = []
    for uid in moves:
        unit = w.units[uid]
        grid = w.travel_grid(unit.owner)
        if grid not in results:
            results[grid] = api.advance(grid, ids, bodies, w.hz, sidestep)
        out = results[grid]
        i = offsets[uid]
        if out[i + 2]:
            unit.path.clear()
            unit.path_goal = ()
            w.event("sidestep", uid, pos=unit.pos, destination=(out[i + 3], out[i + 4]))
        x, y = out[i], out[i + 1]
        # An unshifted, unquantized step can end on integral waypoints.
        if not w.players[unit.owner].slot.facing and (x, y) == moves[uid]:
            x, y = moves[uid]
        changes.append((unit, x, y))
    return changes
