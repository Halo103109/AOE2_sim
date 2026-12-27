"""Terrain connections for local RMS imports, independent of unit pathfinding.

The brush and priority rules are approximations based on editor exports.
See docs/maps-validation.md for the sample revisions and measured errors.
"""

from __future__ import annotations

from dataclasses import dataclass
from heapq import heappop, heappush
from math import hypot


_STEPS = ((0, 1), (0, -1), (-1, 0), (-1, -1), (-1, 1), (1, 0), (1, -1), (1, 1))


@dataclass(frozen=True)
class Land:
    centre: tuple[int, int]
    zone: int | tuple[str, int]
    owner: int | None


def networks(blocks, lands, teams, issues, charge):
    """Keep land declaration order and emit one endpoint list at a time."""
    homes = {land.owner: land.centre for land in lands if land.owner is not None}
    extra = []
    last_copy = -1
    for index, block in enumerate(blocks):
        name = block.name
        charge(1+len(lands))
        if index <= last_copy:
            # Public exports suggest this slot is reused by a per-player
            # neutral connection. Keep the result preview-only in this case.
            issues.add("block", "rms_connection_conflict",
                       f"前面的 create_connect_to_nonplayer_land 可能覆盖 {name}，仅预览跳过后的地形",
                       block.where)
            continue
        if name in ("create_connect_all_lands", "create_connect_same_land_zones"):
            if name == "create_connect_all_lands":
                if len(lands) < 2:
                    raise ValueError(f"{block.where} · 连接全部陆地至少需要两个陆地中心")
                issues.add("review", "rms_all_lands",
                           f"{len(lands)} 个陆地中心按定义顺序逐对连接", block.where)
            else:
                issues.add("review", "rms_same_zones",
                           "按已观察的编辑器样本连接全部陆地，跨分区连线仍需核对", block.where)
            yield block, [land.centre for land in lands]
        elif name == "create_connect_land_zones":
            yield block, [land.centre for zone in dict.fromkeys(block.zones)
                          for land in lands if land.zone == zone]
        elif name == "create_connect_all_players_land":
            yield block, list(homes.values())
        elif name == "create_connect_teams_lands":
            # Order the groups by the first seat on each team, and the
            # points within a group by the order of the land declarations.
            groups = {teams[i-1] or -i: [] for i in sorted(homes)}
            for owner, pos in homes.items():
                groups[teams[owner-1] or -owner].append(pos)
            if all(len(group) == 1 for group in groups.values()):
                issues.add("info", "no_allies", "当前无同队席位，未连接队友", block.where)
            first, *rest = groups.values()
            yield block, first
            extra.extend((block, group) for group in rest)
        elif name == "create_connect_to_nonplayer_land":
            last_copy = index+len(homes)
            issues.add("review", "rms_neutral_links",
                       "先连接中立陆地，再分别连接每席和中立陆地，命令次序尚未完全校准", block.where)
            for owner in (None, *homes):
                charge(len(lands))
                yield block, [land.centre for land in lands if land.owner in (None, owner)]
        else:
            raise ValueError(f"{block.where} · 未支持的连接指令 {name}")
    for slot, (block, points) in enumerate(extra, start=len(blocks)):
        # Deferred team groups share the trailing slots with the per-player
        # neutral fan. Keep the overlap explicit even in a geometry preview.
        if slot <= last_copy:
            issues.add("block", "rms_connection_conflict",
                       "中立连接占用了追加的队伍连线位置，预览不含此组，暂不可开局", block.where)
            continue
        yield block, points


class NoRoute(ValueError):
    """An unreachable pair, independent of search budget or parse errors."""


def route(tiles, occupied, start, end, costs, default, charge):
    """Best-first terrain search. A zero cost forbids *entering* a cell.

    Discover a cell once. Score from the previous centre and the direction
    of the next step. Prefer the latest discovery on an exact priority tie.
    """
    n = len(tiles)

    def price(x, y):
        if (x, y) in occupied:
            return 0
        return costs.get(tiles[y][x], default)

    if start in occupied or price(*end) <= 0:
        raise NoRoute("连接端点被悬崖或终点地形费用阻挡")
    queue = [(0, 0, 0, start)]
    parent = {start: None}
    while queue:
        charge(9)
        _, _, distance, here = heappop(queue)
        if here == end:
            break
        x, y = here
        rx, ry = end[0]-x, end[1]-y
        remaining = hypot(rx, ry)
        for dx, dy in _STEPS:
            i, j = x+dx, y+dy
            if not (0 <= i < n and 0 <= j < n) or (i, j) in parent:
                continue
            weight = price(i, j)
            if weight <= 0:
                continue
            if dx and dy:
                if price(i, y) <= 0 or price(x, j) <= 0:
                    continue
                weight *= 1.36
            parent[i, j] = here
            if (i, j) == end:
                break
            total = distance+weight
            h = remaining
            if dx:
                h += -1 if dx*rx > 0 else 1
            if dy:
                step = 1 if not dx else .41 if dx < 0 else .4
                h += -step if dy*ry > 0 else step
            heappush(queue, (total+h, -len(parent), total, (i, j)))
        if end in parent:
            break
    else:
        raise NoRoute("指定地形费用和悬崖限制下没有可用连接")
    path = []
    here = end
    while here is not None:
        path.append(here)
        here = parent[here]
    return path[::-1]


def paint_link(tiles, output, occupied, path, widths, default_width, paint, fallback, rng, charge,
               undo=None, *, overlays=()):
    """Read all brush sizes before applying this path's replacements.

    Exclude the destination. Draw four margins independently in the
    half-open interval [size-variance, size+variance) for a variable brush.
    Even a fixed margin consumes a draw. The next link resumes this stream.
    """
    n = len(tiles)
    cells = set()
    for x, y in reversed(path[:-1]):
        radius, variance = widths.get(tiles[y][x], default_width)
        left, top, right, bottom = (radius-variance+rng.bounded(2*variance) for _ in range(4))
        x0, x1 = max(0, x-left), min(n, x+right+1)
        y0, y1 = max(0, y-top), min(n, y+bottom+1)
        if x0 >= x1 or y0 >= y1:
            continue
        charge((x1-x0)*(y1-y0))
        for j in range(y0, y1):
            for i in range(x0, x1):
                cells.add((i, j))
    for x, y in cells:
        if (x, y) in occupied:
            continue
        old = tiles[y][x]
        new = paint.get(old, fallback)
        if new is not None:
            if undo is not None:
                undo[x, y] = old
            if output[y][x] != new:
                for layer in overlays:
                    layer.pop((x, y), None)
            tiles[y][x] = output[y][x] = new


def cost(value):
    if not -(2**31) <= value <= 1_000_000:
        raise ValueError("terrain_cost 超出支持范围")
    return value
