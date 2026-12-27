"""Terrain memory for fixed-map controllers. The referee alone has unobserved cells.

Use the same sight sources as World._visibility, sampled at cell centres. Unknown
ground is an optimistic level plain for exploration, not a terrain observation.
The mask, observations and known forest all live on a branchable policy Grid.
"""
from __future__ import annotations

from itertools import islice
from math import ceil, floor, sqrt

from ..map import Grid
from ..settlement import _detect_shore


def empty(w):
    grid = Grid.plain(w.grid.width, w.grid.height)
    if w.grid.town_center_core:
        grid.town_center_core = w.grid.town_center_core
    if getattr(w, "construction", None) and w.construction.wood_rallies is not None:
        grid.wood_rally = True
    grid.explored = ("0"*grid.width,) * grid.height
    grid.observed_prey = {}
    grid.observed_sites = 0
    return grid


def _observe(grid, actual, sources, *, current=False):
    # Scan only the rows under a sight circle. Slice tests run in C and skip
    # stationary units on most ticks, without iterating over the whole map.
    known = list(grid.explored)
    visible = ["0"*grid.width]*grid.height if current else None
    changes = {}
    for px, py, r in sources:
        left, top, radius2 = px-.5, py-.5, r*r
        for y in range(max(0, floor(top-r)), min(grid.height, ceil(top+r)+1)):
            dy = y+.5-py
            dy2 = dy*dy
            if dy2 > radius2:
                continue
            half = sqrt(radius2-dy2)
            # Round outwards, then test both ends with World._visibility's
            # exact distance predicate. At a tangent, subtraction followed by
            # sqrt can otherwise lose a cell or reveal one through the fog.
            a, b = floor(left-half), ceil(left+half)
            dx = a+.5-px
            if dx*dx+dy2 > radius2:
                a += 1
            dx = b+.5-px
            if dx*dx+dy2 > radius2:
                b -= 1
            a, b = max(0, a), min(grid.width, b+1)
            if a < b and visible is not None:
                visible[y] = visible[y][:a] + "1"*(b-a) + visible[y][b:]
            if a < b and "0" in known[y][a:b]:
                known[y] = known[y][:a] + "1"*(b-a) + known[y][b:]
                changes.setdefault(y, []).append((a, b))
    if visible is not None:
        # A scout can leave a known area without revealing any additional terrain.
        grid.visible_rows = tuple(visible)
    if not changes:
        return False
    rows, heights = list(grid.rows), list(grid.heights)
    for y, spans in changes.items():
        row, z = rows[y], heights[y]
        for a, b in spans:
            row = row[:a] + actual.rows[y][a:b] + row[b:]
            z = z[:a] + actual.heights[y][a:b] + z[b:]
        rows[y], heights[y] = row, z
    grid.rows, grid.heights, grid.explored = tuple(rows), tuple(heights), tuple(known)
    grid.revision += 1
    return True


def terrain(controller):
    return controller.seat.grid if hasattr(controller, "seat") else controller.grid


def _remember_prey(grid, known, prey):
    # World._observe assigns -1, -2, ... in discovery order. Read just the
    # newly appended suffix, not the referee's list of undiscovered objects.
    count = len(known)
    if count == grid.observed_sites:
        return
    if prey:
        for offset, uid in enumerate(islice(reversed(known), count-grid.observed_sites)):
            if uid in prey:
                grid.observed_prey[offset-count] = prey[uid]
    grid.observed_sites = count


def refresh(w, controllers):
    """Called even between two decisions, so a scout cannot miss a strip of ground."""
    w._refresh()
    groups = {k: [] for k in w.players}
    for unit in w.units.values():
        if not unit.inside:
            r = 2. if unit.builders_needed else w.spec(unit).sight
            groups[unit.owner].append((unit.x, unit.y, r))
    for k, policy in controllers.items():
        grid = terrain(policy)
        viewers = w.systems.vision(w, k) if w.systems else (k,)
        sources = (disk for owner in viewers for disk in groups[owner])
        changed = _observe(grid, w.grid, sources, current=hasattr(policy, "seat"))
        # Routes know only seen trees and remember them until a witnessed change.
        forest = w.routes[k].forest
        if forest != grid.forest:
            grid.set_forest(forest)
        _remember_prey(grid, w.players[k].resources, getattr(w, "fixed_prey", None))
        helper = getattr(policy, "support", policy)
        if grid is not helper.grid:
            if grid.town_center_core:
                helper.grid.town_center_core = grid.town_center_core
            helper.grid.rows, helper.grid.heights = grid.rows, grid.heights
            helper.grid.explored = grid.explored
            helper.grid.forest, helper.grid.revision = grid.forest, grid.revision
        if changed:
            # A coast may first come into view many decisions after spawn.
            helper.shore = _detect_shore(grid.rows, "coast", helper.home)
            helper.terrain_kind = "coast" if helper.shore is not None else "open"
