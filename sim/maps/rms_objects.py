"""Object sampling for measured RMS layouts on flat land.

Only the layout stream is consumed. Membership, ownership and resource
amounts are still checked by the builder and the fixed-map projector.
"""
from __future__ import annotations

import heapq

from .rms_cliffs import DECORATIONS


def _limitation(builder, source, blocks):
    # Never silently restart a stream partway through an unsupported stage.
    if source.get("flatLand"):
        return "单一基底跳过分区扩张"
    if any(b.name not in ("create_player_lands", "create_land", "create_object")
           for b in builder.program.blocks) or "connections" in source or "shore" in source:
        return "额外地形或连接处理"
    if any(any(row) for row in builder.levels) or builder.cliff_paths:
        return "高程或悬崖"
    if any(kind not in (0, 6, 10) for row in builder.tiles for kind in row):
        return "未经核对的基底抽样"
    if builder.program.base not in DECORATIONS:
        return "未核验的分区装饰"
    for b in blocks:
        a = b.attributes
        if b.number not in (48, 59, 65, 66, 70, 83, 102, 109, 285, 349, 448, 594):
            return f"对象 {b.number} 的随机消耗"
        if a.keys() & {"place_on_specific_land_id", "min_distance_group_placement"}:
            return "指定分区或跨指令间隔"
        if a.get("avoid_forest_zone") and "actor_area_to_place_in" not in a:
            return "分区外的林线筛选"
        if "actor_area_to_place_in" in a and (a.get("number_of_groups") or
                                                "max_distance_to_players" in a):
            return "投放区内另有限距或分组"
        if a.keys() & {"number_of_groups", "group_placement_radius", "set_tight_grouping",
                       "set_loose_grouping"} and b.number not in (48, 59, 65, 66, 102):
            return f"对象 {b.number} 的分组方式"
    return None


def begin(builder, source, blocks):
    if not blocks:
        return None
    why = _limitation(builder, source, blocks)
    if why:
        source["objectPlacement"] = dict(method="independent", reason=why)
        builder.issues.add("review", "rms_object_order",
                           why+"尚未标定，使用独立顺序估算对象位置。仅限诊断")
        return None
    info = source["objectPlacement"] = dict(method="land_stream", frames=0, areaWalks=0)
    roll = Placement(builder.land_rng, builder.charge, info)
    # The object phase visits each tile's terrain once, before script objects.
    count = 1+sum(DECORATIONS[k] for row in builder.tiles for k in row)
    roll.skip(count)
    info["startDraws"] = builder.land_rng.draws
    return roll


def _promoted(xs, ys, rng):
    """Unique draws in reverse order of last selection, followed by the scan."""
    width = len(xs)-2
    height = len(ys)-2
    picked = {}
    if width > 1 and height > 1:
        for _ in range(width*height//4):
            point = xs[rng.bounded(width)], ys[rng.bounded(height)]
            picked.pop(point, None)
            picked[point] = None
    yield from reversed(picked)
    for y in ys:
        for x in xs:
            if (x, y) not in picked:
                yield x, y


def _weighted(windows, rng, charge):
    """Draw without replacement from overlapping squares in insertion order.

    A point's multiplicity is the number of times it was painted. Rectangles
    are clipped before enumeration. A sum tree bounds each draw by log(n).
    """
    if not windows:
        return
    total = sum((r-l)*(b-t) for l, r, t, b in windows)
    charge(total)
    weights = {}
    for l, r, t, b in windows:
        for i in range(l, r):
            for j in range(t, b):
                weights[i, j] = weights.get((i, j), 0)+1
    if not weights:
        return
    # A square is traversed by column. The ordinary terrain scan uses rows.
    depth = (len(weights)-1).bit_length()
    size = 1 << depth
    charge(2*size + total*(2+2*depth))
    cells = list(weights)
    tree = [0]*(2*size)
    tree[size:size+len(weights)] = weights.values()
    for k in range(size-1, 0, -1):
        tree[k] = tree[2*k]+tree[2*k+1]
    while tree[1]:
        offset = rng.bounded(tree[1])
        i = 1
        while i < size:
            tree[i] -= 1
            i *= 2
            if offset >= tree[i]:
                offset -= tree[i]
                i += 1
        tree[i] -= 1
        yield cells[i-size]


class Placement:
    def __init__(self, rng, charge, info):
        self.rng, self.charge, self.info = rng, charge, info

    def skip(self, count):
        self.charge(count)
        for _ in range(count):
            self.rng.raw()

    def window(self, n, origin, margin, upper):
        def axis(k):
            if origin is None:
                return range(margin, n-margin)
            return range(max(margin, origin[k]-upper), min(n-margin, origin[k]+upper+1))
        xs, ys = axis(0), axis(1)
        self.charge(2*len(xs)*len(ys))
        return xs, ys

    def frame(self, builder, block, frame, origin, margin, high):
        a = block.attributes
        self.info["frames"] += 1
        if "actor_area_to_place_in" in a:
            self.info["areaWalks"] += 1
            zones = builder.areas
            k = a["actor_area_to_place_in"]
            windows = zones.rectangles.get((k, zones.context))
            if not windows and frame is not None:
                windows = zones.rectangles.get((k, 0))
            cells = {}
            for cell in _weighted(windows, self.rng, self.charge):
                if block.number in (83, 448) and a.get("avoid_forest_zone"):
                    self.skip(1)
                cells.pop(cell, None)
                cells[cell] = None
            return reversed(cells)
        xs, ys = self.window(builder.size, origin, margin, high)
        return _promoted(xs, ys, self.rng)

    def members(self, centre, radius, number, n, margin, tight, reserved, removed, fits):
        if number == 1:
            yield centre
            return
        xs, ys = self.window(n, centre, margin, radius)
        if not tight:
            removed.update((i, j) for j in ys for i in xs)
            yield from _promoted(xs, ys, self.rng)
            return
        latest = {}
        queue = [(0, 0, centre)]
        latest[centre] = 0
        while queue:
            _, rank, cell = heapq.heappop(queue)
            if latest.get(cell) != rank:
                continue
            yield cell
            if cell not in reserved:
                continue
            # A final successful member expands the frontier too. Even when
            # the queue is discarded, the next command sees these draws.
            x, y = cell
            self.charge(4)
            for u, v in ((x-1, y), (x+1, y), (x, y-1), (x, y+1)):
                if u in xs and v in ys and fits((u, v), reserved):
                    score = self.rng.raw() & 32767
                    latest[u, v] = -self.rng.draws
                    removed.add((u, v))
                    heapq.heappush(queue, (score, -self.rng.draws, (u, v)))
            if len(reserved) == number:
                return
