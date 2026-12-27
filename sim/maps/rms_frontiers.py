"""Shared frontiers for the diagnostic landscape generator.

All indices refer to the generator grid. Neither imported maps nor simulation
pathfinding use these helpers. The source of the calibration and the known
discrepancies are recorded in docs/maps-validation.md.
"""
from __future__ import annotations

from heapq import heappop, heappush
from math import isqrt


def rows(width, x, y, radius):
    """Half-open spans of a clipped square on a flat array."""
    left, right = max(0, x-radius), min(width, x+radius+1)
    for row in range(max(0, y-radius), min(width, y+radius+1)):
        start = row*width
        yield start+left, start+right


def weights(width, origins, radius, charge):
    """Saturating avoidance cost for each distinct player origin."""
    cost = bytearray(width*width)
    if not radius:
        return cost
    for u, v in sorted(set(origins)):
        left, right = max(0, u-radius+1), min(width, u+radius)
        top, bottom = max(0, v-radius+1), min(width, v+radius)
        charge((bottom-top)*(right-left))
        for y in range(top, bottom):
            dy = (v-y)**2
            for x in range(left, right):
                units = radius-isqrt(dy+(x-u)**2)
                if units > 0:
                    i = y*width+x
                    cost[i] = min(101, cost[i]+20*units)
    return cost


def mix(candidates, rng):
    """Redistribute candidates twice, preserving the order within each pair."""
    for _ in range(2):
        buckets = [[] for _ in range(100)]
        for i in candidates:
            buckets[rng.bounded(100)].append(i)
        candidates = []
        for i in range(0, 100, 2):
            left, right = buckets[i:i+2]
            while left or right:
                if left:
                    candidates.append(left.pop())
                if right:
                    candidates.append(right.pop())
        candidates.reverse()
    return candidates


class Frontiers:
    """At most one live queue entry per tile across all patches.

    A negative ticket means the tile is still available for seeding. Zero
    withdraws it from every queue. Heap entries whose ticket has changed are
    discarded. Equal scores prefer the last insertion.
    """

    def __init__(self, width, charge):
        self.width = width
        self.charge = charge
        self.tickets = [-1]*(width*width)
        self.serial = 0

    def offer(self, queue, i, score):
        self.serial += 1
        self.tickets[i] = self.serial
        heappush(queue, (score, -self.serial, i))

    def take(self, queue):
        while queue:
            _, stamp, i = heappop(queue)
            if self.tickets[i] == -stamp:
                self.tickets[i] = 0
                return i
        return None

    def seed(self, i, radius, *, elevation=False):
        w = self.width
        y, x = divmod(i, w)
        if radius:
            # The observed hill exclusion has an asymmetric southern edge.
            # The map boundary and the terrain pass are always symmetric.
            left, right = max(0, x-radius), min(w, x+radius+1)
            top, bottom = max(0, y-radius), min(w, (x if elevation else y)+radius+1)
            self.charge(max(0, bottom-top)*(right-left))
            line = [0]*(right-left)
            for j in range(top, bottom):
                self.tickets[j*w+left:j*w+right] = line
        self.tickets[i] = 0
        queue = []
        if x:
            self.offer(queue, i-1, 0)
        if y:
            self.offer(queue, i-w, 0)
        if x+1 < w:
            self.offer(queue, i+1, 0)
        if y+1 < w:
            self.offer(queue, i+w, 0)
        return queue

    def expand(self, queues, remaining, accept):
        """One candidate per patch per round. Refusals still consume a turn."""
        active = queues
        while remaining > 0 and active:
            following = []
            for queue in active:
                i = self.take(queue)
                if i is None:
                    continue
                self.charge(2)
                following.append(queue)
                if accept(queue, i):
                    remaining -= 1
                    if not remaining:
                        return
            active = following

    def extend(self, queue, i, score, allowed, rng):
        w = self.width
        y, x = divmod(i, w)
        for j, inside in ((i-1, x > 0), (i+1, x+1 < w), (i-w, y > 0), (i+w, y+1 < w)):
            if inside and allowed(j):
                self.offer(queue, j, score+rng.bounded(100))
