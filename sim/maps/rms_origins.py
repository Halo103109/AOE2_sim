"""Origin placement for a bounded, diagnostic RMS layout.

Use only the requested lobby. No observations from an editor scene, previous
games, match randomness or controller state are inputs to these functions.
"""

from __future__ import annotations

from collections import defaultdict
from math import cos, sin, tau
from struct import Struct

_FLOAT = Struct("<f")


def f32(x):
    return _FLOAT.unpack(_FLOAT.pack(x))[0]


def percent(length, fraction):
    """Round non-negative percentage coordinates to the nearest tile."""
    return (length*fraction+50)//100


def _groups(teams, rng, fixed):
    slots = rng.shuffle_slots()
    if not fixed:
        return [[seat] for seat in slots if seat <= len(teams)]
    reverse = (rng.raw() & 32767) % 100 < 50
    selected = 0
    if (rng.raw() & 32767) % 100 < 50:
        selected = (rng.raw() & 32767) % (len(teams)+1)
    # Group in order of the first shuffled member. Independent seats share
    # no group, even if every UI seat used the same zero team marker.
    groups = defaultdict(list)
    for seat in slots:
        if seat <= len(teams):
            groups[teams[seat-1] or -seat].append(seat)
    for members in groups.values():
        members.sort(reverse=reverse == (selected in members))
    return list(groups.values())


def _perimeter(groups, by_seat, length, rng, together):
    start = rng.bounded(length)
    step = length // (len(groups) if together else max(len(by_seat), 1))
    jitter = step // max(len(by_seat), 1)
    for members in groups:
        group = [by_seat[s] for s in members if s in by_seat]
        if together:
            cursor = start - sum(a.base for a in group) - 5*max(0, len(group)-1)//2
            for i, area in enumerate(group):
                if i:
                    cursor += group[i-1].base+5+area.base
                    if cursor >= length:
                        cursor %= length
                yield area, cursor
            start = (start+step) % length
        else:
            for area in group:
                location = start+rng.bounded(jitter)-jitter//2
                if location < 0:
                    location += length
                if location > length:
                    location -= length
                yield area, location
                start = (start+step) % length


def _ring(position, radius, length, variance, n, base, rng):
    angle = f32(f32(tau/length)*position)
    point = []
    for func in (cos, sin):
        x = int(f32(f32(f32(func(angle))*radius)+n//2))
        if variance:
            x += rng.bounded(2*variance)-variance
        point.append(max(base, min(x, n-base, n-1)))
    return tuple(point)


def _rectangle(position, left, top, dx, dy, width, rng):
    shift = rng.bounded(width)
    if position < dx:
        return left+width+position, top+shift
    position -= dx
    if position < dy:
        return left+width+dx+shift, top+width+position
    position -= dy
    if position < dx:
        return left+width+dx-position, top+width+dy+shift
    return left+shift, top+width+dy-(position-dx)


def layout(areas, teams, n, program, rng, charge, fixed):
    """Draw all offsets before spending any edge jitter."""
    groups = _groups(teams, rng, fixed)
    seats = {area.owner: area for area in areas if area.owner is not None}
    players = list(seats.values())
    origin_x = origin_y = 0
    w = h = n
    for area in players:
        x0, y0, x1, y1 = area.bounds
        origin_x = max(origin_x, x0+area.base)
        origin_y = max(origin_y, y0+area.base)
        w = min(w, x1-x0-2*area.base)
        h = min(h, y1-y0-2*area.base)
    mode = program.placement
    if mode == "direct_placement":
        rng.raw()
        for _ in players:
            rng.raw()
    else:
        dx, dy, width = 6*w//10, 6*h//10, 2*w//10
        length = 2*(dx+dy)
        if program.circle:
            radius = percent(n, program.circle[0])
            length = int(f32(tau*radius))
        if length <= 0 or min(w, h) < 0:
            raise ValueError("玩家分区没有可用周长")
        for area, position in _perimeter(groups, seats, length, rng, mode == "grouped_by_team"):
            area.position = position
        for area in players:
            if program.circle:
                point = _ring(area.position, radius, length, program.circle[1], n, area.base, rng)
            else:
                point = _rectangle(area.position, origin_x, origin_y, dx, dy, width, rng)
            if area.origin is None:
                area.origin = point
    for area in areas:
        if area.origin is None:
            area.origin = _neutral(area, areas, rng, charge)
    rng.raw()


def _neutral(area, areas, rng, charge):
    x0, y0, x1, y1 = area.bounds
    w = max(0, x1-x0-2*area.base)
    h = max(0, y1-y0-2*area.base)
    custom = area.attrs.get("min_placement_distance")
    unrestricted = area.attrs.get("generate_mode", 0)
    for _ in range(990):
        while True:
            charge(2)
            u, v = rng.bounded(w), rng.bounded(h)
            if unrestricted or w//3 <= u <= w-w//3 or h//3 <= v <= h-h//3:
                break
        x, y = x0+area.base+u, y0+area.base+v
        charge(len(areas))
        for other in areas:
            if other.origin is None:
                continue
            distance = custom
            if distance is None:
                distance = max(area.avoid, other.avoid)+area.base+other.base
            a, b = other.origin
            if max(abs(a-x), abs(b-y)) < distance:
                break
        else:
            return x, y
    raise ValueError("分区无法满足放置间距，未挪到地图中心")
