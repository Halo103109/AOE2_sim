"""Referee-only static reachability of land supplies in an imported opening.

The world supplies actual footprints, occupied forest tiles and movement masks.
No result from this module is used by the controllers or the simulation.
"""
from __future__ import annotations

from math import dist, floor, hypot

from ..map import CARDINAL
from .routes import departures, land_links


# No estimates for moving livestock, ships, hunting, farming or future clearings.
SOURCES = ("berry", "gold_vein", "stone_vein", "forest")


def _regions(grid, seeds):
    """Label components containing initial worker cells or candidate exits.

    A permitted diagonal can always be replaced by two cardinal steps. This
    proves reachability without running A* once per villager per resource.
    """
    width, height = grid.width, grid.height
    mask = grid.navigation_mask("land")
    labels = [0] * len(mask)
    label = 0
    for x, y in seeds:
        index = y*width+x
        if labels[index] or not mask[index]:
            continue
        label += 1
        labels[index] = label
        stack = [(x, y)]
        while stack:
            i, j = stack.pop()
            for dx, dy in CARDINAL:
                a, b = i+dx, j+dy
                if 0 <= a < width and 0 <= b < height:
                    k = b*width+a
                    if mask[k] and not labels[k]:
                        labels[k] = label
                        stack.append((a, b))
    return labels


def _targets(grid, labels, point):
    """Components reaching the one-tile work radius used by economy._collect."""
    width = grid.width
    x, y = point
    tx, ty = floor(x), floor(y)
    result = set()
    for j in range(max(0, ty-1), min(grid.height, ty+2)):
        for i in range(max(0, tx-1), min(width, tx+2)):
            label = labels[j*width+i]
            if label and label not in result:
                # Same open cell interior as Grid.route, including corners of
                # blocked tree cells. A centre-only test undercounts edge access.
                a = min(i+.999999, max(i+.000001, x))
                b = min(j+.999999, max(j+.000001, y))
                if hypot(x-a, y-b) <= 1:
                    result.add(label)
    return result


def opening_access(world, starts, nodes, worker, *, examples=None):
    grid = world.grid
    actors = {k: [] for k in starts}
    for u in world.units.values():
        key = str(u.owner)
        if (key in actors and u.kind == worker and not u.inside and not u.builders_needed
                and grid.allows(u.pos, "land")):
            actors[key].append(tuple(map(floor, u.pos)))

    exits = departures(grid, starts)
    seeds = {p for groups in (actors, exits) for group in groups.values() for p in group}
    labels = _regions(grid, seeds)
    sites = [(row, _targets(grid, labels, row["pos"])) for row in nodes
             if row["source"] in SOURCES and row["medium"] == "land" and row["amount"] > 0]
    seats = {}
    for key, home in starts.items():
        origins = {labels[y*grid.width+x] for x, y in actors[key]}
        if not origins:
            seats[key] = dict(workers=0, nearest=None, supplyWithin15=None, blockedWithin15=None)
            continue
        reachable, blocked = (dict.fromkeys(SOURCES, 0) for _ in range(2))
        nearest = dict.fromkeys(SOURCES)
        for item, goals in sites:
            source, d = item["source"], dist(home, item["pos"])
            if not origins.isdisjoint(goals):
                if nearest[source] is None or d < nearest[source]:
                    nearest[source] = d
                if d <= 15:
                    reachable[source] += item["amount"]
            elif d <= 15:
                blocked[source] += item["amount"]
        seats[key] = dict(workers=len(actors[key]), supplyWithin15=reachable, blockedWithin15=blocked,
                          nearest={s: round(v, 3) if v is not None else None for s, v in nearest.items()})
    spread = None
    if len(seats) > 1 and all(s["workers"] for s in seats.values()):
        spread = {}
        for source in SOURCES:
            values = [s["supplyWithin15"][source] for s in seats.values()]
            spread[source] = max(values)-min(values)
    links = land_links(grid, starts, exits, actors, labels, examples=examples)
    return dict(seats=seats, supplySpreadWithin15=spread, landLinks=links)
