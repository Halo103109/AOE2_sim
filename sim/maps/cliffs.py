"""Tile approximation for recorded DE cliff pieces. No graphics or game code.

A piece is anchored to a 3x3 cell. Decorative sprite offsets can move its
reported position by half a tile. A facet identifies the incident cardinal
directions. Require both neighbours to describe the same edge to close it.
This avoids joining distinct parallel cliffs just because they are close.
"""
from __future__ import annotations

from math import floor


# Default, desert and snow pieces named in AoE2ScenarioParser. Only the
# additional IDs observed on neutral, static DE objects are recognised.
STANDARD = frozenset((*range(264, 273), *range(1849, 1867)))
RECENT = frozenset({2178, 2179, 2180, 2181, 2183, 2185})
DIRECTIONS = ("ES", "NS", "NS", "EN", "EW", "EW", "NW", "NS",
              "NS", "SW", "EW", "EW", "ES", "EN", "NW", "SW",
              "E", "W", "S", "N", "E", "W", "S", "N")
STEPS = {"N": (0, -1, "S"), "W": (-1, 0, "E"), "S": (0, 1, "N"), "E": (1, 0, "W")}


def known(obj):
    return (obj["id"] in STANDARD
            or obj["id"] in RECENT and obj.get("classId") == 10 and obj.get("group") == 1)


def connect(pieces, cells, issues):
    """Mark only matching links. Keep each observed anchor even if unmatched."""
    anchors = {}
    height, width = len(cells), len(cells[0])
    for obj in pieces:
        x, y = (floor(p/3)*3+1 for p in obj["pos"])
        f = obj.get("facet", -1)
        if not 0 <= f < len(DIRECTIONS) or not (0 <= x < width and 0 <= y < height):
            issues.add("review", "cliff_facet", "无法核对悬崖方向或网格边界，只保留原阻挡格", obj["ref"])
            continue
        if (x, y) in anchors:
            anchors[x, y] = ""
            issues.add("review", "cliff_overlap", "悬崖部件所在格重叠，不扩展该段阻挡", obj["ref"])
            continue
        anchors[x, y] = DIRECTIONS[f]
    for (x, y), ports in anchors.items():
        for port in ports:
            dx, dy, back = STEPS[port]
            end = x+3*dx, y+3*dy
            if back not in anchors.get(end, ""):
                issues.add("review", "cliff_end", "悬崖连接未双向匹配，未延伸至相邻段", [x, y, port])
                continue
            if (x, y) >= end:
                continue
            segment = [(x+i*dx, y+i*dy) for i in range(4)]
            if any(cells[j][i] not in ".#" for i, j in segment):
                issues.add("review", "cliff_shore", "悬崖跨越水面或岸线，未额外阻挡水路", [x, y, *end])
                continue
            for i, j in segment:
                cells[j][i] = "#"
            issues.add("review", "cliff_link", "悬崖按录像方向互相连接，坡边与转角阻挡为格网近似",
                       [x, y, *end])
