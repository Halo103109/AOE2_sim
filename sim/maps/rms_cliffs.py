"""Cliff walks on a 3 by 3 lattice, using only terrain and elevation.

The output is the centreline for Grid collision. The simulator does not
generate sprite data, object references, or a game scenario. Calibration
cases, restrictions, and unresolved shoreline cells are documented in
docs/maps-validation.md.
"""
from __future__ import annotations

from .projection import BEACH, FORD, WATER
from .rms_frontiers import mix
from .rms_land import _diagonal


_WET = WATER | FORD
_COAST = _WET - {15}
_FROZEN = {32, 33, 34}
_STEPS = ((0, -1), (1, 0), (0, 1), (-1, 0))
# Trial order is not a rotation of the heading. The last direction is
# available only for the first step. Repeated directions are unnecessary.
_TRY = ((0, 1, 2), (1, 2, 0), (2, 3, 1, 0), (3, 1, 2))
_RING = ((-1, -1), (0, -1), (1, -1), (1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0))
DECORATIONS = {0: 3, 1: 0, 4: 0, 6: 1, 9: 6, 10: 0, 12: 15, 14: 0, 16: 0, 32: 0, 70: 0}


def _clear(cells, w, x, y, radius, charge):
    left, right = max(0, x-radius), min(w, x+radius+1)
    top, bottom = max(0, y-radius), min(w, y+radius+1)
    charge((right-left)*(bottom-top))
    for j in range(top, bottom):
        for i in range(left, right):
            cells.pop((i, j), None)


def _origins(b, distance):
    w = b.size//3
    b.charge(2*b.size*b.size)
    cells = {}
    wet = [bytearray(w) for _ in range(w)]
    for y in range(w):
        for x in range(w):
            left, top = 3*x, 3*y
            if any(t in _WET or t == 35 for row in b.tiles[top:top+3] for t in row[left:left+3]):
                wet[y][x] = 1
                continue
            z = b.levels[top][left]
            if all(row[left:left+3] == [z]*3 for row in b.levels[top:top+3]):
                cells[x, y] = z
    if distance and any(any(row) for row in wet):
        # Each blocked square is a product of two intervals. Expand along
        # x first so a large requested distance cannot trigger area^2 work.
        near = [bytearray(row.find(1, max(0, x-distance), min(w, x+distance+1)) >= 0
                          for x in range(w)) for row in wet]
        for x, y in list(cells):
            b.charge(min(w, 2*distance+1))
            if any(row[x] for row in near[max(0, y-distance):y+distance+1]):
                del cells[x, y]
    for area in b.lands:
        x, y = area.centre
        _clear(cells, w, x//3, y//3, 7, b.charge)
    return {(x, y): level for (x, y), level in cells.items()
            if any((x+dx, y+dy) in cells for dx, dy in _STEPS)}


def _walk(b, cells, start, length, curl):
    level = cells.pop(start)
    path = [start]
    x, y = start
    heading = b.land_rng.bounded(4)
    for step in range(length):
        b.charge(4)
        turn = b.land_rng.bounded(100)
        if turn < curl:
            heading = (heading+(-1 if turn < curl//2 else 1)) % 4
        for d in _TRY[heading][:(3 if step else 4)]:
            dx, dy = _STEPS[d]
            key = x+dx, y+dy
            if cells.get(key) == level:
                del cells[key]
                path.append(key)
                x, y = key
                break
        else:
            break
    path.reverse()
    return path


def _water(b, previous, end, marker):
    """Locally repair narrow water beside a marked line before global shores."""
    grid, n = b.tiles, b.size
    x, y = previous
    u, v = end
    lo, hi = min(x, u)-3, max(x, u)+4
    top, bottom = min(y, v)-3, max(y, v)+4
    last, repeats = -1, 0
    while True:
        lo, hi = max(0, lo-1), min(n, hi+1)
        top, bottom = max(0, top-1), min(n, bottom+1)
        b.charge((hi-lo)*(bottom-top))
        if not any(t in _WET for row in grid[max(0, top-1):bottom+1] for t in row[max(0, lo-1):hi+1]):
            return
        changes = 0
        for diagonal in (False, True):
            b.charge((hi-lo)*(bottom-top))
            for j in range(top, bottom):
                for i in range(lo, hi):
                    if grid[j][i] in _WET:
                        continue
                    flags = [0 <= i+dx < n and 0 <= j+dy < n and grid[j+dy][i+dx] in _WET
                             for dx, dy in _RING]
                    if diagonal:
                        bridge = _diagonal(*flags)
                    else:
                        bridge = flags[1] and flags[5] or flags[3] and flags[7]
                    if bridge:
                        for (dx, dy), change in zip(_RING, flags):
                            if change:
                                grid[j+dy][i+dx] = marker
                        changes += 1
        if not changes:
            break
        repeats += changes == last
        if repeats == 5:
            break
        last = changes
    for j in range(top, bottom):
        for i in range(lo, hi):
            t = grid[j][i]
            if t in _WET:
                continue
            neighbour = _FROZEN if t in BEACH else _COAST
            if any(0 <= i+dx < n and 0 <= j+dy < n and grid[j+dy][i+dx] in neighbour
                   for dx, dy in _RING):
                grid[j][i] = 37 if t in _FROZEN or t == 35 or t in BEACH else 2


def _mark(b, path, previous, straight, water):
    line = []
    for k, (x, y) in enumerate(path):
        end = 3*x+1, 3*y+1
        if k:
            dx, dy = x-path[k-1][0], y-path[k-1][1]
            segment = [(end[0]-dx*t, end[1]-dy*t) for t in (3, 2, 1, 0)]
            line.extend(segment[1:])
        else:
            segment = [end]
            line.append(end)
        for i, j in segment:
            tile = b.tiles[j][i]
            previous.setdefault((i, j), tile)
            if tile not in DECORATIONS:
                b.issues.add("review", "cliff_decoration", f"地形 {tile} 的悬崖装饰消耗未知，按零估算", b.at)
            for _ in range(DECORATIONS.get(tile, 0)):
                b.land_rng.raw()
        if water:
            _water(b, segment[0], end, 70)
        for i, j in segment:
            b.tiles[j][i] = 16
        if water:
            _water(b, segment[0], end, 16)

    # A join can refresh an adjacent straight segment. Account for these
    # random choices even though no graphics are needed for the simulator.
    for incoming, (x, y), outgoing in zip(path, path[1:], path[2:]):
        for dx, dy in _STEPS:
            key = x+dx, y+dy
            if key != incoming and key in straight:
                b.land_rng.raw()
        if incoming[0] == outgoing[0] or incoming[1] == outgoing[1]:
            b.land_rng.raw()
            straight.add((x, y))
    if len(path) > 1:
        b.cliff_paths.append(line)
        b.occupied.update(line)


def ridges(b, limits, lengths, curl, gap, coast):
    """Temporarily reserve line terrain. Restore it after terrain painting."""
    cells = _origins(b, coast)
    rng = b.land_rng
    order = iter(mix(reversed(cells), rng))
    count = limits[0]+rng.bounded(limits[1]-limits[0])
    previous, straight = {}, set()
    water = any(t in _WET for row in b.tiles for t in row)
    for _ in range(count):
        length = lengths[0]+rng.bounded(lengths[1]-lengths[0])
        if length < 3:
            continue
        origin = next((pos for pos in order if pos in cells), None)
        if origin is None:
            break
        path = _walk(b, cells, origin, length, curl)
        _mark(b, path, previous, straight, water)
        for x, y in path:
            _clear(cells, b.size//3, x, y, gap, b.charge)
    if len(b.cliff_paths) < count:
        b.issues.add("review", "cliff_shortfall",
                     f"计划 {count} 条悬崖，可连接 {len(b.cliff_paths)} 条。未补造线段", b.at)
    return previous
