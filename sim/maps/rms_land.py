"""RMS land borders and coast estimates. These never run on imported grids."""

from __future__ import annotations

from math import pi, sqrt

from .projection import terrain_symbol


def target_radius(target, base, circular):
    """Estimate a conformity radius from the requested footprint."""
    if not target:
        return base//2
    side = int(sqrt(target/(pi if circular else 1)))
    return min(target, max(side, base))//2


def inside(dx, dy, radius, circular):
    if circular:
        return dx*dx+dy*dy < max(1, radius*radius)
    return max(abs(dx), abs(dy)) <= radius


def border_penalty(x, y, bounds, n):
    """Distance beyond a land's borders, with tapered corners at inset sides."""
    left, top, right, bottom = bounds
    right -= 1
    bottom -= 1
    excess = max(0, left-x, x-right)
    cap = (right-left)//4
    trim = max(0, left+min(cap, left)-x, x-right+min(cap, n-right-1))
    trim = min(trim, (bottom-top)//3)
    return excess+max(0, top+trim-y, y-bottom+trim)


def fill_gaps(tiles, occupied, ground, charge, *, shoreline=False):
    """Close narrow axial gaps. Keep deliberate fords and existing beaches."""
    n = len(tiles)
    filled = set()
    while True:
        charge(n*n)
        changed = False
        for y, row in enumerate(tiles):
            for x, tile in enumerate(row):
                if (tile == ground or (x, y) in occupied
                        or shoreline and terrain_symbol(tile) != "."):
                    continue
                across = 0 < x < n-1 and row[x-1] == row[x+1] == ground
                if across or (0 < y < n-1 and tiles[y-1][x] == tiles[y+1][x] == ground):
                    row[x] = ground
                    filled.add((x, y))
                    changed = True
        if not changed:
            return filled


def shore(tiles, occupied, marks, masks, charge):
    """Approximate a shore around plain WATER and SHALLOW on an RMS grid.

    Preserve explicit fords. Fill single-cell land gaps between two water
    cells along an axis. Diagonal cleanup and terrain classes are uncalibrated.
    """
    n = len(tiles)
    if not any(1 in row or 4 in row for row in tiles):
        return None
    filled = fill_gaps(tiles, occupied, 1, charge, shoreline=True)
    for cell in filled:
        masks.pop(cell, None)
    beaches = 0
    # Only water and fords seed a shore. A beach does not extend the edge.
    charge(9*n*n)
    for y, row in enumerate(tiles):
        for x, tile in enumerate(row):
            if terrain_symbol(tile) != "." or (x, y) in occupied:
                continue
            if any(tiles[j][i] in (1, 4) for j in range(max(y-1, 0), min(y+2, n))
                   for i in range(max(x-1, 0), min(x+2, n))):
                row[x] = marks.get((x, y), 37 if tile in (32, 33, 34, 35) else 2)
                masks.pop((x, y), None)
                beaches += 1
    return dict(filled=len(filled), beaches=beaches)
