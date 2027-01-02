"""Reachable land and water dropoff selection and local barrier verification.

Planning uses only the seat's known route grid (``w.routes[u.owner]``). Actual
delivery verifies real local passability on ``w.travel_grid(u.owner)``.
"""
from __future__ import annotations

from collections import deque
from math import floor, hypot

from .combat import separation, travel
from .map import CARDINAL


DELIVERY_REACH = 0.85


def _direct_stop(spec, building):
    return 0.8 + spec.radius + building.footprint / 2


def _approach_point(pos, dest, stop):
    dist = hypot(pos[0] - dest[0], pos[1] - dest[1])
    if dist <= stop + 1e-8:
        return pos
    ratio = max(0.0, 1.0 - stop / dist)
    return (pos[0] + (dest[0] - pos[0]) * ratio, pos[1] + (dest[1] - pos[1]) * ratio)


def path_length(start, path):
    total = 0.0
    prev = start
    for point in path:
        total += hypot(point[0] - prev[0], point[1] - prev[1])
        prev = point
    return total


def can_deliver_local(grid, pos, depot, building, medium):
    """True when ``pos`` has unobstructed local access to ``depot`` on ``grid``."""
    ux, uy = pos
    sx, sy = floor(ux), floor(uy)
    if not grid.open(sx, sy, medium):
        return False
    width = building.footprint
    if not width:
        return grid.straight(pos, depot.pos, medium)
    left = int(depot.x - width / 2)
    top = int(depot.y - width / 2)
    right = left + width
    bottom = top + width
    fx = min(max(sx, left), right - 1)
    fy = min(max(sy, top), bottom - 1)
    if sx == fx and sy == fy:
        return True
    if sx == fx:
        step = 1 if sy < fy else -1
        return all(grid.open(sx, y, medium) for y in range(sy, fy, step))
    if sy == fy:
        step = 1 if sx < fx else -1
        return all(grid.open(x, sy, medium) for x in range(sx, fx, step))
    dx = 1 if sx < fx else -1
    dy = 1 if sy < fy else -1
    if not (grid.open(fx - dx, fy, medium) and grid.open(fx, fy - dy, medium)):
        return False
    cx = left if sx < left else right
    cy = top if sy < top else bottom
    near = (cx - dx * 1e-6, cy - dy * 1e-6)
    return grid.straight(pos, near, medium)


def _berth_map(grid, depot, building, medium):
    """Open cardinal cells adjacent to ``depot``'s footprint, mapped to their face."""
    width = building.footprint
    left = int(depot.x - width / 2)
    top = int(depot.y - width / 2)
    right = left + width
    bottom = top + width
    berths = {}
    for x in range(left, right):
        if grid.open(x, top - 1, medium):
            berths[(x, top - 1)] = "N"
        if grid.open(x, bottom, medium):
            berths[(x, bottom)] = "S"
    for y in range(top, bottom):
        if grid.open(left - 1, y, medium):
            berths[(left - 1, y)] = "W"
        if grid.open(right, y, medium):
            berths[(right, y)] = "E"
    return berths, left, top, right, bottom


def adjacent_berths(grid, depot, building, medium, *, include_footprint=False):
    """Open cardinal cells adjacent to ``depot``'s footprint (optionally plus freed footprint)."""
    berths, left, top, right, bottom = _berth_map(grid, depot, building, medium)
    cells = set(berths)
    if include_footprint:
        for y in range(top, bottom):
            for x in range(left, right):
                if grid.open(x, y, medium):
                    cells.add((x, y))
    return cells


def _berth_groups(grid, depot, building, medium):
    """Partition open berth cells into locally connected components around the dock."""
    berths, left, top, right, bottom = _berth_map(grid, depot, building, medium)
    if not berths:
        return [], berths
    ring = {
        (x, y)
        for x in range(left - 1, right + 1)
        for y in range(top - 1, bottom + 1)
        if not (left <= x < right and top <= y < bottom) and grid.open(x, y, medium)
    }
    seen = set()
    groups = []
    for cell in berths:
        if cell in seen:
            continue
        seen.add(cell)
        queue = deque((cell,))
        group = []
        while queue:
            cx, cy = queue.popleft()
            if (cx, cy) in berths:
                group.append((cx, cy))
            for dx, dy in CARDINAL:
                nxt = (cx + dx, cy + dy)
                if nxt in ring and nxt not in seen:
                    seen.add(nxt)
                    queue.append(nxt)
        if group:
            groups.append(group)
    return groups, berths


def _direct_approach(routes, u, depot, spec, building, reach=DELIVERY_REACH):
    """Return ``(cost, stop)`` if ``u`` has a direct unobstructed straight delivery path."""
    if separation(u, depot, spec, building) <= reach:
        return None
    stop = _direct_stop(spec, building)
    end = _approach_point(u.pos, depot.pos, stop)
    if routes.straight(u.pos, end, spec.medium) and can_deliver_local(
        routes, end, depot, building, spec.medium
    ):
        return hypot(u.x - end[0], u.y - end[1]), stop
    return None


def _is_valid_berth_goal(routes, drops, w, goal, medium):
    gx, gy = goal
    cell = (floor(gx), floor(gy))
    if gx != cell[0] + 0.5 or gy != cell[1] + 0.5 or not routes.open(cell[0], cell[1], medium):
        return False
    for depot in drops:
        width = w.spec(depot).footprint
        if not width:
            # A zero-footprint (possibly mobile) depot: the goal is its current cell.
            if cell == (floor(depot.x), floor(depot.y)):
                return True
            continue
        left = int(depot.x - width / 2)
        top = int(depot.y - width / 2)
        right = left + width
        bottom = top + width
        cx, cy = cell
        if (left <= cx < right and cy in (top - 1, bottom)) or (
            top <= cy < bottom and cx in (left - 1, right)
        ):
            return True
    return False


def _truncate_at_berth(start, path, berths, routes, medium):
    for idx, pt in enumerate(path):
        if (floor(pt[0]), floor(pt[1])) in berths:
            trimmed = path[: idx + 1]
            goal = trimmed[-1]
            if routes.straight(start, goal, medium):
                return [goal], goal
            return trimmed, goal
    goal = path[-1]
    if routes.straight(start, goal, medium):
        return [goal], goal
    return path, goal


def _blocked_key(drops, version, u):
    # Depot cells are part of the key so a moved zero-footprint depot retests.
    drop_ids = tuple(sorted((v.id, floor(v.x), floor(v.y)) for v in drops))
    return ("dropoff_blocked", drop_ids, version, floor(u.x), floor(u.y))


def select_dropoff(w, u, drops, moves, *, reach=DELIVERY_REACH):
    """Deliver immediately if locally unobstructed, else steer toward the best reachable depot.

    Returns the ``depot`` unit when immediate delivery is permitted, or ``None``
    after planning movement (or waiting blocked with cargo preserved).
    """
    spec = w.spec(u)
    routes = w.routes[u.owner]
    version = w.route_version(u.owner)
    physical = w.travel_grid(u.owner)
    axis = w.players[u.owner].slot.facing
    facing = axis or 1

    if len(drops) == 1:
        ordered = drops
    elif axis:
        ordered = sorted(
            drops,
            key=lambda v: (
                round(separation(u, v, spec, w.spec(v)), 9),
                v.x * axis,
                v.y,
                v.id,
            ),
        )
    else:
        ordered = sorted(
            drops,
            key=lambda v: (separation(u, v, spec, w.spec(v)), v.id),
        )

    # 1. Immediate delivery check against real physical local passability.
    for depot in ordered:
        building = w.spec(depot)
        if separation(u, depot, spec, building) <= reach and can_deliver_local(
            physical, u.pos, depot, building, spec.medium
        ):
            # Delivery succeeds here: drop any blocked or cached-route state.
            u.blocked = 0
            u.path_goal = ()
            u.path.clear()
            return depot

    # 2. Reuse cached unreachable state until known obstacles or available depots change.
    if u.blocked and u.path_goal == _blocked_key(ordered, version, u):
        u.blocked += 1
        return None

    # 3. Fast path: Euclidean-nearest depot is directly reachable without barriers.
    nearest = ordered[0]
    nearest_direct = _direct_approach(routes, u, nearest, spec, w.spec(nearest), reach=reach)
    if nearest_direct is not None:
        travel(w, u, nearest.pos, nearest_direct[1], moves)
        return None

    # 4. Reuse active valid path on unchanged known map to avoid per-tick A*.
    if u.path and len(u.path_goal) == 4 and u.path_goal[3] == version:
        gx, gy, gstop, _ = u.path_goal
        if gstop == 0.0 and _is_valid_berth_goal(routes, ordered, w, (gx, gy), spec.medium):
            travel(w, u, (gx, gy), 0.0, moves)
            return None
        for depot in ordered:
            building = w.spec(depot)
            if (gx, gy) == depot.pos and gstop == _direct_stop(spec, building):
                if _direct_approach(routes, u, depot, spec, building, reach=reach) is not None:
                    travel(w, u, depot.pos, gstop, moves)
                    return None
                break

    # 5. Evaluate reachable depots on known routes (direct candidates first, then berth A*).
    best = None  # (rank, goal, stop, precomputed_path)
    best_cost = float("inf")
    direct_ids = set()

    for depot in ordered:
        building = w.spec(depot)
        direct = _direct_approach(routes, u, depot, spec, building, reach=reach)
        if direct is None:
            continue
        direct_ids.add(depot.id)
        cost, stop = direct
        rank = (round(cost, 9), depot.x * facing, depot.y, depot.id)
        if best is None or rank < best[0]:
            best = (rank, depot.pos, stop, None)
            best_cost = cost

    for depot in ordered:
        if depot.id in direct_ids:
            continue
        building = w.spec(depot)
        if not building.footprint:
            # Route into the depot's own cell without a stop radius: A* forbids
            # corner cuts, so a cell merely near the depot (behind a wall or
            # across a diagonal) never counts. Delivery happens en route.
            stop = 0.8 + spec.radius
            if hypot(u.x - depot.x, u.y - depot.y) - stop >= best_cost + 1e-9:
                continue
            path = routes.route(u.pos, depot.pos, spec.medium, 0.0, facing)
            if not path:
                continue
            cost = max(0.0, path_length(u.pos, path) - stop)
            goal = (floor(depot.x) + 0.5, floor(depot.y) + 0.5)
            rank = (round(cost, 9), depot.x * facing, depot.y, depot.id)
            if best is None or rank < best[0]:
                best = (rank, goal, 0.0, path)
                best_cost = cost
            continue

        groups, berths = _berth_groups(routes, depot, building, spec.medium)
        if not groups:
            continue

        group_reps = []
        for group in groups:
            by_face = {}
            for cell in group:
                cx, cy = cell[0] + 0.5, cell[1] + 0.5
                key = (round(hypot(u.x - cx, u.y - cy), 9), cx * facing, cy)
                face = berths[cell]
                if face not in by_face or key < by_face[face][0]:
                    by_face[face] = (key, (cx, cy), face)
            reps = sorted(by_face.values(), key=lambda item: item[0])
            group_reps.append(reps)
        group_reps.sort(key=lambda reps: reps[0][0])

        for reps in group_reps:
            if reps[0][0][0] >= best_cost + 1e-9:
                continue
            first_point = reps[0][1]
            path = routes.route(u.pos, first_point, spec.medium, 0.0, facing)
            if not path:
                # Entire locally connected berth group is unreachable on known routes.
                continue
            trimmed, goal = _truncate_at_berth(u.pos, path, berths, routes, spec.medium)
            cost = path_length(u.pos, trimmed)
            rank = (round(cost, 9), goal[0] * facing, goal[1], depot.id)
            if best is None or rank < best[0]:
                best = (rank, goal, 0.0, trimmed)
                best_cost = cost
            checked_faces = {reps[0][2], berths.get((floor(goal[0]), floor(goal[1])))}

            for key, pt, face in reps[1:]:
                if face in checked_faces or key[0] >= best_cost + 1e-9:
                    continue
                checked_faces.add(face)
                alt = routes.route(u.pos, pt, spec.medium, 0.0, facing)
                if not alt:
                    continue
                trimmed, goal = _truncate_at_berth(u.pos, alt, berths, routes, spec.medium)
                checked_faces.add(berths.get((floor(goal[0]), floor(goal[1]))))
                cost = path_length(u.pos, trimmed)
                rank = (round(cost, 9), goal[0] * facing, goal[1], depot.id)
                if best is None or rank < best[0]:
                    best = (rank, goal, 0.0, trimmed)
                    best_cost = cost

    if best is not None:
        _, goal, stop, precomputed = best
        if precomputed is not None:
            u.path = list(precomputed)
            u.path_goal = (goal[0], goal[1], stop, version)
            u.blocked = 0
        travel(w, u, goal, stop, moves)
        return None

    # No reachable depot on known routes: preserve cargo and report blocked once.
    w.event("blocked", u.id, pos=u.pos, destination=nearest.pos)
    u.path.clear()
    u.path_goal = _blocked_key(ordered, version, u)
    u.blocked = 1
    return None


select_water_dropoff = select_dropoff
