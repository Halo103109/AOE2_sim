"""RMS land borders and coast estimates. These never run on imported grids."""

from __future__ import annotations

from math import pi, sqrt

from .projection import terrain_symbol


def target_radius(target, base, circular):
    """Estimate a conformity radius from the requested footprint."""
    if not target:
        return base//2
    side = int(sqrt(target/(pi if circular else 1)))
    return max(min(side, base), min(target, max(side, base)))//2


def border_penalty(x, y, bounds, n):
    """Distance beyond a land's borders, with tapered corners at inset sides."""
    left, top, right, bottom = bounds
    excess = max(0, left-x, x-right)
    cap = (right-left)//4
    trim = max(0, left+min(cap, left)-x, x-right+min(cap, n-right))
    trim = min(trim, (bottom-top)//3)
    return excess+max(0, top+trim-y, y-bottom+trim)


def _diagonal(nw, north, ne, east, se, south, sw, west):
    """Close separated runs around a corner on generated grids.

    The sweeps expose earlier changes immediately. Preserve a straight
    east or southwest edge across the NW/SE diagonal. Defer isolated
    three-neighbour notches on the north and west edges. This remains
    an approximation, including for very small plateaus.
    """
    if not (nw or ne or se or sw):
        return False
    ring = (nw, north, ne, east, se, south, sw, west)
    if not (north and south or west and east):
        if nw and se and (ne and east or sw and (south or west)):
            return False
        if nw and (ne and east or sw and (south or north)) and sum(ring) == 3:
            return False
    return sum(p and not ring[i-1] for i, p in enumerate(ring)) > 1


def fill_gaps(tiles, occupied, ground, charge, *, shoreline=False, natural=False):
    """Alternate axial and diagonal sweeps until no further change.

    Outside the grid is never reference terrain. Changes are visible to
    subsequent cells on this sweep. Preserve deliberate fords on the coast.
    """
    n = len(tiles)
    filled = set()
    while True:
        before = len(filled)
        for diagonal in (False, True):
            charge(n*n)
            for y, row in enumerate(tiles):
                above = tiles[y-1] if y else None
                below = tiles[y+1] if y+1 < n else None
                for x, tile in enumerate(row):
                    if (tile == ground or (x, y) in occupied
                            or shoreline and terrain_symbol(tile) != "." and not (natural and tile == 4)):
                        continue
                    left, right = x > 0, x+1 < n
                    west, east = left and row[x-1] == ground, right and row[x+1] == ground
                    north = above is not None and above[x] == ground
                    south = below is not None and below[x] == ground
                    if diagonal:
                        close = _diagonal(above is not None and left and above[x-1] == ground, north,
                                          above is not None and right and above[x+1] == ground, east,
                                          below is not None and right and below[x+1] == ground, south,
                                          below is not None and left and below[x-1] == ground, west)
                    else:
                        close = west and east or north and south
                    if close:
                        row[x] = ground
                        filled.add((x, y))
        if before == len(filled):
            return filled


def shore(tiles, occupied, marks, masks, charge, *, natural=False):
    """Approximate a shore around plain WATER and SHALLOW on an RMS grid.

    Fill axial and diagonal land gaps around WATER. Additional water classes
    and custom coast masks still require editor calibration.
    """
    n = len(tiles)
    if not any(1 in row or 4 in row for row in tiles):
        return None
    filled = fill_gaps(tiles, occupied, 1, charge, shoreline=True, natural=natural)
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
