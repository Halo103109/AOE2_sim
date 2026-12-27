"""Bounded elevation layers for RMS. No smoothing of imported heights."""
from __future__ import annotations

from itertools import chain
from math import isqrt

from .rms_frontiers import Frontiers, mix, rows, weights
from .rms_land import _diagonal


def smooth(heights, charge):
    """Iterate pinch, corner and slope adjustments on the whole surface.

    A border sentinel is lower than all in-map heights. Skip it explicitly
    when looking for a *lower* neighbour. Changes take effect in scan order.
    """
    n = len(heights)
    a = [[-1]*(n+2)] + [[-1]+row[:]+[-1] for row in heights] + [[-1]*(n+2)]

    def close(corners):
        charge(n*n)
        changed = False
        for j in range(1, n+1):
            top, row, bottom = a[j-1:j+2]
            for i in range(1, n+1):
                h = row[i]
                if corners:
                    if not _diagonal(top[i-1] > h, top[i] > h, top[i+1] > h, row[i+1] > h,
                                     bottom[i+1] > h, bottom[i] > h, bottom[i-1] > h, row[i-1] > h):
                        continue
                elif not (top[i] > h and bottom[i] > h or row[i-1] > h and row[i+1] > h):
                    continue
                if h < 8:
                    row[i] += 1
                else:
                    for line in (top, row, bottom):
                        for k in (i-1, i, i+1):
                            if line[k] > h:
                                line[k] = h
                changed = True
        return changed

    while True:
        while close(False):
            pass
        changed = close(True)
        charge(n*n)
        for j in range(1, n+1):
            above, row, below = a[j-1:j+2]
            for i in range(1, n+1):
                h = row[i]
                if h < 8:
                    if (max(above[i-1:i+2]) > h+1 or max(below[i-1:i+2]) > h+1
                            or row[i-1] > h+1 or row[i+1] > h+1):
                        row[i] += 1
                        changed = True
                elif h > 8 and any(0 <= r[t] < h-1 for r in (above, row, below)
                                   for t in (i-1, i, i+1)):
                    row[i] -= 1
                    changed = True
        if not changed:
            break
    for j, row in enumerate(heights):
        row[:] = a[j+1][1:-1]


class Elevations:
    def __init__(self, builder):
        self.builder = builder
        self.ground = list(chain.from_iterable(builder.tiles))
        self.cost = weights(builder.size, builder.homes.values(), 13, builder.charge)

    def layer(self, base, level, quota, count, spacing, balanced):
        b, cost = self.builder, self.cost
        w, rng = b.size, b.land_rng
        b.charge(w*w)
        h = list(chain.from_iterable(b.levels))
        # A layer only increases cells that are already at the previous
        # height. None of the growth can change this spacing rejection mask.
        invalid = bytearray(w*w)
        available = []
        for i, tile in enumerate(self.ground):
            if tile != base or h[i] < level:
                invalid[i] = 1
            elif h[i] == level and cost[i] == 0:
                available.append(i)
        b.charge(2*len(available))
        candidates = mix(reversed(available), rng)
        radius = 0 if balanced else max(2, isqrt(quota//max(1, count))//2)
        gap = 2 if not level else spacing or 1
        front = Frontiers(w, b.charge)

        def clear(x, y):
            b.charge(min(w, 2*gap+1))
            return all(invalid.find(1, start, end) < 0 for start, end in rows(w, x, y, gap))

        queues = []
        for i in candidates:
            if len(queues) >= count:
                break
            if front.tickets[i] < 0 and clear(i % w, i // w):
                h[i] = level+1
                queues.append(front.seed(i, radius, elevation=True))
        total = len(queues)

        def eligible(i):
            return h[i] == level

        def grow(queue, i):
            nonlocal total
            if cost[i] > rng.bounded(100):
                cost[i] = 101
                return False
            y, x = divmod(i, w)
            if not eligible(i) or not clear(x, y):
                return False
            support = sum(h[left:right].count(level+1) for left, right in rows(w, x, y, 2))
            if not support:
                return False
            h[i] = level+1
            total += 1
            front.extend(queue, i, 250-15*support, eligible, rng)
            return True

        front.expand(queues, quota-total, grow)
        b.levels[:] = [h[j:j+w] for j in range(0, w*w, w)]
        smooth(b.levels, b.charge)
        return dict(level=level+1, target=quota, clumps=count, seeds=len(queues),
                    raised=total, draws=rng.draws)
