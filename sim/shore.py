"""Reachable bank experiment. Only immutable terrain participates in the region cache."""
from functools import lru_cache
from math import dist, floor

from .map import CARDINAL


@lru_cache(maxsize=4)
def _regions(rows):
    """Separate land only when *water itself* divides it.

    Count fords as connections. Ignore cliffs here, so neither cliffs nor
    unknown buildings can turn an ordinary destination into an island.
    Actual routing below still has to respect all known obstacles.
    """
    height, width = len(rows), len(rows[0])
    labels = [[0] * width for _ in rows]
    marker = 0
    for j, row in enumerate(rows):
        for i, tile in enumerate(row):
            if tile == "~" or labels[j][i]:
                continue
            marker += 1
            labels[j][i] = marker
            todo = [(i, j)]
            while todo:
                x, y = todo.pop()
                for dx, dy in CARDINAL:
                    a, b = x + dx, y + dy
                    if (0 <= a < width and 0 <= b < height and not labels[b][a]
                            and rows[b][a] != "~"):
                        labels[b][a] = marker
                        todo.append((a, b))
    return tuple(map(tuple, labels))


def _at(labels, pos):
    return labels[floor(pos[1])][floor(pos[0])]


def water_target(grid, start, goal):
    """Return a reason only for open water or genuinely water-separated land."""
    if not grid.contains(goal) or not grid.contains(start):
        return None
    kind = _at(grid.rows, goal)
    if kind == "~":
        return "water"
    if kind != ".":
        return None
    regions = _regions(grid.rows)
    region = _at(regions, start)
    if region and region != _at(regions, goal):
        return "island"
    return None


def bank_point(routes, start, goal, facing, *, previous=None):
    """Pick a reachable point on the worker's side. Never route across the water."""
    regions = _regions(routes.rows)
    region = _at(regions, start)
    if not region:
        return None
    cells = [p for p in routes.around(goal, 5, "land", facing=facing) if _at(regions, p) == region]
    if previous is not None and previous in cells:
        return previous
    cells.sort(key=lambda p: (dist(p, goal), dist(p, start), p[0] * facing, p[1]))
    for dest in cells[:8]:
        if (dist(start, dest) <= 1e-8 or routes.straight(start, dest, "land")
                or routes.route(start, dest, "land", 0, facing)):
            return dest
    return None
