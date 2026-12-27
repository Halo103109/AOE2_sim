"""Referee diagnostics for directed land access before any controller acts.

The single shortest-route query in metrics is a separate measurement. Here
we inspect every candidate departure and every mobile opening villager.
"""
from __future__ import annotations

from collections import deque
from copy import copy
from math import floor, hypot

from ..map import CARDINAL


def departures(grid, starts):
    return {s: [(floor(x), floor(y)) for x, y in grid.around(p, 4, "land")]
            for s, p in starts.items()}


def _targets(grid, point):
    """Indices whose cell interior meets the same radius-3 goal as Grid.route."""
    x, y = point
    for j in range(max(0, floor(y)-3), min(grid.height, floor(y)+4)):
        for i in range(max(0, floor(x)-3), min(grid.width, floor(x)+4)):
            u = min(i+.999999, max(i+.000001, x))
            v = min(j+.999999, max(j+.000001, y))
            if hypot(u-x, v-y) <= 3:
                yield j*grid.width+i


def _costs(grid, targets, ground, illustrate):
    """0-1 BFS from all possible arrivals. Pay once for a forested goal too.

    Blocking both diagonal corner cuts makes cardinal connectivity sufficient,
    even after clearing a chosen set of cells. A minimum-cost simple path
    never needs to buy the same cell twice.
    """
    width = grid.width
    queue = deque()
    cost = [-1]*len(ground)
    via = [-1]*len(ground) if illustrate else None
    for i in targets:
        if ground[i]:
            cost[i] = int((i % width, i // width) in grid.forest)
            if cost[i]:
                queue.append(i)
            else:
                queue.appendleft(i)
    while queue:
        i = queue.popleft()
        x, y = i % width, i // width
        for dx, dy in CARDINAL:
            a, b = x+dx, y+dy
            if not (0 <= a < width and 0 <= b < grid.height):
                continue
            k = b*width+a
            if not ground[k] or cost[k] != -1:
                continue
            # Fronts leave the deque in nondecreasing cost order. Every
            # incoming edge to a given cell adds exactly the same weight.
            tree = (a, b) in grid.forest
            cost[k] = cost[i]+tree
            if via is not None:
                via[k] = i
            if tree:
                queue.append(k)
            else:
                queue.appendleft(k)
    return cost, via


def _best(indices, cost):
    return min(((cost[i], i) for i in indices if cost[i] >= 0), default=(None, None))


def _example(grid, start, via):
    cells = []
    while start != -1:
        x, y = start % grid.width, start // grid.width
        if (x, y) in grid.forest:
            cells.append([x, y])
        start = via[start]
    return cells


def land_links(grid, starts, exits, workers, labels, *, examples=None):
    """No building removal, unit relocation, forest change or AI disclosure."""
    def indices(cells):
        return [y*grid.width+x for x, y in cells]

    ground = None
    links = []
    for target, pos in sorted(starts.items()):
        goals = list(_targets(grid, pos))
        regions = {labels[i] for i in goals} - {0}
        cost = via = None
        for origin in sorted(starts):
            if origin == target:
                continue
            a, b = indices(exits[origin]), indices(workers[origin])
            direct = sum(labels[i] in regions for i in a)
            can_walk = sum(labels[i] in regions for i in b)
            link = dict(origin=int(origin), target=int(target), exits=len(a), openExits=direct,
                        workers=len(b), openWorkers=can_walk, exitTrees=0 if direct else None,
                        workerTrees=0 if can_walk else None)
            links.append(link)
            if not grid.forest or ((not a or direct) and (not b or can_walk)):
                continue
            if ground is None:
                # set_forest replaces an immutable set on the copy. Preserve
                # terrain, solid buildings, walkable lots and TC courtyards.
                cleared = copy(grid)
                cleared.set_forest(())
                ground = cleared.navigation_mask("land")
            if cost is None:
                cost, via = _costs(grid, goals, ground, examples is not None)
            if not direct and a:
                n, source = _best(a, cost)
                link["exitTrees"] = n
                if examples is not None and n:
                    examples[f"{origin}-{target}"] = _example(grid, source, via)
            if not can_walk and b:
                link["workerTrees"] = _best(b, cost)[0]
    return sorted(links, key=lambda row: (row["origin"], row["target"]))
