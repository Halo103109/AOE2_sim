"""Tile masks for the supported object-placement constraints in RMS.

Coordinates are in the layout, never in a controller's observation. Each row
is an integer bitset so adding a square costs at most one pass over the rows.
"""
from __future__ import annotations


class ActorAreas:
    def __init__(self, size, charge):
        self.size = size
        self.charge = charge
        self.radius = {}
        self.zones = {}
        self.context = 0
        self.by_context = {}
        self.rectangles = {}
        self.combined = [0]*size

    def _rows(self, cache, key):
        if key not in cache:
            self.charge(self.size)
            cache[key] = [0]*self.size
        return cache[key]

    def paint(self, area, radius, x, y, context=0):
        """Publish only successful objects. Gaia objects can have a player origin."""
        n = self.size
        # On the same land the first declaration sets the common radius.
        radius = self.radius.setdefault((area, context), radius)
        rows = self._rows(self.zones, area)
        local = self._rows(self.by_context, (area, context))
        left, right = max(0, x-radius), min(n, x+radius+1)
        low, high = max(0, y-radius), min(n, y+radius+1)
        # A declaration may be centred outside the board. Clip before shifting.
        if right <= left or high <= low:
            return
        self.rectangles.setdefault((area, context), []).append((left, right, low, high))
        mask = ((1 << (right-left))-1) << left
        self.charge(high-low)
        for j in range(low, high):
            rows[j] |= mask
            local[j] |= mask
            self.combined[j] |= mask

    def outside_inherited_land(self, area):
        """The last selected land has no copy of this global area."""
        return (self.context != 0 and (area, 0) in self.by_context
                and (area, self.context) not in self.by_context)

    def selection(self, block, frame, group_size):
        """Resolve positive targets per origin and avoidance across the layout."""
        a = block.attributes
        include = a.get("actor_area_to_place_in")
        mark = a.get("actor_area")
        skip = {ids[0] for op, ids in block.repeat if op == "avoid_actor_area"}
        all_zones = a.get("avoid_all_actor_areas", False)
        if include is not None and (include in skip or all_zones):
            raise ValueError(f"同一对象要求进入并避开投放区 {include}")
        # A global command keeps the previous land. Only a command that
        # explicitly selects land may also look up the original global area.
        if frame is not None:
            self.context = frame
        required = self.by_context.get((include, self.context))
        if required is None and frame is not None:
            required = self.by_context.get((include, 0))
        if include is not None and required is None:
            raise ValueError(f"找不到投放区 {include}，或该区与对象的玩家分区不匹配")
        if mark is not None and mark == include:
            raise ValueError("尚不支持在自身编号的区域中继续扩展该区")
        if mark in skip and group_size > 1:
            raise ValueError("尚不支持一组多个对象在组内避开自身投放区")
        for area in sorted(skip):
            if area != mark and area not in self.zones:
                raise ValueError(f"尚无可避开的对象投放区 {area}")
        live = self.combined if all_zones else (
            self._rows(self.zones, mark) if mark in skip else None)
        avoid = None
        if not all_zones:
            for area in sorted(skip - {mark}):
                self.charge(self.size)
                rows = self.zones[area]
                avoid = rows if avoid is None else [u | v for u, v in zip(avoid, rows)]
        if required is None and avoid is None and live is None:
            return None

        def allows(x, y, member):
            bit = 1 << x
            if required is not None and not required[y] & bit:
                return False
            # Only the anchor of a tight group observes the exclusion mask.
            return member or ((avoid is None or not avoid[y] & bit)
                              and (live is None or not live[y] & bit))

        return allows
