"""Generate bounded RMS terrain patches on top of the existing landscape."""
from __future__ import annotations

from itertools import chain
from math import isqrt

from .rms_frontiers import Frontiers, rows, weights


def _order(w, rng):
    # Moving a tile to the front a second time erases its previous position.
    front = {}
    for _ in range(w*w//8):
        x, y = rng.bounded(w-1), rng.bounded(w-1)
        i = y*w+x
        front.pop(i, None)
        front[i] = None
    yield from reversed(front)
    yield from (i for i in range(w*w) if i not in front)


def paint(b, block, count, quota, gap, avoid, mask):
    w, rng = b.size, b.land_rng
    a, target = block.attributes, block.number
    base = a.get("base_terrain", 0)
    flat = target == 1 or a.get("set_flat_terrain_only")
    beach = a.get("beach_terrain")
    factor = a.get("clumping_factor", 20)
    low, high = a.get("height_limits", (0, 255))
    b.charge(2*w*w)
    ground = list(chain.from_iterable(b.tiles))
    heights = list(chain.from_iterable(b.levels))
    costs = weights(w, b.homes.values(), avoid, b.charge)
    radius = max(2, 2*isqrt(quota//max(1, count)))
    front = Frontiers(w, b.charge)
    # The terrain and layer are both significant for drain and support.
    # Keep them separate even when neither would affect passability.
    overlay = [-1]*(w*w)
    for (x, y), (kind, under, over) in b.masks.items():
        overlay[y*w+x] = over if kind == 1 else under
    current, layer = ((base, target) if mask == 1 else
                      (target, base) if mask == 2 else (target, -1))
    seen = bytearray(w*w)
    matching = bytearray(t == current and overlay[i] == layer for i, t in enumerate(ground))
    invalid = bytearray(w*w)
    if gap:
        # Newly painted base cells stay in the allowed set. The only
        # unconditional writes are in the drain, after eligibility tests.
        for i, tile in enumerate(ground):
            if tile not in (base, current) or mask == 1 and overlay[i] not in (-1, layer):
                invalid[i] = 1
            elif flat:
                invalid[i] = any(heights[i]+1 in heights[l:r] for l, r in rows(w, i % w, i // w, 1))

    def eligible(i):
        return ground[i] == base and not seen[i] and (mask != 1 or overlay[i] == -1)

    def valid(i):
        if not low <= heights[i] <= high:
            return False
        if gap:
            b.charge(2*gap+1)
            if any(invalid.find(1, l, r) >= 0 for l, r in rows(w, i % w, i // w, gap)):
                return False
        return True

    def write(i):
        p = i % w, i // w
        seen[i] = 1
        if beach is not None:
            b.beaches[p] = beach
        else:
            b.beaches.pop(p, None)
        if mask:
            b.masks[p] = [mask, ground[i], target]
        else:
            b.masks.pop(p, None)
        overlay[i] = target if mask == 1 else ground[i] if mask == 2 else -1
        if mask != 1:
            ground[i] = target
        matching[i] = ground[i] == current and overlay[i] == layer

    queues = []
    for i in _order(w, rng):
        if len(queues) >= count:
            break
        if front.tickets[i] < 0 and not costs[i] and eligible(i) and valid(i):
            queues.append(front.seed(i, radius))
            write(i)
    placed = len(queues)

    def grow(queue, i):
        nonlocal placed
        if avoid and costs[i] > rng.bounded(100):
            return False
        if not eligible(i) or not valid(i):
            return False
        strength = 1+sum(matching.count(1, l, r) for l, r in rows(w, i % w, i // w, 2))
        write(i)
        placed += 1
        front.extend(queue, i, 250-factor*strength+costs[i], eligible, rng)
        return True

    front.expand(queues, quota-placed, grow)
    filled = 0
    for queue in queues:
        while (i := front.take(queue)) is not None:
            if 0 < i % w < w-1 and matching[i-1] and matching[i+1]:
                write(i)
                filled += 1
    b.tiles[:] = [ground[j:j+w] for j in range(0, w*w, w)]
    return dict(terrain=target, target=quota, clumps=count, seeds=len(queues),
                placed=placed, filled=filled, draws=rng.draws)
