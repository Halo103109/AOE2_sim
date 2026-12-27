"""Land stamps and concurrent region growth for simulator RMS maps."""

from __future__ import annotations

from dataclasses import dataclass, field
from heapq import heappop, heappush

from .rms_land import border_penalty, target_radius


@dataclass
class Region:
    attrs: dict
    origin: tuple[int, int] | None
    bounds: tuple[int, int, int, int]
    owner: int | None
    zone: int | tuple[str, int]
    tag: int
    target: int
    terrain: int
    elevation: int
    base: int
    avoid: int
    where: str
    count: int = 0
    position: int = 0
    queue: list = field(default_factory=list, repr=False)

    def __post_init__(self):
        self.circular = bool(self.attrs.get("set_circular_base"))
        self.conformity = self.attrs.get("land_conformity", 0)
        self.clump = self.attrs.get("clumping_factor", 8)
        self.fuzz = self.attrs.get("border_fuzziness", 20)
        self.extent = target_radius(self.target, self.base, self.circular)
        self.radius = self.extent if self.conformity >= 100 else self.base

    def contains(self, x, y, radius):
        u, v = self.origin
        if self.circular:
            return (x-u)**2+(y-v)**2 <= radius**2
        return abs(x-u) <= radius and abs(y-v) <= radius


class Expansion:
    """One owner per frontier cell. A later offer replaces an earlier one.

    Use a heap per region with lazy invalidation. Both offers and failed
    attempts are charged to the caller's operation budget.
    """

    def __init__(self, tiles, levels, rng, charge):
        self.tiles = tiles
        self.levels = levels
        self.size = n = len(tiles)
        self.rng, self.charge = rng, charge
        self.owner = [[-1]*n for _ in range(n)]  # -1 free, -2 rejected by a border
        self.latest = [[0]*n for _ in range(n)]
        # Row masks index live claims. Maintain both on every overwrite,
        # including the initial overlapping stamps and rejected borders.
        self.claimed = [0]*n
        self.by_zone = {}
        self.serial = 0

    def offer(self, region, x, y, priority=0):
        self.charge(1)
        self.serial -= 1
        self.latest[y][x] = self.serial
        heappush(region.queue, (priority, self.serial, x, y))

    def pop(self, region):
        while region.queue:
            _, sequence, x, y = heappop(region.queue)
            if self.latest[y][x] == sequence:
                self.latest[y][x] = 0
                return x, y
        return None

    def _claim(self, x, y, tag):
        old = self.owner[y][x]
        if old == tag:
            return
        bit = 1 << x
        self.charge(1)
        if old >= 0:
            self.by_zone[old][y] &= ~bit
        if tag >= 0:
            if tag not in self.by_zone:
                self.charge(self.size)
                self.by_zone[tag] = [0]*self.size
            self.by_zone[tag][y] |= bit
            self.claimed[y] |= bit
        else:
            self.claimed[y] &= ~bit
        self.owner[y][x] = tag

    def paint(self, region, x, y):
        self.tiles[y][x] = region.terrain
        self.levels[y][x] = region.elevation
        self._claim(x, y, region.tag)

    def stamp(self, region):
        x, y = region.origin
        r, n = region.radius, self.size
        left, top = max(x-r, 0), max(y-r, 0)
        right, bottom = min(x+r, n-1), min(y+r, n-1)
        count = (right-left+1)*(bottom-top+1)
        self.charge(count)
        for j in range(top, bottom+1):
            for i in range(left, right+1):
                if region.contains(i, j, r):
                    self.paint(region, i, j)
        # The four sides of the bounding square are seeded even for disks.
        if left:
            for j in range(top, bottom+1):
                self.offer(region, left-1, j)
        if top:
            for i in range(left, right+1):
                self.offer(region, i, top-1)
        if right < n-1:
            for j in range(top, bottom+1):
                self.offer(region, right+1, j)
        if bottom < n-1:
            for i in range(left, right+1):
                self.offer(region, i, bottom+1)
        return count

    def passes(self, region, x, y):
        # Even at conformity zero, the boundary draw can reject a cell.
        return self.rng.bounded(100) > region.conformity or region.contains(x, y, region.extent)

    def conflict(self, region, x, y):
        gap = region.avoid
        own = self.by_zone.get(region.tag)
        # Top corners taper. Keep the measured rounding at multiples of three.
        inset = max(2, (2*gap-1)//3)
        for j in range(max(0, y-gap), min(y+gap+1, self.size)):
            radius = gap+min(0, inset+j-y)
            lo, hi = max(0, x-radius), min(self.size, x+radius+1)
            self.charge(1+(hi-1)//64-lo//64)
            other = self.claimed[j] ^ (own[j] if own is not None else 0)
            if (other >> lo) & ((1 << (hi-lo))-1):
                return True
        return False

    def advance(self, region, x, y):
        r = self.rng.bounded(100)
        n, owner = self.size, self.owner
        if region.conformity <= 0 and border_penalty(x, y, region.bounds, n)*region.fuzz > r:
            self._claim(x, y, -2)
            return
        if not self.passes(region, x, y) or owner[y][x] != -1:
            return
        self.charge(25)
        density = sum(row[max(0, x-2):x+3].count(region.tag) for row in owner[max(0, y-2):y+3])
        if not density or region.avoid and self.conflict(region, x, y):
            return
        self.paint(region, x, y)
        region.count += 1
        # The priority offset matters against the zero-cost seed frontier.
        score = 250-region.clump*density
        for i, j in ((x-1, y), (x+1, y), (x, y-1), (x, y+1)):
            if self.passes(region, i, j) and 0 <= i < n and 0 <= j < n and owner[j][i] == -1:
                self.offer(region, i, j, score+self.rng.bounded(100))

    def finish(self, region):
        # Close gaps only against the final claim grid. Filling one such
        # tile cannot extend this region or consume another region's quota.
        n, owner, tag = self.size, self.owner, region.tag
        while (point := self.pop(region)) is not None:
            x, y = point
            if self.passes(region, x, y):
                self.levels[y][x] = region.elevation
                if (0 < x < n-1 and owner[y][x-1] == owner[y][x+1] == tag or
                        0 < y < n-1 and owner[y-1][x] == owner[y+1][x] == tag):
                    self.tiles[y][x] = region.terrain

    def run(self, regions, version):
        for index, region in enumerate(regions):
            size = self.stamp(region)
            # Legacy zone counters are distinct from per-region counters.
            if version:
                region.count = size
            elif 0 <= region.tag <= index:
                regions[region.tag].count = size
        active = regions
        while active:
            following = []
            for area in active:
                if area.count >= area.target or area.conformity >= 100:
                    continue
                if (point := self.pop(area)) is not None:
                    self.advance(area, *point)
                    following.append(area)
            active = following
        for area in regions:
            self.finish(area)
