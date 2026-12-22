"""View-only formation layout and coordinated march/assault commands.

Computes safe, reachable per-unit ``Order`` tuples using only the public map
rows, declarative rules, and one seat's ``View``. Never reads referee state.
"""
from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Sequence
import heapq
from math import ceil, floor, hypot, isfinite, sqrt

from .map import Grid
from .model import Order, Point, View
from .rules import Rules, integer

SHAPES = ("line", "box", "column", "staggered", "spread", "flank")
VERBS = ("move", "assault")

_Q = 1 << 28
_INV_Q = 1.0 / _Q
_DIAG = 1.4142135623730951


def _validate_facing(facing):
    if type(facing) is not int or facing not in (-1, 1):
        raise ValueError("facing must be -1 or 1")
    return facing


def _validate_shape(shape):
    if not isinstance(shape, str) or shape not in SHAPES:
        raise ValueError(f"shape must be one of {SHAPES}, got {shape!r}")
    return shape


def _validate_verb(verb):
    if not isinstance(verb, str) or verb not in VERBS:
        raise ValueError(f"verb must be one of {VERBS}, got {verb!r}")
    return verb


def _validate_spacing(spacing):
    if type(spacing) not in (int, float) or not isfinite(spacing) or spacing <= 0:
        raise ValueError(f"spacing must be a finite number > 0, got {spacing!r}")
    return float(spacing)


def _validate_rows(rows):
    if isinstance(rows, (str, bytes)) or not isinstance(rows, Sequence):
        raise ValueError("rows must be a sequence of map row strings")
    return Grid(rows)


def _validate_destination(grid, destination):
    if not grid.contains(destination):
        raise ValueError(f"destination must be a finite point inside the map, got {destination!r}")
    return (float(destination[0]), float(destination[1]))


def _validate_actors(actors):
    if isinstance(actors, (str, bytes, dict)) or not isinstance(actors, Iterable):
        raise ValueError("actors must be an iterable of positive integer unit IDs")
    seen = set()
    out = []
    for item in actors:
        uid = integer(item, 1)
        if uid not in seen:
            seen.add(uid)
            out.append(uid)
    return tuple(out)


def _effective_types(rules, view):
    return rules.profile(view.civ, view.techs)[0]


def _mapped_obstacles(view, rules):
    """Collect seat-known solid buildings using only public rules and this seat's View."""
    mapped = []
    for u in view.own:
        spec = rules.types.get(u.kind)
        if spec and spec.footprint and u.kind not in rules.supplies:
            mapped.append((u.kind, u.pos, u.id))
    for c in (*view.visible, *view.memory):
        spec = rules.types.get(c.kind)
        if spec and spec.footprint and c.kind not in rules.supplies:
            mapped.append((c.kind, c.pos, -c.id))
    return mapped, frozenset((kind, pos) for kind, pos, _ in mapped)


def _stamp_grid(grid, mapped, rules):
    for kind, pos, uid in mapped:
        spec = rules.types[kind]
        for cell in grid.footprint(pos, spec.dimensions):
            if 0 <= cell[0] < grid.width and 0 <= cell[1] < grid.height:
                grid.solid[cell] = uid
    return grid


def _known_grid(rows, view, rules):
    """Build a seat-local navigation grid using only public terrain and known buildings."""
    grid = _validate_rows(rows)
    mapped, grid_sig = _mapped_obstacles(view, rules)
    return _stamp_grid(grid, mapped, rules), grid_sig


def _quantize(point, width, height, facing):
    """Mirror-safe binary-fraction coordinates strictly inside the map."""
    x = min(width - _INV_Q, max(_INV_Q, float(point[0])))
    y = min(height - _INV_Q, max(_INV_Q, float(point[1])))
    zx = round(x * _Q) * _INV_Q
    zy = round(y * _Q) * _INV_Q
    if zx <= 0.0:
        zx = _INV_Q
    elif zx >= width:
        zx = width - _INV_Q
    elif zx.is_integer():
        zx += facing * _INV_Q
    if zy <= 0.0:
        zy = _INV_Q
    elif zy >= height:
        zy = height - _INV_Q
    return (zx, zy)


def _tier(spec):
    """0: frontline melee/siege-ram, 1: ranged combat, 2: worker/support/unarmed."""
    if spec.attack <= 0 or spec.gathers or spec.transport:
        return 2
    if spec.reach < 1.0:
        return 0
    return 1


def _band_key(spec):
    tier = _tier(spec)
    if tier != 1:
        return (tier, 0)
    if spec.reach < 3.5:
        return (1, 0)
    if spec.reach < 7.0:
        return (1, 1)
    return (1, 2)


def _role_sort_key(unit, spec, facing):
    return (
        _band_key(spec),
        round(spec.reach, 6),
        round(spec.minimum, 6),
        -spec.hp,
        round(spec.radius, 6),
        round(unit.pos[0] * facing, 7),
        round(unit.pos[1], 7),
        unit.id,
    )


def _heading(origin, target, facing):
    """Unit forward and mirror-symmetric lateral vectors."""
    dx = target[0] - origin[0]
    dy = target[1] - origin[1]
    length = hypot(dx, dy)
    if length <= 1e-6:
        fx, fy = float(facing), 0.0
    else:
        fx, fy = dx / length, dy / length
    # Multiplying the perpendicular by facing guarantees exact x-reflection symmetry.
    lat = (-facing * fy, facing * fx)
    return (fx, fy), lat


def _cardinal_neighbors(facing):
    return ((facing, 0), (-facing, 0), (0, 1), (0, -1))


def _octile_neighbors(facing):
    return (
        (facing, 0, 1.0),
        (-facing, 0, 1.0),
        (0, 1, 1.0),
        (0, -1, 1.0),
        (facing, 1, _DIAG),
        (facing, -1, _DIAG),
        (-facing, 1, _DIAG),
        (-facing, -1, _DIAG),
    )


def _flood_component(grid, start_cell, medium, facing):
    """4-connected open component (exact match to no-corner-cut Grid.route reachability)."""
    visited = set()
    queue = deque()
    sx, sy = start_cell
    if grid.open(sx, sy, medium):
        visited.add((sx, sy))
        queue.append((sx, sy))
    else:
        # Unit standing on a temporarily non-open cell: step out to adjacent open cells.
        for dx, dy in _cardinal_neighbors(facing):
            nx, ny = sx + dx, sy + dy
            if grid.open(nx, ny, medium) and (nx, ny) not in visited:
                visited.add((nx, ny))
                queue.append((nx, ny))
    step_dirs = _cardinal_neighbors(facing)
    while queue:
        x, y = queue.popleft()
        for dx, dy in step_dirs:
            nx, ny = x + dx, y + dy
            if (nx, ny) not in visited and grid.open(nx, ny, medium):
                visited.add((nx, ny))
                queue.append((nx, ny))
    return visited


def _distance_field(grid, anchor_cell, medium, facing, *, max_dist=None, allowed=None):
    """8-connected shortest path distance field without diagonal corner cutting."""
    ax, ay = anchor_cell
    if not grid.open(ax, ay, medium):
        return {}
    dists = {(ax, ay): 0.0}
    heap = [(0.0, ax * facing, ay)]
    steps = _octile_neighbors(facing)
    while heap:
        cost, oriented, y = heapq.heappop(heap)
        x = oriented * facing
        if cost > dists[x, y]:
            continue
        if max_dist is not None and cost > max_dist:
            break
        for dx, dy, weight in steps:
            nx, ny = x + dx, y + dy
            if allowed is not None and (nx, ny) not in allowed:
                continue
            if not grid.open(nx, ny, medium):
                continue
            if dx and dy and not (grid.open(x + dx, y, medium) and grid.open(x, y + dy, medium)):
                continue
            ncost = cost + weight
            if max_dist is not None and ncost > max_dist + 1e-9:
                continue
            if ncost + 1e-12 < dists.get((nx, ny), float("inf")):
                dists[nx, ny] = ncost
                heapq.heappush(heap, (ncost, nx * facing, ny))
    return dists


def _partition_by_component(grid, units, destination, medium, facing):
    """Group units into reachable components and select each component's anchor."""
    dest_open = grid.allows(destination, medium)
    if dest_open and all(grid.straight(u.pos, destination, medium) for u in units):
        return [(units, None, destination)]

    components = []
    unit_comp = {}
    for u in units:
        cell = (floor(u.pos[0]), floor(u.pos[1]))
        found = None
        for idx, comp_cells in enumerate(components):
            if cell in comp_cells:
                found = idx
                break
        if found is None:
            comp_cells = _flood_component(grid, cell, medium, facing)
            found = len(components)
            components.append(comp_cells)
        unit_comp[u.id] = found

    grouped = [[] for _ in components]
    for u in units:
        grouped[unit_comp[u.id]].append(u)

    dest_cell = (floor(destination[0]), floor(destination[1]))
    result = []
    for members, comp_cells in zip(grouped, components):
        if not members:
            continue
        if dest_open and dest_cell in comp_cells:
            anchor = destination
        elif comp_cells:
            best_cell = min(
                comp_cells,
                key=lambda c: (
                    round(hypot(c[0] + 0.5 - destination[0], c[1] + 0.5 - destination[1]), 9),
                    (c[0] + 0.5) * facing,
                    c[1] + 0.5,
                ),
            )
            anchor = (best_cell[0] + 0.5, best_cell[1] + 0.5)
        else:
            # Degenerate fallback: unit has no open neighbor at all; keep its own tile center.
            anchor = members[0].pos
        result.append((members, comp_cells, anchor))
    return result


def _ideal_slots(units, types, shape, spacing):
    """Return list of (fwd_offset, lat_offset, group_tag) aligned with ranked units."""
    n = len(units)
    if n == 0:
        return []
    if n == 1:
        return [(0.0, 0.0, 0)]

    max_r = max(types[u.kind].radius for u in units)
    base_sep = max(spacing, 2.0 * max_r + 0.12)

    if shape == "box":
        cols = ceil(sqrt(n))
        rows = ceil(n / cols)
        coords = []
        for r in range(rows):
            for c in range(cols):
                layer = min(r, rows - 1 - r, c, cols - 1 - c)
                fwd_off = ((rows - 1) / 2.0 - r) * base_sep
                lat_off = (c - (cols - 1) / 2.0) * base_sep
                coords.append((layer, -round(fwd_off, 7), round(abs(lat_off), 7), round(lat_off, 7), fwd_off, lat_off))
        coords.sort()
        # Perimeter slots (layer 0) first -> frontline melee surrounds inner ranged/support core.
        return [(fwd_off, lat_off, layer) for layer, _, _, _, fwd_off, lat_off in coords[:n]]

    # Group ranked units into combat/reach bands so frontline stays ahead of backline.
    bands = []
    for u in units:
        key = _band_key(types[u.kind])
        if not bands or bands[-1][0] != key:
            bands.append((key, [u]))
        else:
            bands[-1][1].append(u)

    if shape == "column":
        lat_step = base_sep
        dep_step = max(spacing, 2.0 * max_r + 0.15)
        max_files = 1 if n <= 3 else 2
        stagger = 0.0
    elif shape == "staggered":
        lat_step = base_sep * 1.35
        dep_step = base_sep * 1.25
        max_files = max(3, ceil(sqrt(n * 2.2)))
        stagger = 0.5 * lat_step
    elif shape == "spread":
        lat_step = max(spacing * 1.75, 2.0 * max_r + 0.65)
        dep_step = max(spacing * 1.75, 2.0 * max_r + 0.65)
        max_files = max(3, ceil(sqrt(n * 2.0)))
        stagger = 0.5 * lat_step
    elif shape == "flank":
        lat_step = base_sep
        dep_step = base_sep
        gap = max(2.5, 2.0 * lat_step)
        rows_spec = []
        for band_idx, (_, band_units) in enumerate(bands):
            m = len(band_units)
            per_wing_width = max(2, ceil(sqrt(m)))
            wing_rows = ceil(m / (2 * per_wing_width))
            rem = m
            for _ in range(wing_rows):
                take = min(rem, 2 * per_wing_width)
                left_n = (take + 1) // 2
                right_n = take - left_n
                rows_spec.append((band_idx, left_n, right_n))
                rem -= take
        total_rows = len(rows_spec)
        slots = []
        for row_idx, (band_idx, left_n, right_n) in enumerate(rows_spec):
            fwd_off = ((total_rows - 1) / 2.0 - row_idx) * dep_step
            for i in range(left_n):
                lat_off = -(gap / 2.0 + i * lat_step)
                slots.append((fwd_off, lat_off, band_idx))
            for i in range(right_n):
                lat_off = gap / 2.0 + i * lat_step
                slots.append((fwd_off, lat_off, band_idx))
        return slots
    else:
        # "line"
        lat_step = base_sep
        dep_step = base_sep
        max_files = max(4, ceil(sqrt(n * 2.5)))
        stagger = 0.0

    rank_rows = []
    for band_idx, (_, band_units) in enumerate(bands):
        m = len(band_units)
        num_rows = ceil(m / max_files)
        base_per, extra = divmod(m, num_rows)
        for r in range(num_rows):
            count = base_per + (1 if r < extra else 0)
            rank_rows.append((band_idx, count))

    total_rows = len(rank_rows)
    slots = []
    for row_idx, (band_idx, count) in enumerate(rank_rows):
        fwd_off = ((total_rows - 1) / 2.0 - row_idx) * dep_step
        shift = stagger if (row_idx % 2 == 1) else 0.0
        for f in range(count):
            lat_off = (f - (count - 1) / 2.0) * lat_step + shift
            slots.append((fwd_off, lat_off, band_idx))
    return slots


def _overlaps(point, radius, taken, pad=0.04):
    px, py = point
    for ox, oy, r in taken:
        if hypot(px - ox, py - oy) < radius + r + pad - 1e-9:
            return True
    return False


def _overlap_score(point, radius, taken):
    px, py = point
    count = 0
    penetration = 0.0
    for ox, oy, r in taken:
        d = hypot(px - ox, py - oy)
        need = radius + r + 0.04
        if d < need:
            count += 1
            penetration += need - d
    return (count, round(penetration, 7))


def _resolve_slots(grid, medium, anchor, fwd, lat, ideal_slots, radii, dist_field, blockers, facing):
    """Map ideal formation slots onto open, reachable, non-overlapping coordinates."""
    if not ideal_slots:
        return []

    anchor_cell = (floor(anchor[0]), floor(anchor[1]))
    if not dist_field:
        # Completely sealed/degenerate case: keep valid quantized points inside the map.
        return [_quantize(anchor, grid.width, grid.height, facing) for _ in ideal_slots]

    # Prepare candidate cell pool sorted by path distance from anchor.
    ordered_cells = sorted(
        dist_field.items(),
        key=lambda item: (round(item[1], 7), item[0][0] * facing, item[0][1]),
    )
    # Cap candidate pool to keep placement fast while still accommodating large formations.
    pool_limit = max(96, len(ideal_slots) * 12)
    cell_pool = ordered_cells[:pool_limit]
    sub_offsets = (
        (0.5, 0.5),
        (0.5 - 0.24 * facing, 0.26),
        (0.5 + 0.24 * facing, 0.26),
        (0.5 - 0.24 * facing, 0.74),
        (0.5 + 0.24 * facing, 0.74),
    )

    placed = []
    placed_with_r = []
    all_blockers = list(blockers)

    for (fwd_off, lat_off, _tag), radius in zip(ideal_slots, radii):
        ix = anchor[0] + fwd_off * fwd[0] + lat_off * lat[0]
        iy = anchor[1] + fwd_off * fwd[1] + lat_off * lat[1]

        # 1. Try the exact ideal continuous point if it is in-bounds, open, reachable without huge detour, and clear.
        accepted = None
        if 0.0 <= ix < grid.width and 0.0 <= iy < grid.height:
            cand = _quantize((ix, iy), grid.width, grid.height, facing)
            ccell = (floor(cand[0]), floor(cand[1]))
            d_path = dist_field.get(ccell)
            if d_path is not None and grid.open(ccell[0], ccell[1], medium):
                d_euclid = hypot(cand[0] - anchor[0], cand[1] - anchor[1])
                if d_path <= d_euclid * 1.65 + 3.5:
                    if not _overlaps(cand, radius, placed_with_r) and not _overlaps(cand, radius, all_blockers):
                        accepted = cand

        # 2. Search reachable cell centers first (preferring zero overlaps).
        if accepted is None:
            best_key = None
            best_pt = None
            for (cx, cy), d_path in cell_pool:
                cand = _quantize((cx + 0.5, cy + 0.5), grid.width, grid.height, facing)
                ov_self = _overlaps(cand, radius, placed_with_r)
                ov_blk = _overlaps(cand, radius, all_blockers)
                tier = 0 if (not ov_self and not ov_blk) else (1 if not ov_self else 2)
                if best_key is not None and tier > best_key[0]:
                    continue
                d_ideal = hypot(cand[0] - ix, cand[1] - iy)
                d_anchor = hypot(cand[0] - anchor[0], cand[1] - anchor[1])
                detour = max(0.0, d_path - d_anchor - 2.0)
                score = (
                    tier,
                    round(d_ideal + 0.35 * detour, 7),
                    round(d_path, 7),
                    round(cand[0] * facing, 7),
                    round(cand[1], 7),
                )
                if best_key is None or score < best_key:
                    best_key = score
                    best_pt = cand

            # 3. If all cell centers collide with placed members (e.g. tight choke / small pocket),
            # try sub-tile positions inside reachable cells before allowing overlap.
            if best_key is None or best_key[0] == 2:
                sub_best_key = None
                sub_best_pt = None
                for (cx, cy), d_path in cell_pool[: max(24, len(ideal_slots) * 3)]:
                    for ox, oy in sub_offsets:
                        cand = _quantize((cx + ox, cy + oy), grid.width, grid.height, facing)
                        if not grid.allows(cand, medium):
                            continue
                        ov_self_score = _overlap_score(cand, radius, placed_with_r)
                        ov_blk_score = _overlap_score(cand, radius, all_blockers)
                        d_ideal = hypot(cand[0] - ix, cand[1] - iy)
                        d_anchor = hypot(cand[0] - anchor[0], cand[1] - anchor[1])
                        detour = max(0.0, d_path - d_anchor - 2.0)
                        score = (
                            ov_self_score[0],
                            ov_self_score[1],
                            ov_blk_score[0],
                            ov_blk_score[1],
                            round(d_ideal + 0.35 * detour, 7),
                            round(d_path, 7),
                            round(cand[0] * facing, 7),
                            round(cand[1], 7),
                        )
                        if sub_best_key is None or score < sub_best_key:
                            sub_best_key = score
                            sub_best_pt = cand
                if sub_best_pt is not None:
                    best_pt = sub_best_pt

            accepted = best_pt if best_pt is not None else _quantize(
                (anchor_cell[0] + 0.5, anchor_cell[1] + 0.5), grid.width, grid.height, facing
            )

        placed.append(accepted)
        placed_with_r.append((accepted[0], accepted[1], radius))

    return placed


def _hungarian(cost):
    """Exact minimum-cost square assignment (Kuhn-Munkres). Deterministic for fixed row/col order."""
    n = len(cost)
    if n == 0:
        return []
    if n == 1:
        return [0]
    u = [0.0] * (n + 1)
    v = [0.0] * (n + 1)
    p = [0] * (n + 1)
    way = [0] * (n + 1)
    for i in range(1, n + 1):
        p[0] = i
        j0 = 0
        minv = [float("inf")] * (n + 1)
        used = [False] * (n + 1)
        while True:
            used[j0] = True
            i0 = p[j0]
            delta = float("inf")
            j1 = 0
            row = cost[i0 - 1]
            for j in range(1, n + 1):
                if not used[j]:
                    cur = row[j - 1] - u[i0] - v[j]
                    if cur < minv[j] - 1e-12:
                        minv[j] = cur
                        way[j] = j0
                    if minv[j] < delta - 1e-12:
                        delta = minv[j]
                        j1 = j
            for j in range(n + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break
    assignment = [0] * n
    for j in range(1, n + 1):
        if p[j] > 0:
            assignment[p[j] - 1] = j - 1
    return assignment


def _assign_group(units, slots, facing, *, prev_slots=None, sticky_bonus=0.0):
    """Match a homogeneous band of units to resolved slots minimizing crossing distance."""
    n = len(units)
    if n == 0:
        return {}
    if n == 1:
        return {units[0].id: slots[0]}

    # Sort rows and columns with mirror-symmetric keys before solving assignment.
    ordered_units = sorted(
        units,
        key=lambda u: (round(u.pos[0] * facing, 7), round(u.pos[1], 7), u.id),
    )
    ordered_slots = sorted(
        slots,
        key=lambda pt: (round(pt[0] * facing, 7), round(pt[1], 7)),
    )

    if n <= 48:
        matrix = []
        for u in ordered_units:
            prev = prev_slots.get(u.id) if prev_slots else None
            row = []
            for pt in ordered_slots:
                d = round(hypot(u.pos[0] - pt[0], u.pos[1] - pt[1]), 7)
                if prev is not None and sticky_bonus > 0 and hypot(prev[0] - pt[0], prev[1] - pt[1]) < 0.75:
                    d = max(0.0, d - sticky_bonus)
                row.append(d)
            matrix.append(row)
        perm = _hungarian(matrix)
        return {ordered_units[i].id: ordered_slots[perm[i]] for i in range(n)}

    # Greedy + 2-opt fallback for very large bands (> 48 units in one tier).
    used = [False] * n
    perm = [0] * n
    for i, u in enumerate(ordered_units):
        best_j = min(
            (j for j in range(n) if not used[j]),
            key=lambda j: (round(hypot(u.pos[0] - ordered_slots[j][0], u.pos[1] - ordered_slots[j][1]), 7), j),
        )
        used[best_j] = True
        perm[i] = best_j
    for _ in range(2):
        improved = False
        for i in range(n):
            ui = ordered_units[i]
            for j in range(i + 1, n):
                uj = ordered_units[j]
                pi, pj = ordered_slots[perm[i]], ordered_slots[perm[j]]
                cur = hypot(ui.pos[0] - pi[0], ui.pos[1] - pi[1]) + hypot(uj.pos[0] - pj[0], uj.pos[1] - pj[1])
                alt = hypot(ui.pos[0] - pj[0], ui.pos[1] - pj[1]) + hypot(uj.pos[0] - pi[0], uj.pos[1] - pi[1])
                if alt + 1e-7 < cur:
                    perm[i], perm[j] = perm[j], perm[i]
                    improved = True
        if not improved:
            break
    return {ordered_units[i].id: ordered_slots[perm[i]] for i in range(n)}


def _plan_component(
    grid,
    types,
    members,
    comp_cells,
    anchor,
    medium,
    shape,
    spacing,
    facing,
    blockers,
    *,
    locked_heading=None,
    prev_slots=None,
    sticky_bonus=0.0,
):
    """Plan slots for one connected component of one medium."""
    ranked = sorted(members, key=lambda u: _role_sort_key(u, types[u.kind], facing))
    cx = sum(u.pos[0] for u in ranked) / len(ranked)
    cy = sum(u.pos[1] for u in ranked) / len(ranked)
    fwd, lat = locked_heading if locked_heading is not None else _heading((cx, cy), anchor, facing)

    ideal = _ideal_slots(ranked, types, shape, spacing)
    anchor_cell = (floor(anchor[0]), floor(anchor[1]))
    if comp_cells is None:
        max_extent = max((hypot(f, l) for f, l, _ in ideal), default=2.0)
        dist_field = _distance_field(grid, anchor_cell, medium, facing, max_dist=max(10.0, max_extent + 8.0))
    else:
        dist_field = _distance_field(grid, anchor_cell, medium, facing, allowed=comp_cells)

    radii = [types[u.kind].radius for u in ranked]
    resolved = _resolve_slots(grid, medium, anchor, fwd, lat, ideal, radii, dist_field, blockers, facing)

    # Assign units to resolved slots within each role group so ranks stay ordered without crossings.
    assignments = {}
    buckets = {}
    for u, slot, (_, _, tag) in zip(ranked, resolved, ideal):
        key = (tag, _band_key(types[u.kind])) if shape == "box" else (tag,)
        b = buckets.setdefault(key, ([], []))
        b[0].append(u)
        b[1].append(slot)
    for key in sorted(buckets):
        u_list, s_list = buckets[key]
        assignments.update(
            _assign_group(u_list, s_list, facing, prev_slots=prev_slots, sticky_bonus=sticky_bonus)
        )

    return assignments, (fwd, lat), anchor, dist_field


def _plan_all(
    view,
    rules,
    rows,
    actor_ids,
    destination,
    shape,
    spacing,
    facing,
    *,
    locked_headings=None,
    prev_slots=None,
    sticky_bonus=0.0,
    grid=None,
    types=None,
):
    if grid is None:
        grid, _ = _known_grid(rows, view, rules)
    dest = _validate_destination(grid, destination)
    if types is None:
        types = _effective_types(rules, view)

    own_by_id = {u.id: u for u in view.own}
    controllable = []
    for uid in actor_ids:
        u = own_by_id.get(uid)
        if u is None or u.inside:
            continue
        spec = types.get(u.kind)
        if spec is None or spec.speed <= 0:
            continue
        controllable.append(u)

    active_ids = {u.id for u in controllable}
    by_medium = {"land": [], "water": []}
    for u in controllable:
        by_medium[types[u.kind].medium].append(u)

    # Own non-member mobile units act as soft blockers on their medium.
    blockers_by_medium = {"land": [], "water": []}
    for u in view.own:
        if u.id in active_ids or u.inside:
            continue
        spec = types.get(u.kind)
        if spec is not None and spec.speed > 0:
            blockers_by_medium[spec.medium].append((u.pos[0], u.pos[1], spec.radius))

    assignments = {}
    headings = {}
    component_meta = []

    for medium in ("land", "water"):
        group = by_medium[medium]
        if not group:
            continue
        parts = _partition_by_component(grid, group, dest, medium, facing)
        locked = locked_headings.get(medium) if locked_headings else None
        for members, comp_cells, anchor in parts:
            comp_assign, heading, used_anchor, dist_field = _plan_component(
                grid,
                types,
                members,
                comp_cells,
                anchor,
                medium,
                shape,
                spacing,
                facing,
                blockers_by_medium[medium],
                locked_heading=locked,
                prev_slots=prev_slots,
                sticky_bonus=sticky_bonus,
            )
            assignments.update(comp_assign)
            if medium not in headings:
                headings[medium] = heading
            component_meta.append((medium, tuple(u.id for u in members), used_anchor, heading, dist_field))

    return assignments, headings, component_meta


def orders(view, rules, rows, actors, destination, *, shape="line", verb="move", spacing=1.0, facing=1):
    """Generate per-unit formation ``Order`` commands from one seat's ``View``.

    Parameters
    ----------
    view : View
        Read-only seat observation from ``World.observe(owner)``.
    rules : Rules
        Declarative rules object (unit definitions read from ``rules.types``).
    rows : Sequence[str]
        Public terrain map rows (``'.'``, ``'~'``, ``'#'``).
    actors : Iterable[int]
        Requested actor IDs belonging to ``view.owner``. Non-own, missing,
        garrisoned, or immobile IDs are ignored so non-own units are never controlled.
    destination : tuple[float, float]
        Target coordinates inside the map.
    shape : str, optional
        One of ``"line"``, ``"box"``, ``"column"``, ``"staggered"``, ``"spread"``, ``"flank"``.
    verb : str, optional
        ``"move"`` or ``"assault"``.
    spacing : float, optional
        Desired center-to-center spacing in tiles (positive finite number).
    facing : int, optional
        Seat local +x orientation (``1`` or ``-1``) for mirror-symmetric tie-breaks.
    """
    if not isinstance(view, View):
        raise ValueError("expected a View")
    if not isinstance(rules, Rules):
        raise ValueError("expected Rules")
    _validate_shape(shape)
    _validate_verb(verb)
    spacing = _validate_spacing(spacing)
    facing = _validate_facing(facing)
    actor_ids = _validate_actors(actors)

    assignments, _, _ = _plan_all(
        view, rules, rows, actor_ids, destination, shape, spacing, facing
    )
    return tuple(Order(uid, verb, point=assignments[uid]) for uid in sorted(assignments))


class Formation:
    """Stateful coordinated formation controller for march, assault, and regrouping.

    Tracks a squad across ticks using only ``View`` observations:
    - Reassigns and compacts slots on deaths, reinforcements, or newly scouted obstacles.
    - Coordinates march progress so faster units pause for slow siege units or stragglers.
    - Emits minimal diff orders to avoid wiping unit A* navigation and aiming every tick.
    """

    def __init__(
        self,
        rules,
        rows,
        actors,
        destination,
        *,
        shape="line",
        verb="move",
        spacing=1.0,
        facing=1,
        cohesion=3.0,
        wait_for_slow=True,
        retarget_threshold=0.6,
        reissue_interval=1.0,
        rally_tolerance=0.75,
        stall_s=6.0,
    ):
        if not isinstance(rules, Rules):
            raise ValueError("expected Rules")
        grid = _validate_rows(rows)
        self.rules = rules
        self.rows = grid.rows
        self.destination = _validate_destination(grid, destination)
        self.shape = _validate_shape(shape)
        self.verb = _validate_verb(verb)
        self.spacing = _validate_spacing(spacing)
        self.facing = _validate_facing(facing)
        if type(cohesion) not in (int, float) or not isfinite(cohesion) or cohesion <= 0:
            raise ValueError("cohesion must be a finite number > 0")
        if type(wait_for_slow) is not bool:
            raise ValueError("wait_for_slow must be a boolean")
        if type(retarget_threshold) not in (int, float) or not isfinite(retarget_threshold) or retarget_threshold < 0:
            raise ValueError("retarget_threshold must be a finite number >= 0")
        if type(reissue_interval) not in (int, float) or not isfinite(reissue_interval) or reissue_interval < 0:
            raise ValueError("reissue_interval must be a finite number >= 0")
        if type(rally_tolerance) not in (int, float) or not isfinite(rally_tolerance) or rally_tolerance <= 0:
            raise ValueError("rally_tolerance must be a finite number > 0")
        if type(stall_s) not in (int, float) or not isfinite(stall_s) or stall_s <= 0:
            raise ValueError("stall_s must be a finite number > 0")

        self.cohesion = float(cohesion)
        self.wait_for_slow = wait_for_slow
        self.retarget_threshold = float(retarget_threshold)
        self.reissue_interval = float(reissue_interval)
        self.rally_tolerance = float(rally_tolerance)
        self.stall_s = float(stall_s)

        self._members = list(_validate_actors(actors))
        self._slots: dict[int, Point] = {}
        self._headings: dict[str, tuple[Point, Point]] = {}
        self._components = ()
        self._holding: set[int] = set()
        self._last_issue: dict[int, int] = {}
        self._progress: dict[int, tuple[float, int]] = {}
        self._grid: Grid | None = None
        self._grid_sig = None
        self._profile_key = None
        self._types = None
        self._planned_sig = None
        self._dirty = True

    def _types_for(self, view):
        key = (view.civ, view.techs)
        if key != self._profile_key:
            self._types = self.rules.profile(*key)[0]
            self._profile_key = key
        return self._types

    def _grid_for(self, view):
        mapped, grid_sig = _mapped_obstacles(view, self.rules)
        if self._grid is None or grid_sig != self._grid_sig:
            self._grid = _stamp_grid(Grid(self.rows), mapped, self.rules)
            self._grid_sig = grid_sig
            return self._grid, grid_sig, True
        return self._grid, grid_sig, False

    @property
    def members(self):
        return tuple(self._members)

    @property
    def slots(self):
        return dict(self._slots)

    @property
    def waiting(self):
        return frozenset(self._holding)

    def add(self, actors):
        """Add reinforcing actor IDs to the formation."""
        extra = _validate_actors(actors)
        existing = set(self._members)
        added = False
        for uid in extra:
            if uid not in existing:
                existing.add(uid)
                self._members.append(uid)
                added = True
        if added:
            self._dirty = True

    def remove(self, actors):
        """Remove actor IDs from the formation."""
        drop = set(_validate_actors(actors))
        before = len(self._members)
        self._members = [uid for uid in self._members if uid not in drop]
        for uid in drop:
            self._slots.pop(uid, None)
            self._holding.discard(uid)
            self._last_issue.pop(uid, None)
            self._progress.pop(uid, None)
        if len(self._members) != before:
            self._dirty = True

    def set_destination(self, destination, *, shape=None, verb=None, spacing=None):
        """Redirect the formation, optionally updating shape, verb, or spacing."""
        grid = self._grid if self._grid is not None else Grid(self.rows)
        new_dest = _validate_destination(grid, destination)
        new_shape = self.shape if shape is None else _validate_shape(shape)
        new_verb = self.verb if verb is None else _validate_verb(verb)
        new_spacing = self.spacing if spacing is None else _validate_spacing(spacing)

        self.destination = new_dest
        self.shape = new_shape
        self.verb = new_verb
        self.spacing = new_spacing
        self._slots.clear()
        self._headings.clear()
        self._holding.clear()
        self._progress.clear()
        self._dirty = True

    def arrived(self, view):
        """True when all active formation members are within ``rally_tolerance`` of their slots."""
        if not isinstance(view, View):
            raise ValueError("expected a View")
        own_by_id = {u.id: u for u in view.own}
        types = self._types_for(view)
        active = [
            own_by_id[uid]
            for uid in self._members
            if uid in own_by_id
            and not own_by_id[uid].inside
            and (spec := types.get(own_by_id[uid].kind)) is not None
            and spec.speed > 0
        ]
        if not active:
            return False
        return all(
            uid.id in self._slots
            and hypot(uid.pos[0] - self._slots[uid.id][0], uid.pos[1] - self._slots[uid.id][1])
            <= self.rally_tolerance + 1e-7
            for uid in active
        )

    def _remaining_distance(self, grid, unit, slot, medium, anchor, heading, dist_field):
        if grid.straight(unit.pos, slot, medium):
            return hypot(unit.pos[0] - slot[0], unit.pos[1] - slot[1])
        cell = (floor(unit.pos[0]), floor(unit.pos[1]))
        d = dist_field.get(cell)
        if d is None:
            path = grid.route(unit.pos, slot, medium, 0.0, self.facing)
            if path:
                total = 0.0
                prev = unit.pos
                for wp in path:
                    total += hypot(wp[0] - prev[0], wp[1] - prev[1])
                    prev = wp
                return total
            return hypot(unit.pos[0] - slot[0], unit.pos[1] - slot[1])
        fwd = heading[0]
        slot_proj = (slot[0] - anchor[0]) * fwd[0] + (slot[1] - anchor[1]) * fwd[1]
        return max(0.0, d + slot_proj)

    def update(self, view, *, actors=None):
        """Advance formation state from ``view`` and return minimal diff ``Order`` commands."""
        if not isinstance(view, View):
            raise ValueError("expected a View")
        if actors is not None:
            new_list = list(_validate_actors(actors))
            if new_list != self._members:
                self._members = new_list
                self._dirty = True

        own_by_id = {u.id: u for u in view.own}
        types = self._types_for(view)

        # Permanently prune dead or non-own IDs; keep living garrisoned units in roster but skip until unloaded.
        kept = []
        active_units = []
        for uid in self._members:
            u = own_by_id.get(uid)
            if u is None:
                continue
            spec = types.get(u.kind)
            if spec is None or spec.speed <= 0:
                continue
            kept.append(uid)
            if not u.inside:
                active_units.append(u)

        if len(kept) != len(self._members):
            self._members = kept
            self._dirty = True

        active_set = frozenset(u.id for u in active_units)
        for uid in list(self._slots):
            if uid not in active_set:
                self._slots.pop(uid, None)
                self._holding.discard(uid)
                self._last_issue.pop(uid, None)
                self._progress.pop(uid, None)

        if not active_units:
            self._planned_sig = None
            self._components = ()
            self._dirty = False
            return ()

        grid, grid_sig, grid_changed = self._grid_for(view)
        planned_sig = (self._profile_key, frozenset((u.id, u.kind) for u in active_units))
        slot_blocked = any(
            uid not in self._slots or not grid.allows(self._slots[uid], types[own_by_id[uid].kind].medium)
            for uid in active_set
        )
        needs_plan = (
            self._dirty
            or planned_sig != self._planned_sig
            or slot_blocked
            or grid_changed
        )

        if needs_plan:
            sticky = 0.5 if self._slots else 0.0
            assignments, headings, comp_meta = _plan_all(
                view,
                self.rules,
                self.rows,
                [u.id for u in active_units],
                self.destination,
                self.shape,
                self.spacing,
                self.facing,
                locked_headings=self._headings if self._headings else None,
                prev_slots=self._slots if sticky > 0 else None,
                sticky_bonus=sticky,
                grid=grid,
                types=types,
            )
            self._slots = assignments
            for m, h in headings.items():
                self._headings.setdefault(m, h)
            self._components = comp_meta
            self._planned_sig = planned_sig
            self._dirty = False

        # Pace coordination: wait for slower siege units / stragglers within each connected component.
        stall_ticks = max(1, ceil(self.stall_s * view.hz - 1e-10))
        if self.wait_for_slow:
            for medium, comp_ids, anchor, heading, dist_field in self._components:
                members = [own_by_id[uid] for uid in comp_ids if uid in active_set and uid in self._slots]
                if len(members) < 2:
                    for u in members:
                        self._holding.discard(u.id)
                    continue

                rems = {}
                for u in members:
                    rem = round(
                        self._remaining_distance(grid, u, self._slots[u.id], medium, anchor, heading, dist_field),
                        7,
                    )
                    rems[u.id] = rem
                    prev = self._progress.get(u.id)
                    if prev is None or rem < prev[0] - 0.15 or u.id in self._holding:
                        self._progress[u.id] = (rem, view.tick)

                pacing = [
                    u.id
                    for u in members
                    if rems[u.id] > self.rally_tolerance
                    and (view.tick - self._progress[u.id][1] <= stall_ticks)
                ]
                if not pacing:
                    for u in members:
                        self._holding.discard(u.id)
                    continue

                max_rem = max(rems[uid] for uid in pacing)
                hold_thresh = round(self.cohesion, 7)
                resume_thresh = round(self.cohesion * 0.45, 7)
                for u in members:
                    lead = round(max_rem - rems[u.id], 7)
                    if u.id in self._holding:
                        if max_rem <= self.rally_tolerance or lead <= resume_thresh:
                            self._holding.discard(u.id)
                    elif lead > hold_thresh and rems[u.id] > self.rally_tolerance:
                        self._holding.add(u.id)
        else:
            self._holding.clear()

        # Emit minimal diff orders so existing A* paths and attack aiming are preserved.
        reissue_ticks = ceil(self.reissue_interval * view.hz - 1e-10)
        hold_verb = "guard" if self.verb == "assault" else "idle"
        emitted = []
        for u in sorted(active_units, key=lambda item: item.id):
            slot = self._slots[u.id]
            medium = types[u.kind].medium
            dist_to_slot = round(hypot(u.pos[0] - slot[0], u.pos[1] - slot[1]), 7)

            if u.id in self._holding:
                if u.order.verb != hold_verb:
                    emitted.append(Order(u.id, hold_verb))
                    self._last_issue[u.id] = view.tick
                continue

            if dist_to_slot <= self.rally_tolerance:
                if self.verb == "assault" and u.order.verb not in ("guard", "assault"):
                    emitted.append(Order(u.id, "guard"))
                    self._last_issue[u.id] = view.tick
                continue

            if u.order.verb == self.verb and u.order.point is not None:
                delta = round(hypot(u.order.point[0] - slot[0], u.order.point[1] - slot[1]), 7)
                still_open = grid.allows(u.order.point, medium)
                if still_open and delta < self.retarget_threshold:
                    continue
                if (
                    still_open
                    and delta < self.retarget_threshold * 2.0
                    and view.tick - self._last_issue.get(u.id, -10**9) < reissue_ticks
                ):
                    continue

            emitted.append(Order(u.id, self.verb, point=slot))
            self._last_issue[u.id] = view.tick

        return tuple(emitted)

    def __call__(self, view):
        return self.update(view)


__all__ = ["Formation", "SHAPES", "VERBS", "orders"]
