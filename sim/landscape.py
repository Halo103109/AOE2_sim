"""Configurable deterministic terrain and resource landscapes for offline matches.

Builds on sim.match._layout without calling setup(). Generates irregular hills,
optional impassable cliffs, land-map rivers with shallow fords ('='), choppable
forest woodlines (blocks=True), and reachable mineral deposits while preserving
safe opening zones, starting sites, dock/beach access, connectivity, and exact
left-right mirror symmetry.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import heapq
from math import atan2, ceil, cos, floor, hypot, pi, sin, tau
from random import Random

from .islands import DEFAULT_SHORE_DISTANCE, component
from .map import CARDINAL, Grid, SYMBOL
from .match import Match, _layout, openings, site_groups
from .rules import integer, number

TOP_KEYS = frozenset({"enabled", "safe_radius", "hills", "river", "forests", "minerals"})
HILL_KEYS = frozenset({"count", "count_per_seat", "max_height", "radius", "cliffs"})
RIVER_KEYS = frozenset({"enabled", "width", "fords", "ford_width", "meander"})
FOREST_KEYS = frozenset({"groves", "groves_per_seat", "min_size", "max_size", "wood_per_tree"})
MINERAL_KEYS = frozenset({
    "gold_clusters",
    "gold_per_seat",
    "stone_clusters",
    "stone_per_seat",
    "cluster_size",
    "gold_amount",
    "stone_amount",
})


@dataclass(frozen=True)
class _HillsConfig:
    count: int = 0
    max_height: int = 0
    radius: int = 5
    cliffs: int = 0


@dataclass(frozen=True)
class _RiverConfig:
    enabled: bool = False
    width: int = 2
    fords: int = 2
    ford_width: int = 3
    meander: float = 3.0


@dataclass(frozen=True)
class _ForestsConfig:
    groves: int = 0
    min_size: int = 8
    max_size: int = 18
    wood_per_tree: int = 100


@dataclass(frozen=True)
class _MineralsConfig:
    gold: int = 0
    stone: int = 0
    cluster_size: int = 3
    gold_amount: int = 800
    stone_amount: int = 350


@dataclass(frozen=True)
class _LandscapeConfig:
    enabled: bool
    safe_radius: int
    hills: _HillsConfig
    river: _RiverConfig
    forests: _ForestsConfig
    minerals: _MineralsConfig


def _check_mapping(value, allowed, label):
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be a mapping")
    extra = set(value) - allowed
    if extra:
        raise ValueError(f"unexpected {label} option(s): {sorted(extra)}")
    return value


def _check_bool(value, label):
    if type(value) is not bool:
        raise ValueError(f"{label} must be a boolean")
    return value


def _count_option(mapping, total_key, per_seat_key, seats, default_per_seat):
    if total_key in mapping and per_seat_key in mapping:
        raise ValueError(f"specify either {total_key} or {per_seat_key}, not both")
    if total_key in mapping:
        return integer(mapping[total_key], 0)
    return integer(mapping.get(per_seat_key, default_per_seat), 0) * seats


def _parse_config(raw, seats):
    _check_mapping(raw, TOP_KEYS, "landscape")
    enabled = _check_bool(raw.get("enabled", True), "landscape.enabled")
    safe_radius = integer(raw.get("safe_radius", 6), 3)

    hills_raw = _check_mapping(raw.get("hills", {}), HILL_KEYS, "landscape.hills")
    if hills_raw:
        hills = _HillsConfig(
            count=_count_option(hills_raw, "count", "count_per_seat", seats, 2),
            max_height=integer(hills_raw.get("max_height", 2), 0),
            radius=integer(hills_raw.get("radius", 5), 2),
            cliffs=integer(hills_raw.get("cliffs", 0), 0),
        )
    else:
        hills = _HillsConfig()

    river_raw = _check_mapping(raw.get("river", {}), RIVER_KEYS, "landscape.river")
    if river_raw:
        river_enabled = _check_bool(river_raw.get("enabled", True), "landscape.river.enabled")
        river_width = integer(river_raw.get("width", 2), 1)
        if river_width > 8:
            raise ValueError("landscape.river.width must be <= 8")
        river = _RiverConfig(
            enabled=river_enabled,
            width=river_width,
            fords=integer(river_raw.get("fords", 2), 1),
            ford_width=integer(river_raw.get("ford_width", 3), 1),
            meander=float(number(river_raw.get("meander", 3.0), 0)),
        )
    else:
        river = _RiverConfig()

    forests_raw = _check_mapping(raw.get("forests", {}), FOREST_KEYS, "landscape.forests")
    if forests_raw:
        min_size = integer(forests_raw.get("min_size", 8), 1)
        max_size = integer(forests_raw.get("max_size", 18), 1)
        if max_size < min_size:
            raise ValueError("landscape.forests.max_size must be >= min_size")
        forests = _ForestsConfig(
            groves=_count_option(forests_raw, "groves", "groves_per_seat", seats, 3),
            min_size=min_size,
            max_size=max_size,
            wood_per_tree=integer(forests_raw.get("wood_per_tree", 100), 1),
        )
    else:
        forests = _ForestsConfig()

    minerals_raw = _check_mapping(raw.get("minerals", {}), MINERAL_KEYS, "landscape.minerals")
    if minerals_raw:
        minerals = _MineralsConfig(
            gold=_count_option(minerals_raw, "gold_clusters", "gold_per_seat", seats, 1),
            stone=_count_option(minerals_raw, "stone_clusters", "stone_per_seat", seats, 1),
            cluster_size=integer(minerals_raw.get("cluster_size", 3), 1),
            gold_amount=integer(minerals_raw.get("gold_amount", 800), 1),
            stone_amount=integer(minerals_raw.get("stone_amount", 350), 1),
        )
    else:
        minerals = _MineralsConfig()

    return _LandscapeConfig(
        enabled=enabled,
        safe_radius=safe_radius,
        hills=hills,
        river=river,
        forests=forests,
        minerals=minerals,
    )


def _stream(seed, cfg, name):
    return Random(f"{seed}:landscape:{cfg.terrain}:{len(cfg.teams)}:{cfg.spacing}:{name}")


def _passable_land(tiles, blocked, x, y):
    return tiles[y][x] in (".", "=") and (x, y) not in blocked


def _flood_land(tiles, blocked, start):
    width, height = len(tiles[0]), len(tiles)
    sx, sy = start
    if not (0 <= sx < width and 0 <= sy < height) or not _passable_land(tiles, blocked, sx, sy):
        return set()
    seen = {start}
    queue = deque([start])
    while queue:
        x, y = queue.popleft()
        for dx, dy in CARDINAL:
            nx, ny = x + dx, y + dy
            if (
                0 <= nx < width
                and 0 <= ny < height
                and (nx, ny) not in seen
                and _passable_land(tiles, blocked, nx, ny)
            ):
                seen.add((nx, ny))
                queue.append((nx, ny))
    return seen


def _groups_connected(tiles, blocked, groups):
    """Verify every anchor group stays mutually 4-connected on passable land."""
    for anchors in groups:
        if not anchors:
            continue
        root = anchors[0]
        reached = _flood_land(tiles, blocked, root)
        if not all(cell in reached for cell in anchors):
            return False
    return True


def _collect_protections(cfg, base_grid, base_homes, book, safe_radius):
    width, height = base_grid.width, base_grid.height
    rows = base_grid.rows
    fallback = None
    if "start" not in book or "sites" not in book:
        fallback = openings()
    start_rows = book.get("start") if "start" in book else fallback["start"]
    site_rows = book.get("sites") if "sites" in book else fallback["sites"]
    offsets = site_groups(book, site_rows)
    if "site_reservations" in book:
        # Keep the map generator's occupied area identical across group sizes.
        # These extra cells do not spawn objects or consume a resource budget.
        reserve = site_groups(book, site_rows, "site_reservations")
        offsets = tuple(tuple(dict.fromkeys(actual + extra))
                        for actual, extra in zip(offsets, reserve))

    shore_y = None
    island_sets = {}
    shift_water = 0
    if cfg.terrain == "coast":
        shore_y = next((y for y, row in enumerate(rows) if "~" in row), None)
    elif cfg.terrain == "islands":
        for pos in base_homes.values():
            island_sets[pos] = component(base_grid, pos)
        shore_y = max(y for x, y in next(iter(island_sets.values()))) + 1
        shore_dist = book.get("islands", {}).get("shore_distance", DEFAULT_SHORE_DISTANCE)
        shift_water = shore_dist - DEFAULT_SHORE_DISTANCE

    safe_land = set()
    protected_land = set()
    protected_water = set()
    anchors_by_home = {}

    for home in sorted(base_homes.values()):
        hx, hy = home
        island = island_sets.get(home)
        anchors = set()
        if 0 <= hx < width and 0 <= hy < height and rows[hy][hx] == ".":
            anchors.add((hx, hy))

        def in_home_land(tx, ty):
            if not (0 <= tx < width and 0 <= ty < height) or rows[ty][tx] != ".":
                return False
            return island is None or (tx, ty) in island

        # Safe opening circle + explicit 4x4 TC footprint and 1-tile exit ring.
        r = max(safe_radius, 3)
        for ty in range(max(0, hy - r - 1), min(height, hy + r + 2)):
            for tx in range(max(0, hx - r - 1), min(width, hx + r + 2)):
                if not in_home_land(tx, ty):
                    continue
                if hypot(tx + 0.5 - hx, ty + 0.5 - hy) <= safe_radius or (
                    hx - 3 <= tx < hx + 3 and hy - 3 <= ty < hy + 3
                ):
                    safe_land.add((tx, ty))
                    protected_land.add((tx, ty))

        # Starting unit cells for both inward orientations.
        for row in start_rows:
            dx, dy = row[1], row[2]
            for orient in (1, -1):
                tx, ty = floor(hx + orient * dx), floor(hy + dy)
                if in_home_land(tx, ty):
                    protected_land.add((tx, ty))
                    anchors.add((tx, ty))

        # Starting resource sites for both orientations and all paired site offsets.
        for row, group in zip(site_rows, offsets):
            _, dx, dy, _, *media = row
            medium = media[0] if media else "land"
            if medium == "water" and cfg.terrain == "open":
                continue
            dy_eff = dy + shift_water if medium == "water" else dy
            shifts = (-1, 0, 1) if abs(dx) >= 5 else (0,)
            for orient in (1, -1):
                for sx, sy in ((shift + ox, oy) for shift in shifts for ox, oy in group):
                    tx, ty = floor(hx + orient * (dx + sx)), floor(hy + dy_eff + sy)
                    if not (0 <= tx < width and 0 <= ty < height):
                        continue
                    if medium == "land" and in_home_land(tx, ty):
                        protected_land.add((tx, ty))
                        anchors.add((tx, ty))
                    elif medium == "water" and rows[ty][tx] == SYMBOL["water"]:
                        protected_water.add((tx, ty))

        # Dock siting area and island landing beaches.
        if shore_y is not None:
            for ty in range(shore_y, min(height, shore_y + 4)):
                for tx in range(max(0, hx - 3), min(width, hx + 4)):
                    if rows[ty][tx] == "~":
                        protected_water.add((tx, ty))
            land_span = 9 if cfg.terrain == "islands" else 4
            for tx in range(max(0, hx - land_span), min(width, hx + land_span + 1)):
                for ty in (shore_y - 2, shore_y - 1):
                    if in_home_land(tx, ty):
                        if ty == shore_y - 1 or abs(tx - hx) <= 4:
                            protected_land.add((tx, ty))
                        if ty == shore_y - 1 and abs(tx - hx) <= 4:
                            anchors.add((tx, ty))
                if cfg.terrain == "islands" and in_home_land(tx, shore_y - 1) and abs(tx - hx) in (4, 8):
                    anchors.add((tx, shore_y - 1))

        anchors_by_home[home] = tuple(sorted(anchors))

    if cfg.terrain == "islands":
        land_groups = tuple(anchors_by_home[home] for home in sorted(base_homes.values()))
    else:
        merged = sorted({cell for group in anchors_by_home.values() for cell in group})
        land_groups = (tuple(merged),)

    return safe_land, protected_land, protected_water, land_groups, island_sets


def _ray_to_border(cx, cy, angle, width, height):
    dx, dy = cos(angle), sin(angle)
    ts = []
    if dx > 1e-9:
        ts.append((width - 1 - cx) / dx)
    elif dx < -1e-9:
        ts.append((0 - cx) / dx)
    if dy > 1e-9:
        ts.append((height - 1 - cy) / dy)
    elif dy < -1e-9:
        ts.append((0 - cy) / dy)
    t = min(v for v in ts if v > 0)
    x = max(0, min(width - 1, round(cx + dx * t)))
    y = max(0, min(height - 1, round(cy + dy * t)))
    return x, y


def _nearest_free_border(point, forbidden, width, height):
    px, py = point
    best = None
    best_d = float("inf")
    for x in range(width):
        for y in (0, height - 1):
            if (x, y) not in forbidden:
                d = hypot(x - px, y - py)
                if d < best_d:
                    best_d, best = d, (x, y)
    for y in range(1, height - 1):
        for x in (0, width - 1):
            if (x, y) not in forbidden:
                d = hypot(x - px, y - py)
                if d < best_d:
                    best_d, best = d, (x, y)
    return best


def _curve_distance_field(curve_cells, width, height, max_dist=20):
    dist_map = [[max_dist] * width for _ in range(height)]
    queue = deque()
    for x, y in curve_cells:
        if 0 <= x < width and 0 <= y < height and dist_map[y][x] == max_dist:
            dist_map[y][x] = 0
            queue.append((x, y))
    while queue:
        x, y = queue.popleft()
        nd = dist_map[y][x] + 1
        if nd >= max_dist:
            continue
        for dx, dy in CARDINAL:
            nx, ny = x + dx, y + dy
            if 0 <= nx < width and 0 <= ny < height and dist_map[ny][nx] > nd:
                dist_map[ny][nx] = nd
                queue.append((nx, ny))
    return dist_map


def _route_river(start, end, forbidden, curve_dist, width, height):
    frontier = [(0.0, 0.0, start[0], start[1])]
    costs = {start: 0.0}
    via = {start: None}
    while frontier:
        _, g, x, y = heapq.heappop(frontier)
        if g > costs[x, y]:
            continue
        if (x, y) == end:
            path = []
            cur = end
            while cur is not None:
                path.append(cur)
                cur = via[cur]
            path.reverse()
            return path
        for dx, dy in CARDINAL:
            nx, ny = x + dx, y + dy
            if not (0 <= nx < width and 0 <= ny < height):
                continue
            if (nx, ny) in forbidden:
                continue
            step = 1.0 + 0.45 * curve_dist[ny][nx]
            ng = g + step
            if ng < costs.get((nx, ny), float("inf")):
                costs[nx, ny] = ng
                via[nx, ny] = (x, y)
                h = abs(nx - end[0]) + abs(ny - end[1])
                heapq.heappush(frontier, (ng + h, ng, nx, ny))
    return []


def _ensure_land_connectivity(tiles, land_groups, ford_width):
    """If a river splits land anchors, convert the shortest water crossing to '='."""
    width, height = len(tiles[0]), len(tiles)
    empty = frozenset()
    for anchors in land_groups:
        if len(anchors) < 2:
            continue
        root = anchors[0]
        # At most len(anchors) bridges needed to unify all components.
        for _ in range(len(anchors)):
            reached = _flood_land(tiles, empty, root)
            missing = [cell for cell in anchors if cell not in reached]
            if not missing:
                break
            target = missing[0]
            # 0-1 BFS: land/ford cost 0, water cost 1, cliffs forbidden.
            dist_grid = {cell: 0 for cell in reached}
            via = {cell: None for cell in reached}
            dq = deque(reached)
            found = None
            while dq:
                x, y = dq.popleft()
                if (x, y) == target:
                    found = target
                    break
                cur_d = dist_grid[x, y]
                for dx, dy in CARDINAL:
                    nx, ny = x + dx, y + dy
                    if not (0 <= nx < width and 0 <= ny < height):
                        continue
                    ch = tiles[ny][nx]
                    if ch == "#":
                        continue
                    w = 0 if ch in (".", "=") else 1
                    nd = cur_d + w
                    if nd < dist_grid.get((nx, ny), 10**9):
                        dist_grid[nx, ny] = nd
                        via[nx, ny] = (x, y)
                        if w == 0:
                            dq.appendleft((nx, ny))
                        else:
                            dq.append((nx, ny))
            if found is None:
                break
            bridge = []
            cur = found
            while cur is not None:
                if tiles[cur[1]][cur[0]] == "~":
                    bridge.append(cur)
                cur = via[cur]
            for bx, by in bridge:
                tiles[by][bx] = "="
                if ford_width > 1:
                    for dx, dy in CARDINAL:
                        nx, ny = bx + dx, by + dy
                        if 0 <= nx < width and 0 <= ny < height and tiles[ny][nx] == "~":
                            tiles[ny][nx] = "="


def _carve_river(tiles, base_homes, protected_land, land_groups, river_cfg, rng):
    width, height = len(tiles[0]), len(tiles)
    cx, cy = (width - 1) / 2.0, (height - 1) / 2.0
    angles = sorted(atan2(hy - cy, hx - cx) for hx, hy in base_homes.values())
    n = len(angles)
    gaps = []
    for i in range(n):
        a = angles[i]
        b = angles[(i + 1) % n] + (tau if i + 1 == n else 0.0)
        gaps.append((a + b) / 2.0)

    margin = max(1, river_cfg.width // 2)
    inflated = set(protected_land)
    for px, py in protected_land:
        for dy in range(-margin, margin + 1):
            for dx in range(-margin, margin + 1):
                nx, ny = px + dx, py + dy
                if 0 <= nx < width and 0 <= ny < height:
                    inflated.add((nx, ny))

    gap_order = list(range(n))
    rng.shuffle(gap_order)
    centerline = []
    for forbid in (inflated, protected_land):
        for idx in gap_order:
            step_across = n // 2 if n % 2 == 0 else rng.choice((n // 2, (n + 1) // 2))
            opp = (idx + step_across) % n
            jitter_a = rng.uniform(-0.18, 0.18)
            jitter_b = rng.uniform(-0.18, 0.18)
            raw_start = _ray_to_border(cx, cy, gaps[idx] + jitter_a, width, height)
            raw_end = _ray_to_border(cx, cy, gaps[opp] + jitter_b, width, height)
            start = _nearest_free_border(raw_start, forbid, width, height)
            end = _nearest_free_border(raw_end, forbid, width, height)
            if not start or not end or hypot(start[0] - end[0], start[1] - end[1]) < min(width, height) * 0.4:
                continue

            # Quadratic Bezier through a slightly jittered map center + sinusoidal meander.
            mid_x = cx + rng.uniform(-river_cfg.meander, river_cfg.meander)
            mid_y = cy + rng.uniform(-river_cfg.meander, river_cfg.meander)
            vx, vy = end[0] - start[0], end[1] - start[1]
            vlen = max(1.0, hypot(vx, vy))
            px_n, py_n = -vy / vlen, vx / vlen
            phase = rng.uniform(0.0, tau)
            freq = rng.uniform(1.0, 2.0)

            curve_cells = set()
            samples = max(64, (width + height) * 2)
            for s in range(samples + 1):
                t = s / samples
                inv = 1.0 - t
                bx = inv * inv * start[0] + 2.0 * inv * t * mid_x + t * t * end[0]
                by = inv * inv * start[1] + 2.0 * inv * t * mid_y + t * t * end[1]
                wiggle = river_cfg.meander * sin(tau * freq * t + phase) * sin(pi * t)
                qx = max(0, min(width - 1, round(bx + px_n * wiggle)))
                qy = max(0, min(height - 1, round(by + py_n * wiggle)))
                curve_cells.add((qx, qy))

            field = _curve_distance_field(curve_cells, width, height)
            path = _route_river(start, end, forbid, field, width, height)
            if path:
                centerline = path
                break
        if centerline:
            break

    if not centerline:
        return set()

    # Expand centerline to configured width, keeping all covering step indices per cell.
    river_steps = {}
    w = river_cfg.width
    for i, (rx, ry) in enumerate(centerline):
        candidates = [(rx, ry)]
        if w == 2:
            if i + 1 < len(centerline):
                dx = centerline[i + 1][0] - rx
                dy = centerline[i + 1][1] - ry
            elif i > 0:
                dx = rx - centerline[i - 1][0]
                dy = ry - centerline[i - 1][1]
            else:
                dx, dy = 0, 1
            ox, oy = (0, 1) if dx != 0 else (1, 0)
            candidates.append((rx + ox, ry + oy))
        elif w >= 3:
            rad = (w - 1) / 2.0 + 0.15
            span = ceil(rad)
            for dy in range(-span, span + 1):
                for dx in range(-span, span + 1):
                    if hypot(dx, dy) <= rad:
                        candidates.append((rx + dx, ry + dy))
        for tx, ty in candidates:
            if not (0 <= tx < width and 0 <= ty < height):
                continue
            if (tx, ty) in protected_land:
                continue
            river_steps.setdefault((tx, ty), set()).add(i)

    # Keep only the single 4-connected waterway containing centerline[0].
    connected_river = {centerline[0]}
    queue = deque([centerline[0]])
    while queue:
        rx, ry = queue.popleft()
        for dx, dy in CARDINAL:
            nb = (rx + dx, ry + dy)
            if nb in river_steps and nb not in connected_river:
                connected_river.add(nb)
                queue.append(nb)

    for tx, ty in connected_river:
        tiles[ty][tx] = "~"

    # Place shallow fords along interior river segments, ensuring water remains between fords.
    length = len(centerline)
    pad = min(4, max(1, length // 10))
    usable = max(1, length - 2 * pad)
    count = min(river_cfg.fords, max(1, usable // max(2, river_cfg.ford_width + 2)))
    seg = usable / count
    eff_fw = min(river_cfg.ford_width, max(1, int(seg) - 1))
    half_l = eff_fw // 2
    half_r = eff_fw - half_l

    ford_steps = set()
    for k in range(count):
        lo = pad + int(k * seg) + half_l
        hi = pad + int((k + 1) * seg) - half_r - 1
        center_idx = rng.randint(lo, hi) if lo <= hi else pad + int((k + 0.5) * seg)
        for s in range(max(1, center_idx - half_l), min(length - 1, center_idx + half_r)):
            ford_steps.add(s)

    for tx, ty in connected_river:
        if river_steps[tx, ty] & ford_steps:
            tiles[ty][tx] = "="

    _ensure_land_connectivity(tiles, land_groups, river_cfg.ford_width)

    # Return a 1-tile apron around '=' cells so forests/cliffs do not cork ford entrances.
    ford_apron = set()
    for y in range(height):
        for x in range(width):
            if tiles[y][x] == "=":
                ford_apron.add((x, y))
                for dx, dy in CARDINAL:
                    nx, ny = x + dx, y + dy
                    if 0 <= nx < width and 0 <= ny < height and tiles[ny][nx] == ".":
                        ford_apron.add((nx, ny))
    return ford_apron


def _place_hills(tiles, heights, safe_land, island_sets, hills_cfg, rng):
    if hills_cfg.count <= 0 or hills_cfg.max_height <= 0:
        return
    width, height = len(tiles[0]), len(tiles)
    if island_sets:
        buckets = []
        for home in sorted(island_sets):
            cells = [
                (x, y)
                for (x, y) in sorted(island_sets[home])
                if tiles[y][x] == "." and (x, y) not in safe_land
            ]
            rng.shuffle(cells)
            buckets.append(cells)
    else:
        cells = [
            (x, y)
            for y in range(1, height - 1)
            for x in range(1, width - 1)
            if tiles[y][x] == "." and (x, y) not in safe_land
        ]
        rng.shuffle(cells)
        buckets = [cells]

    centers = []
    min_spacing = max(3, hills_cfg.radius)
    for pass_spacing in (min_spacing, max(2, min_spacing // 2)):
        if len(centers) >= hills_cfg.count:
            break
        progress = True
        cursors = [0] * len(buckets)
        while len(centers) < hills_cfg.count and progress:
            progress = False
            for bi, bucket in enumerate(buckets):
                if len(centers) >= hills_cfg.count:
                    break
                while cursors[bi] < len(bucket):
                    cand = bucket[cursors[bi]]
                    cursors[bi] += 1
                    if all(hypot(cand[0] - cx, cand[1] - cy) >= pass_spacing for cx, cy in centers):
                        centers.append(cand)
                        progress = True
                        break

    for idx, (cx, cy) in enumerate(centers):
        peak = hills_cfg.max_height if idx == 0 else rng.randint(1, hills_cfg.max_height)
        rad = max(2.0, hills_cfg.radius * rng.uniform(0.8, 1.2))
        rot = rng.uniform(0.0, tau)
        cos_r, sin_r = cos(rot), sin(rot)
        sx = rng.uniform(0.75, 1.35)
        sy = rng.uniform(0.75, 1.35)
        p1, p2, p3 = rng.uniform(0, tau), rng.uniform(0, tau), rng.uniform(0, tau)
        a1, a2, a3 = rng.uniform(0.08, 0.24), rng.uniform(0.06, 0.18), rng.uniform(0.04, 0.12)
        span = ceil(rad * 1.6) + 2
        for ty in range(max(0, cy - span), min(height, cy + span + 1)):
            for tx in range(max(0, cx - span), min(width, cx + span + 1)):
                if tiles[ty][tx] != "." or (tx, ty) in safe_land:
                    continue
                dx, dy = tx - cx, ty - cy
                rx = (dx * cos_r + dy * sin_r) / sx
                ry = (-dx * sin_r + dy * cos_r) / sy
                dist_r = hypot(rx, ry)
                theta = atan2(ry, rx)
                warp = 1.0 + a1 * sin(2 * theta + p1) + a2 * cos(3 * theta + p2) + a3 * sin(5 * theta + p3)
                eff_r = max(1.5, rad * max(0.55, warp))
                if dist_r < eff_r:
                    ratio = 1.0 - dist_r / eff_r
                    h = min(peak, max(1, ceil(peak * ratio)))
                    if h > heights[ty][tx]:
                        heights[ty][tx] = h

    # Smooth isolated single-tile spikes while keeping safe zones and water flat.
    smoothed = [row[:] for row in heights]
    for y in range(height):
        for x in range(width):
            h = heights[y][x]
            if h <= 0:
                continue
            if tiles[y][x] != "." or (x, y) in safe_land:
                smoothed[y][x] = 0
                continue
            support = sum(
                1
                for dx, dy in CARDINAL
                if 0 <= x + dx < width and 0 <= y + dy < height and heights[y + dy][x + dx] >= h - 1
            )
            if support < 2:
                smoothed[y][x] = max(0, h - 1)
    for y in range(height):
        heights[y] = smoothed[y]


def _place_cliffs(tiles, heights, forbidden, land_groups, island_sets, cliffs_count, rng):
    if cliffs_count <= 0:
        return
    width, height = len(tiles[0]), len(tiles)
    if island_sets:
        buckets = []
        for home in sorted(island_sets):
            cells = [
                (x, y)
                for (x, y) in sorted(island_sets[home])
                if tiles[y][x] == "." and (x, y) not in forbidden
            ]
            rng.shuffle(cells)
            buckets.append(cells)
    else:
        cells = [
            (x, y)
            for y in range(1, height - 1)
            for x in range(1, width - 1)
            if tiles[y][x] == "." and (x, y) not in forbidden
        ]
        # Prefer elevated tiles when hills exist, while still varying by seed.
        rng.shuffle(cells)
        cells.sort(key=lambda c: heights[c[1]][c[0]] == 0)
        buckets = [cells]

    placed = 0
    empty = frozenset()
    cursors = [0] * len(buckets)
    max_attempts = cliffs_count * 12
    attempts = 0
    while placed < cliffs_count and attempts < max_attempts:
        progressed = False
        for bi, bucket in enumerate(buckets):
            if placed >= cliffs_count or attempts >= max_attempts:
                break
            while cursors[bi] < len(bucket) and attempts < max_attempts:
                sx, sy = bucket[cursors[bi]]
                cursors[bi] += 1
                attempts += 1
                if tiles[sy][sx] != "." or (sx, sy) in forbidden:
                    continue
                ridge = [(sx, sy)]
                d_idx = rng.randrange(4)
                target_len = rng.randint(3, 5)
                cx, cy = sx, sy
                for _ in range(target_len - 1):
                    d_idx = (d_idx + rng.choice((-1, 0, 0, 1))) % 4
                    dx, dy = CARDINAL[d_idx]
                    nx, ny = cx + dx, cy + dy
                    if (
                        0 <= nx < width
                        and 0 <= ny < height
                        and tiles[ny][nx] == "."
                        and (nx, ny) not in forbidden
                        and (nx, ny) not in ridge
                    ):
                        ridge.append((nx, ny))
                        cx, cy = nx, ny
                for rx, ry in ridge:
                    tiles[ry][rx] = "#"
                if _groups_connected(tiles, empty, land_groups):
                    placed += 1
                    progressed = True
                    break
                for rx, ry in ridge:
                    tiles[ry][rx] = "."
        if not progressed:
            break


def _grow_grove(start, target_size, eligible, used, rng):
    cluster = [start]
    in_cluster = {start}
    frontier = []
    for dx, dy in CARDINAL:
        nb = (start[0] + dx, start[1] + dy)
        if nb in eligible and nb not in used:
            frontier.append(nb)
    while len(cluster) < target_size and frontier:
        idx = rng.randrange(len(frontier))
        cell = frontier.pop(idx)
        if cell in in_cluster or cell in used or cell not in eligible:
            continue
        in_cluster.add(cell)
        cluster.append(cell)
        for dx, dy in CARDINAL:
            nb = (cell[0] + dx, cell[1] + dy)
            if nb in eligible and nb not in used and nb not in in_cluster:
                frontier.append(nb)
    return cluster


def _place_forests(tiles, forbidden, land_groups, island_sets, forests_cfg, rng):
    if forests_cfg.groves <= 0:
        return set()
    empty = frozenset()
    reachable = set()
    for anchors in land_groups:
        if anchors:
            reachable |= _flood_land(tiles, empty, anchors[0])
    eligible = {
        (x, y)
        for (x, y) in reachable
        if tiles[y][x] == "." and (x, y) not in forbidden
    }
    if not eligible:
        return set()

    if island_sets:
        buckets = []
        for home in sorted(island_sets):
            cells = sorted(eligible & island_sets[home])
            rng.shuffle(cells)
            buckets.append(cells)
    else:
        cells = sorted(eligible)
        rng.shuffle(cells)
        buckets = [cells]

    forest = set()
    grove_centers = []
    placed = 0
    cursors = [0] * len(buckets)
    max_attempts = max(forests_cfg.groves * 8, 16)
    attempts = 0
    min_center_dist = 4

    while placed < forests_cfg.groves and attempts < max_attempts:
        progressed = False
        for bi, bucket in enumerate(buckets):
            if placed >= forests_cfg.groves or attempts >= max_attempts:
                break
            while cursors[bi] < len(bucket) and attempts < max_attempts:
                seed_cell = bucket[cursors[bi]]
                cursors[bi] += 1
                if seed_cell in forest:
                    continue
                if any(hypot(seed_cell[0] - gx, seed_cell[1] - gy) < min_center_dist for gx, gy in grove_centers):
                    continue
                attempts += 1
                target = rng.randint(forests_cfg.min_size, forests_cfg.max_size)
                cluster = _grow_grove(seed_cell, target, eligible, forest, rng)
                if not cluster:
                    continue
                trial = forest | set(cluster)
                if _groups_connected(tiles, trial, land_groups):
                    forest = trial
                    grove_centers.append(seed_cell)
                    placed += 1
                    progressed = True
                    break
                # Try a trimmed half-size prefix before discarding this candidate.
                half = cluster[: max(1, len(cluster) // 2)]
                trial_half = forest | set(half)
                if len(half) >= max(2, forests_cfg.min_size // 2) and _groups_connected(
                    tiles, trial_half, land_groups
                ):
                    forest = trial_half
                    grove_centers.append(seed_cell)
                    placed += 1
                    progressed = True
                    break
        if not progressed:
            if min_center_dist > 2:
                min_center_dist = 2
                cursors = [0] * len(buckets)
            else:
                break
    return forest


def _place_minerals(tiles, forest, forbidden, land_groups, island_sets, minerals_cfg, rng):
    if minerals_cfg.gold <= 0 and minerals_cfg.stone <= 0:
        return []
    reachable = set()
    for anchors in land_groups:
        if anchors:
            reachable |= _flood_land(tiles, forest, anchors[0])
    eligible = {
        (x, y)
        for (x, y) in reachable
        if tiles[y][x] == "." and (x, y) not in forbidden and (x, y) not in forest
    }
    if not eligible:
        return []

    if island_sets:
        buckets = []
        for home in sorted(island_sets):
            cells = sorted(eligible & island_sets[home])
            rng.shuffle(cells)
            buckets.append(cells)
    else:
        cells = sorted(eligible)
        rng.shuffle(cells)
        buckets = [cells]

    taken = set()
    cluster_centers = []
    nodes = []

    def place_kind(kind, count, amount):
        nonlocal taken
        if count <= 0:
            return
        placed = 0
        min_dist = 4
        cursors = [0] * len(buckets)
        max_attempts = max(count * 10, 16)
        attempts = 0
        while placed < count and attempts < max_attempts:
            progressed = False
            for bi, bucket in enumerate(buckets):
                if placed >= count or attempts >= max_attempts:
                    break
                while cursors[bi] < len(bucket) and attempts < max_attempts:
                    cell = bucket[cursors[bi]]
                    cursors[bi] += 1
                    if cell in taken:
                        continue
                    if any(hypot(cell[0] - cx, cell[1] - cy) < min_dist for cx, cy in cluster_centers):
                        continue
                    attempts += 1
                    cluster = _grow_grove(cell, minerals_cfg.cluster_size, eligible, taken, rng)
                    if not cluster:
                        continue
                    for mx, my in cluster:
                        taken.add((mx, my))
                        nodes.append((kind, (mx + 0.5, my + 0.5), amount, "land", False))
                    cluster_centers.append(cell)
                    placed += 1
                    progressed = True
                    break
            if not progressed:
                if min_dist > 2:
                    min_dist = 2
                    cursors = [0] * len(buckets)
                else:
                    break

    place_kind("gold", minerals_cfg.gold, minerals_cfg.gold_amount)
    place_kind("stone", minerals_cfg.stone, minerals_cfg.stone_amount)
    return nodes


def layout(cfg, reverse=False, book=None, seed=0):
    """Return (grid, homes, nodes) using sim.match._layout as the base geometry.

    When book has no 'landscape' section (or landscape is empty / disabled), the
    original base layout is returned with no additional nodes. Otherwise returns
    an immutable Grid (with heights and optional '=' fords / '#' cliffs, without
    pre-applying set_forest), seat homes, and deterministically ordered 5-tuples:
    (kind, (x, y), amount, medium, blocks).
    """
    if not isinstance(cfg, Match):
        raise ValueError("cfg must be a Match instance")
    _check_bool(reverse, "reverse")
    if book is not None and not isinstance(book, dict):
        raise ValueError("book must be a mapping or None")
    integer(seed)

    book_map = book or {}
    raw_landscape = book_map.get("landscape")
    if raw_landscape is None or raw_landscape == {}:
        grid, homes = _layout(cfg, reverse, book_map)
        return grid, homes, ()

    parsed = _parse_config(raw_landscape, len(cfg.teams))
    if not parsed.enabled:
        grid, homes = _layout(cfg, reverse, book_map)
        return grid, homes, ()

    # Always generate in canonical (reverse=False) frame, then mirror horizontally
    # when reverse=True for exact spatial symmetry across tiles, heights, and nodes.
    base_grid, base_homes = _layout(cfg, False, book_map)
    width, height = base_grid.width, base_grid.height
    tiles = [list(row) for row in base_grid.rows]
    heights = [[0] * width for _ in range(height)]

    safe_land, protected_land, _protected_water, land_groups, island_sets = _collect_protections(
        cfg, base_grid, base_homes, book_map, parsed.safe_radius
    )

    ford_apron = set()
    if cfg.terrain == "open" and parsed.river.enabled:
        ford_apron = _carve_river(
            tiles,
            base_homes,
            protected_land,
            land_groups,
            parsed.river,
            _stream(seed, cfg, "river"),
        )

    _place_hills(
        tiles,
        heights,
        safe_land,
        island_sets,
        parsed.hills,
        _stream(seed, cfg, "hills"),
    )

    _place_cliffs(
        tiles,
        heights,
        protected_land | ford_apron,
        land_groups,
        island_sets,
        parsed.hills.cliffs,
        _stream(seed, cfg, "cliffs"),
    )

    forest_cells = _place_forests(
        tiles,
        protected_land | ford_apron,
        land_groups,
        island_sets,
        parsed.forests,
        _stream(seed, cfg, "forests"),
    )

    mineral_nodes = _place_minerals(
        tiles,
        forest_cells,
        protected_land | ford_apron,
        land_groups,
        island_sets,
        parsed.minerals,
        _stream(seed, cfg, "minerals"),
    )

    forest_nodes = [
        ("wood", (fx + 0.5, fy + 0.5), parsed.forests.wood_per_tree, "land", True)
        for fx, fy in forest_cells
    ]
    canon_nodes = sorted(
        forest_nodes + mineral_nodes,
        key=lambda n: (not n[4], n[0], n[1][1], n[1][0], n[3], n[2]),
    )

    if reverse:
        final_rows = tuple("".join(reversed(row)) for row in tiles)
        final_heights = tuple(tuple(reversed(row)) for row in heights)
        final_homes = {seat: (width - hx, hy) for seat, (hx, hy) in base_homes.items()}
        final_nodes = tuple(
            (kind, (width - x, y), amount, medium, blocks)
            for kind, (x, y), amount, medium, blocks in canon_nodes
        )
    else:
        final_rows = tuple("".join(row) for row in tiles)
        final_heights = tuple(tuple(row) for row in heights)
        final_homes = base_homes
        final_nodes = tuple(canon_nodes)

    return Grid(final_rows, heights=final_heights), final_homes, final_nodes
