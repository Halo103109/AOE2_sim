"""Deterministic, bounded approximation for the explicitly supported RMS subset.

No game binaries, archives, XS or mod code are executed. Every successful run keeps the
source digest, selected branches and normalized opening for later comparison.
"""
from __future__ import annotations

from collections import defaultdict
from hashlib import sha256
from itertools import combinations
import heapq
import math
import random

from .. import converted
from ..map import Grid
from .projection import (ANIMALS, BEACH, DECORATION, GATE_FORMS, HERDS, MAX_ENTITIES, NEUTRAL_LOTS, SOURCE_IDS, SOURCES,
                         Issues, assemble, capacity_error, dense_terrain, project, terrain_symbol)
from .rms_areas import ActorAreas
from .rms_cliffs import DECORATIONS, ridges
from .rms_connections import Land, NoRoute, cost, networks, paint_link, route
from .rms_draws import MapRandom
from .rms_elevation import Elevations, smooth
from .rms_land import fill_gaps, shore
from .rms_terrain import paint
from .rms_objects import begin as begin_placement
from .rms_origins import layout, percent
from .rms_regions import Expansion, Region
from .rms_parser import Reader
from .setup import create

VERSION = "sim.rms.subset.v10"
FORESTS = {10, 13, 17, 18, 19, 20, 21, 48, 49, 50, 55, 56, 88, 89, 104, 105, 106,
           110, 112, 113, 128, 131, 132, 133}


def limited(n, low, high, name):
    if type(n) is not int or not low <= n <= high:
        raise ValueError(f"{name} 超出支持范围 {low} 至 {high}")
    return n


def terrain(value):
    if terrain_symbol(value) is None:
        raise ValueError(f"不支持地形编号 {value}")
    return value


def around(x, y, radius, size):
    for j in range(max(0, y-radius), min(size, y+radius+1)):
        for i in range(max(0, x-radius), min(size, x+radius+1)):
            if (i-x)**2 + (j-y)**2 <= radius**2:
                yield i, j


def roster(teams, count):
    """An explicit lobby choice, independent of a script's land zones."""
    if teams is None:
        return [None]*count
    if isinstance(teams, str):
        try:
            teams = [int(value) for value in teams.split(",")]
        except ValueError:
            raise ValueError("队伍用逗号分隔，0 代表独立席位") from None
    if not isinstance(teams, (tuple, list)) or len(teams) != count:
        raise ValueError(f"需要为 {count} 个席位指定队伍")
    result = [None if k is None else limited(k, 0, 32, "队伍编号") or None for k in teams]
    if len({t or -i for i, t in enumerate(result, 1)}) < 2:
        raise ValueError("地图需要两个或更多敌对阵营")
    return result


def _spacing_search(candidates, spacing, needed, charge=None):
    """Return a complete set of centres or a proven capacity, never a partial fit.

    Candidate order is significant. Each unordered set is visited at most once.
    A limit on visits or an unexamined layout is not an impossibility proof.
    """
    n = len(candidates)
    if not spacing or not 2 <= needed <= 8 or not 0 < n <= 1024:
        return (), None
    compatible = {}
    remaining = 50_000
    best = 0
    selected = []

    def right(i):
        if i not in compatible:
            if charge:
                charge(n-i-1)
            x, y = candidates[i]
            mask = 0
            for j in range(i+1, n):
                u, v = candidates[j]
                if max(abs(x-u), abs(y-v)) >= spacing:
                    mask |= 1 << j
            compatible[i] = mask
        return compatible[i]

    def visit(options):
        nonlocal remaining, best
        best = max(best, len(selected))
        if best == needed:
            return True
        while len(selected)+options.bit_count() > best and remaining:
            first = options & -options
            options ^= first
            remaining -= 1
            i = first.bit_length()-1
            selected.append(candidates[i])
            if visit(options & right(i)):
                return True
            selected.pop()
        return False

    found = visit((1 << n)-1)
    if charge:
        charge(50_000-remaining)
    if found:
        return tuple(selected), None
    return (), best if remaining else None


def _spacing_limit(candidates, spacing, needed):
    """A failure diagnostic only. Keep the previous bound on proof work."""
    if len(candidates) > 512:
        return None
    return _spacing_search(candidates, spacing, needed)[1]


def _space_groups(choices, spacing, needed, charge):
    """Keep the seeded pop order when it can accommodate all the centres."""
    if not spacing or not 2 <= needed <= 8 or not needed <= len(choices) <= 1024:
        return False
    selected = []
    for x, y in reversed(choices):
        charge(1+len(selected))
        if all(max(abs(x-i), abs(y-j)) >= spacing for i, j in selected):
            selected.append((x, y))
            if len(selected) == needed:
                return False
    fit, _ = _spacing_search(choices[::-1], spacing, needed, charge)
    if not fit:
        return False
    # Only prioritize these anchors. The original group placement code still
    # checks every footprint, member, distance band, exclusion and area rule.
    charge(len(choices))
    preferred = set(fit)
    choices[:] = [p for p in choices if p not in preferred]
    choices.extend(reversed(fit))
    return True


def _placement_limit(oid, owner, origin, homes, size, group, groups, number, centres, candidates,
                     low, high, temporary, gap, tried, best, where):
    """Geometric upper bounds for this layout, not a verdict on the original game."""
    # Earlier commands and player lands stay fixed. For each seat, centres and
    # span are taken BEFORE consuming any random candidate for its groups.
    locations = [origin] if origin else list(homes)
    upper = (max(min(max(abs(x-i), abs(y-j)) for i, j in locations)
                 for x in range(size) for y in range(size)) if locations else None)
    span = None
    if candidates:
        # The largest coordinate extent equals the greatest pairwise
        # Chebyshev distance. No quadratic search is necessary.
        span = max(max(p[k] for p in candidates)-min(p[k] for p in candidates) for k in (0, 1))
    scope = "player" if owner else "land" if origin else "nearest" if locations else "global"
    data = dict(objectId=oid, seat=owner or None, scope=scope, line=where, metric="chebyshev",
                group=group, groups=groups, perGroup=number, initialCenters=centres,
                mapDistanceUpper=upper, minimumDistance=low, maximumDistance=high,
                centerSpan=span, minimumSpacing=max(temporary, gap), tried=tried, mostPlaced=best)
    target = f"席位 {owner} 的分区中心" if owner else "指定分区中心" if origin else "最近玩家分区中心"
    if upper is not None and upper < low:
        data["limit"] = "distance"
        note = f"当前布局即使忽略地形，全图离{target}最远也只有 {upper} 格，达不到 {low} 格"
    elif span is not None and groups > 1 and span < max(temporary, gap):
        data["limit"] = "spacing"
        note = (f"此批投放前有 {centres} 个候选中心，最远相距 {span} 格，"
                f"达不到组距 {max(temporary, gap)} 格")
    elif (capacity := _spacing_limit(candidates, max(temporary, gap), groups)) is not None:
        data.update(limit="spacing", maxCompatibleCenters=capacity)
        note = (f"此批投放前有 {centres} 个候选中心，按组距 {max(temporary, gap)} 格"
                f"最多同时选择 {capacity} 个，少于所需的 {groups} 组")
    else:
        data["limit"] = "search"
        note = f"此批投放前有 {centres} 个候选中心，未找到完整摆放。未证明无解"
    return data, note


class Builder:
    def __init__(self, program, size, count, seed, profile, issues, teams, *, team_positions=True):
        self.program, self.size, self.count = program, size, count
        self.teams = teams
        self.profile, self.issues = profile, issues
        self.rng = random.Random((seed & 0xffffffff) ^ 0xA2D3)
        self.tiles = [[terrain(program.base)] * size for _ in range(size)]
        self.levels = [[0] * size for _ in range(size)]
        self.homes = {}
        self.lands = []
        self.seed = seed
        self.team_positions = team_positions
        self.beaches = {}
        self.land_ids = {}
        self.land_context = {}
        self.masks = {}
        self.occupied = set()
        self.cliff_paths = []
        self.exclusions = set()
        self.forest = set()
        self.tree_count = 0
        self.dense = False
        self.objects = []
        self.wall_preview = False
        self.catalog = converted.script_catalog(profile)[0]
        self.budget = 14_000_000
        self.areas = ActorAreas(size, self.charge)
        self.placement = None
        self.at = "RMS"
        self.failure = None

    def charge(self, n):
        self.budget -= n
        if self.budget < 0:
            raise ValueError("RMS 生成操作超过预算")

    def quota(self, a, default, divisor=1, *, hills=False):
        n = self.size**2
        if "land_percent" in a and "number_of_tiles" in a:
            raise ValueError("不能同时指定 land_percent 与 number_of_tiles")
        if "land_percent" in a:
            return n * limited(a["land_percent"], 0, 100, "land_percent") // (100*divisor)
        tiles = limited(a.get("number_of_tiles", default), 0, 1_000_000, "number_of_tiles")
        # For elevations, group scaling affects the number of clumps only.
        scale = a.get("set_scale_by_size") or (not hills and a.get("set_scale_by_groups"))
        return min(n, tiles*n//10000 if scale else tiles)

    def _areas(self, block):
        a, n = block.attributes, self.size
        self.at = block.where
        expand = block.name == "create_player_lands"
        if expand and a.keys() & {"assign_to_player", "land_position", "land_id"}:
            raise ValueError("不支持为 create_player_lands 指定单独坐标或所属玩家")
        if "set_zone_by_team" in a and ("zone" in a or not expand):
            raise ValueError("set_zone_by_team 只适用于未指定 zone 的 create_player_lands")
        if "number_of_tiles" in a and "land_percent" in a:
            raise ValueError("不能同时指定 land_percent 与 number_of_tiles")
        if "number_of_tiles" in a:
            target = limited(a["number_of_tiles"], 0, 1_000_000, "number_of_tiles")
        else:
            share = limited(a.get("land_percent", 100), 0, 100, "land_percent")
            divisor = self.count if expand and share < 100 else 1
            target = (n*n*share+50*divisor)//(100*divisor)
        left, top, right, bottom = (limited(a.get(edge+"_border", 0), 0, 100, edge+"_border")
                                    for edge in ("left", "top", "right", "bottom"))
        bounds = percent(n, left), percent(n, top), percent(n, 100-right), percent(n, 100-bottom)
        if bounds[0] >= bounds[2] or bounds[1] >= bounds[3]:
            raise ValueError("陆地区域边界相交")
        origin = None
        if "land_position" in a:
            origin = tuple(min(n-1, percent(n, limited(v, 0, 100, "land_position")))
                           for v in a["land_position"])
        base = limited(a.get("base_size", 3), 0, n//2, "base_size")
        gap = limited(a.get("other_zone_avoidance_distance", 0), 0, n, "other_zone_avoidance_distance")
        limited(a.get("generate_mode", 0), 0, 1, "generate_mode")
        limited(a.get("min_placement_distance", 0), 0, n, "min_placement_distance")
        limited(a.get("clumping_factor", 8), 0, 100, "clumping_factor")
        limited(a.get("border_fuzziness", 20), -(2**31), 100, "border_fuzziness")
        limited(a.get("land_conformity", 0), -(2**31), 100, "land_conformity")
        level = limited(a.get("base_elevation", 0), 0, 16, "base_elevation")
        ground = terrain(a.get("terrain_type", 0))
        if terrain_symbol(ground) != ".":
            level = 0
        if "base_elevation" in a:
            self.issues.add("review", "rms_land_height",
                            "水域分区按零高程。填隙、坡地和相邻高差仍需实机核对", block.where)
        if "land_conformity" in a or bounds != (0, 0, n, n):
            self.issues.add("review", "rms_border",
                            "按分区半径和越界距离约束扩张，斜向填隙与边缘仍需核对", block.where)
        if not expand and "assign_to_player" in a:
            seat = limited(a["assign_to_player"], 1, 8, "assign_to_player")
            if seat > self.count:
                if self.program.placement != "direct_placement" or "land_id" in a:
                    raise ValueError(f"玩家分区引用了未启用的席位 {seat}")
                # The two- and three-seat direct-placement exports differ
                # exactly by this land. In particular, it is not a Gaia land.
                self.issues.add("review", "rms_inactive_land",
                                f"未启用席位 {seat}，按直接放置对照跳过该分区，未生成中立区域", block.where)
                return
        for owner in range(1, self.count+1) if expand else [a.get("assign_to_player")]:
            zone = a.get("zone", owner-10 if expand else -10)
            tag = (zone+10) % 256
            if a.get("set_zone_by_team"):
                team = self.teams[owner-1]
                zone = team-9 if team else ("independent", owner)
                tag = team+1 if team else 256+owner
            if tag in (254, 255):
                raise ValueError(f"分区编号 {zone} 与保留标记冲突")
            yield Region(a, origin, bounds, owner, zone, tag, target, ground, level,
                         base, gap, block.where)

    def origins(self, areas):
        layout(areas, self.teams, self.size, self.program, self.land_rng, self.charge, self.team_positions)

    def land_pass(self, blocks, source):
        areas = [a for b in blocks if b.name in ("create_land", "create_player_lands")
                 for a in self._areas(b)]
        seen = set()
        for a in areas:
            self.at = a.where
            if a.owner is not None:
                if a.owner in seen:
                    raise ValueError(f"玩家 {a.owner} 的分区重复")
                seen.add(a.owner)
        self.land_rng = MapRandom(self.seed, self.program.parse_draws)
        self.origins(areas)
        source["landStartDraws"] = self.land_rng.draws
        for a in areas:
            self.at = a.where
            x, y = a.origin
            left, top, right, bottom = a.bounds
            if not (left <= x < right and top <= y < bottom):
                raise ValueError("陆地中心越界，未改放到地图中央")
            if a.owner is not None:
                if any(math.dist(a.origin, p) < max(4, a.avoid) for p in self.homes.values()):
                    raise ValueError("玩家分区重叠")
                self.homes[a.owner] = a.origin
            if "land_id" in a.attrs:
                tag = a.attrs["land_id"]
                if tag in self.land_ids:
                    raise ValueError("重复 land_id")
                self.land_ids[tag] = a.origin
                self.land_context[tag] = a.owner or 0
            self.lands.append(Land(a.origin, a.zone, a.owner))

        source["landBoundaryVersion"] = 2
        # A uniform sheet still consumes draws if a later landscape
        # stage uses this stream. Keep the fast path for simple layouts.
        subsequent = {"elevation_generation", "cliff_generation", "terrain_generation"}
        if (any(a.terrain != self.program.base or a.elevation for a in areas)
                or areas and subsequent.intersection(self.program.sections)):
            self.at = "land_generation"
            Expansion(self.tiles, self.levels, self.land_rng, self.charge).run(areas, self.program.behavior_version)
            filled = fill_gaps(self.tiles, (), self.program.base, self.charge)
            source["baseFill"] = len(filled)
        else:
            source["flatLand"] = True

    def exclude(self, seeds, distance):
        """Union of squares around seeds. Bound work by newly visited cells."""
        result = set(seeds)
        frontier = result
        self.charge(len(result))
        for _ in range(distance):
            if not frontier:
                break
            self.charge(9*len(frontier))
            ring = {(a, b) for x, y in frontier for a in range(max(0, x-1), min(self.size, x+2))
                    for b in range(max(0, y-1), min(self.size, y+2))} - result
            result.update(ring)
            frontier = ring
        return result

    def cliffs(self):
        a, n = self.program.cliffs, self.size
        self.at = self.program.cliff_origin or "cliff_generation"
        start = limited(a.get("min_number_of_cliffs", 3), 0, 256, "min_number_of_cliffs")
        stop = limited(a.get("max_number_of_cliffs", 9), start, 256, "max_number_of_cliffs")
        low = limited(a.get("min_length_of_cliff", 5), 0, 160, "min_length_of_cliff")
        high = limited(a.get("max_length_of_cliff", 9), low, 160, "max_length_of_cliff")
        turn = limited(a.get("cliff_curliness", 36), 0, 100, "cliff_curliness")
        gap = limited(a.get("min_distance_cliffs", 2), 0, n, "min_distance_cliffs")
        coast = limited(a.get("min_terrain_distance", 2), 0, n, "min_terrain_distance")
        self.issues.add("review", "rms_cliffs",
                        "按等高分区生成悬崖中心线。转角、岸边和实际碰撞宽度未完整标定", self.at)
        return ridges(self, (start, stop), (low, high), turn, gap, coast)

    def patches(self, block, hills=None):
        a, target, n = block.attributes, block.number, self.size
        self.at = block.where
        if "base_terrain" in a:
            terrain(a["base_terrain"])
        name = "number_of_clumps"
        raw = limited(a.get(name, 1), 0, 1_000_000 if hills else 4096, name)
        count = min(raw, 999)
        if raw != count:
            self.issues.add("review", "rms_elevation_limit" if hills else "rms_terrain_limit",
                            "中心数超过 999，先限为 999 再按设置缩放", block.where)
        if a.get("set_scale_by_groups"):
            count = count*n*n//10000
        quota = self.quota(a, n, hills=hills is not None)
        if hills is not None:
            limited(target, 1, 16, "create_elevation")
            spacing = limited(a.get("spacing", 1), 0, min(n, 255), "spacing")
            if "clumping_factor" in a or "set_avoid_player_start_areas" in a:
                self.issues.add("review", "rms_elevation_defaults",
                                "高程块仍按固定聚拢系数与出生点避让，未核验地形块参数在高程中的效果", block.where)
            return [hills.layer(a.get("base_terrain", 0), level, quota, count, spacing,
                                a.get("enable_balanced_elevation", False)) for level in range(target)]
        terrain(target)
        if "beach_terrain" in a and a["beach_terrain"] not in BEACH:
            raise ValueError("beach_terrain 仅支持已识别的海滩地形编号")
        low, high = a.get("height_limits", (0, 255))
        if not 0 <= low <= high <= 255:
            raise ValueError("无效的 height_limits")
        mask = limited(a.get("terrain_mask", 0), 0, 2, "terrain_mask")
        gap = limited(a.get("spacing_to_other_terrain", 0), 0, 12, "spacing_to_other_terrain")
        limited(a.get("clumping_factor", 20), -100, 100, "clumping_factor")
        avoid = a.get("set_avoid_player_start_areas")
        avoid = 0 if avoid is None else 13 if avoid is True or avoid == 0 else avoid
        if mask:
            self.issues.add("review", "terrain_mask", "保留遮罩图层，按属性层判断通行，未混合原版纹理", block.where)
        report = paint(self, block, count, quota, gap, avoid, mask)
        if report["placed"] < quota:
            self.issues.add("review", "patch_shortfall",
                            f"地形目标 {quota} 格，扩张到 {report['placed']} 格，另填隙 {report['filled']} 格", block.where)
        return report

    def landscape(self, phases, source):
        sections = self.program.sections
        # Only the cleanup, not the ordinary land expansion, consumes
        # decoration draws here. Calibrated bases are listed explicitly.
        restored = source.get("baseFill", 0)
        if restored:
            if self.program.base not in DECORATIONS:
                self.issues.add("review", "rms_decoration",
                                "基底装饰的随机数消耗未经校准，按零估算。后续位置可能偏移")
            draws = restored*DECORATIONS.get(self.program.base, 0)
            self.charge(draws)
            for _ in range(draws):
                self.land_rng.raw()
        stages = source["landscape"] = dict(landDraws=self.land_rng.draws)
        if "elevation_generation" in sections:
            self.at = "elevation_generation"
            self.land_rng.raw()
            if self.program.balanced:
                self.issues.add("review", "balanced_hills",
                                "仅代码块内的 enable_balanced_elevation 改变山丘间距，段级标记未启用", self.at)
            hills = Elevations(self)
            layers = [layer for block in phases["create_elevation"] for layer in self.patches(block, hills)]
            if not layers:
                smooth(self.levels, self.charge)
            stages.update(layers=layers, elevationDraws=self.land_rng.draws)
        restore = {}
        if "cliff_generation" in sections:
            self.land_rng.raw()
            restore = self.cliffs()
            stages.update(cliffDraws=self.land_rng.draws, cliffs=len(self.cliff_paths),
                          cliffTiles=len(self.occupied))
        self.land_rng.raw()
        if phases["create_terrain"]:
            stages["patches"] = [self.patches(block) for block in phases["create_terrain"]]
        for (x, y), tile in restore.items():
            self.tiles[y][x] = tile
            self.masks.pop((x, y), None)
            self.beaches.pop((x, y), None)
        stages["terrainDraws"] = self.land_rng.draws

    def connect(self, block, centres, tiles, stats):
        a = block.attributes
        costs, paint, widths = {}, {}, {}
        replacement = None
        default = cost(a.get("default_terrain_cost", 1))
        width = a.get("default_terrain_size", (1, 0))
        for op, v in block.repeat:
            if op == "default_terrain_replacement":
                replacement = terrain(v[0])
                paint.clear()
                continue
            k = terrain(v[0])
            if op == "terrain_cost":
                costs[k] = cost(v[1])
            elif op == "replace_terrain":
                paint[k] = terrain(v[1])
            elif op == "terrain_size":
                widths[k] = v[1:]
        for base, variation in [width, *widths.values()]:
            limited(base, 0, 30, "terrain_size")
            limited(variation, 0, 12, "terrain_size")
        if not paint and replacement is None:
            raise ValueError("连接缺少 replace_terrain 或 default_terrain_replacement，未擅自铺路")
        if len(centres) < 2:
            self.issues.add("info", "rms_no_link", f"{block.name} 本组不足两个陆地中心", self.at)
        undo = {} if tiles is not self.tiles else None
        for start, goal in combinations(centres, 2):
            self.charge(128)  # Bound even failed and coincident pairs.
            try:
                path = route(tiles, self.occupied, start, goal, costs, default, self.charge)
            except NoRoute as exc:
                stats["failed"] += 1
                self.issues.add("block", "rms_no_route", str(exc), f"{self.at} · {start} → {goal}")
                continue
            stats["routed"] += 1
            paint_link(tiles, self.tiles, self.occupied, path, widths, width, paint, replacement,
                       self.land_rng, self.charge, undo, overlays=(self.masks, self.beaches))
        if undo:
            for (x, y), old in undo.items():
                tiles[y][x] = old

    def connections(self, source):
        blocks = [b for b in self.program.blocks if b.name.startswith("create_connect_")]
        if not blocks:
            return
        # Use the landscape stream, independent of the policy or match seed.
        self.land_rng.raw()
        groups = networks(blocks, self.lands, self.teams, self.issues, self.charge)
        tiles = self.tiles
        if not self.program.accumulate and (len(blocks) > 1 or blocks[0].name in (
                "create_connect_to_nonplayer_land", "create_connect_teams_lands")):
            # The output keeps all writes. The next command starts on a
            # scratch grid with the final paint on each touched cell undone.
            self.charge(self.size**2)
            tiles = [row[:] for row in self.tiles]
        stats = source["connections"] = dict(groups=0, routed=0, failed=0)
        for block, centres in groups:
            self.at = block.where
            stats["groups"] += 1
            self.connect(block, centres, tiles, stats)
        source["landscape"]["connectionDraws"] = self.land_rng.draws

    def coastline(self, source, phase):
        self.at = phase
        result = shore(self.tiles, self.occupied, self.beaches, self.masks, self.charge,
                       natural=phase == "terrain_generation")
        if result is not None:
            if "shore" not in source:
                source["shore"] = {}
                self.issues.add("review", "rms_shore",
                                "按 WATER 和 SHALLOW 的八邻格生成海滩，估算横竖和斜向水隙。"
                                "复杂交界、冰岸及自定义通行仍未标定")
            source["shore"][phase] = result

    def check_capacity(self, oid, extra):
        trees = self.tree_count + (extra if SOURCE_IDS.get(oid) == "forest" else 0)
        error = capacity_error(len(self.objects) + extra, trees, small_forest=self.dense)
        if error:
            raise ValueError(error)

    def place(self, oid, owner, pos, cells):
        self.check_capacity(oid, 1)
        self.occupied.update(cells)
        if SOURCE_IDS.get(oid) == "forest":
            self.tree_count += 1
            self.forest.update(cells)
        self.objects.append(dict(id=oid, owner=owner, pos=list(pos), ref=len(self.objects)+1))

    def populate_forest(self):
        # A terrain tree is made exactly once, after connection replacement.
        for y, row in enumerate(self.tiles):
            for x, kind in enumerate(row):
                if kind in FORESTS and (x, y) in self.occupied:
                    self.issues.add("review", "rms_cliff_forest",
                                    "悬崖格保留底层森林地形，不叠放可采集树", [x, y])
                    continue
                if kind in FORESTS:
                    if kind != 10:
                        self.issues.add("review", f"tree_{kind}", f"森林地形 {kind} 按通用阻挡树近似", [x, y])
                    self.place(349, 0, (x+.5, y+.5), [(x, y)])

    def group_tiles(self, centre, radius, reserved, *, tight, square):
        """Yield a centre, then candidate cells. Only successful tight members grow the group."""
        yield centre
        # A singleton stops after the first yield and consumes no extra randomness.
        self.charge((radius*2+1)**2)
        cx, cy = centre
        if square:
            rest = [(x, y) for y in range(max(0, cy-radius), min(self.size, cy+radius+1))
                    for x in range(max(0, cx-radius), min(self.size, cx+radius+1))
                    if (x, y) != centre]
        else:
            # Preserve the bounded search used for an unspecified tight radius.
            rest = [p for p in around(cx, cy, radius, self.size) if p != centre]
        self.rng.shuffle(rest)
        if not tight:
            yield from rest
            return
        # Use seeded ranks for ties. Never jump an intervening tree or water tile.
        ranks = {p: i for i, p in enumerate(rest)}
        queue = []

        def expand(x, y):
            for j in range(y-1, y+2):
                for i in range(x-1, x+2):
                    rank = ranks.pop((i, j), None)
                    if rank is not None:
                        heapq.heappush(queue, ((i-cx)**2+(j-cy)**2, rank, (i, j)))

        expand(cx, cy)
        while queue:
            _, _, point = heapq.heappop(queue)
            yield point
            if point in reserved:
                expand(*point)

    def _enclosure(self, block, radius):
        """Preview a square ring. Only for the distance band [r, r+1]."""
        attrs = block.attributes
        # Four open corners. The four central cells on each side belong
        # to one gate, with a centre on a tile edge along the long axis.
        self.check_capacity(117, 4 * (2*radius-4) * len(self.homes))
        self.charge(4 * (2*radius-1) * len(self.homes))

        def line(x, y):
            for side in (-radius, radius):
                for step in range(1-radius, radius):
                    if not -2 <= step < 2:
                        yield 117, (x + side + .5, y + step + .5)
                        yield 117, (x + step + .5, y + side + .5)
                yield 64, (x, y + side + .5)
                yield 88, (x + side + .5, y)

        for owner, centre in self.homes.items():
            self.areas.selection(block, owner, 1)
            for oid, pos in line(*centre):
                cells = Grid.footprint(pos, GATE_FORMS.get(oid, (1, 1)))
                for x, y in cells:
                    if not (0 <= x < self.size and 0 <= y < self.size):
                        raise ValueError(f"玩家 {owner} 的围墙或城门越界 ({x}, {y})，未缩小或平移")
                    if ((x, y) in self.occupied or (x, y) in self.exclusions
                            or terrain_symbol(self.tiles[y][x]) != "."):
                        raise ValueError(f"玩家 {owner} 的围墙或城门在 ({x}, {y}) 受阻，未截断或覆盖")
                self.place(oid, owner, pos, cells)
                if "actor_area" in attrs:
                    for x, y in cells:
                        self.areas.paint(attrs["actor_area"], attrs.get("actor_area_radius", 1), x, y, owner)
        self.wall_preview = True
        self.issues.add("block", "rms_wall_line",
                        "围墙按方形近似，含四个门位。城门通行和投放区未核验，仅供预览", block.where)

    def actors(self, block):
        oid, a, n = block.number, block.attributes, self.size
        name = "villager" if oid == 293 else self.catalog.objects.get(oid)
        spec = self.profile.rules.types.get(name)
        neutral = oid in SOURCE_IDS or oid in ANIMALS or oid == 285 or oid in DECORATION
        if not neutral and spec is None:
            raise ValueError(f"未识别对象编号 {oid}")
        lot = bool(a.get("set_gaia_object_only") and oid in NEUTRAL_LOTS and spec and spec.footprint)
        if a.get("set_gaia_object_only") and not (neutral or lot):
            raise ValueError(f"未支持 Gaia 单位 {oid}")
        if "terrain_to_place_on" in a:
            terrain(a["terrain_to_place_on"])
        if a.get("set_place_for_every_player"):
            if "place_on_specific_land_id" in a:
                raise ValueError("对象具有互相冲突的玩家与分区目标")
            origins = list(self.homes.items())
        elif "place_on_specific_land_id" in a:
            target = a["place_on_specific_land_id"]
            if target not in self.land_ids:
                raise ValueError(f"未定义分区 {target}")
            origins = [(0, self.land_ids[target])]
        else:
            origins = [(0, None)]
        if not (neutral or lot) and origins[0][0] == 0:
            raise ValueError(f"对象 {oid} 未指定所属玩家")
        if oid in HERDS and origins[0][0] and not a.get("set_gaia_object_only"):
            self.issues.add("review", "herd_owner", "家畜按原玩家放置，运行时按附近单位重新认领", block.where)
        default = 1
        if oid == 83 and a.get("set_place_for_every_player") and "number_of_objects" not in a:
            # Only an explicit villager instruction may use this special start count.
            # Civilization selection occurs later and may NOT mutate a stored map.
            default = 3
            self.issues.add("review", "villager_default",
                            "脚本请求初始村民且未给数量，按常规每席 3 人生成。特殊文明额外人数尚未校准", block.where)
        number = limited(a.get("number_of_objects", default), 0, MAX_ENTITIES, "number_of_objects")
        grouped = bool(a.keys() & {"number_of_groups", "group_placement_radius",
                                   "set_loose_grouping", "set_tight_grouping"})
        groups = limited(a.get("number_of_groups", 1), 0, MAX_ENTITIES, "number_of_groups")
        # Without grouping every individual is constrained and scattered separately.
        if not grouped:
            groups, number = number, 1
        if groups and a.get("set_scaling_to_map_size"):
            groups = max(1, groups*n*n//10000)
        if a.get("set_scaling_to_player_number"):
            groups *= self.count
        if not number or not groups:
            return
        self.check_capacity(oid, number*groups*len(origins))
        tight = a.get("set_tight_grouping", False)
        if tight and a.get("set_loose_grouping"):
            raise ValueError("对象分组模式相互冲突")
        loose = grouped and not tight
        order = self.placement
        if a.get("find_closest") and not origins[0][1]:
            raise ValueError("find_closest 需要玩家出生点或指定分区")
        radius = limited(a.get("group_placement_radius", 3 if order else max(3, math.ceil(math.sqrt(number)))), 0, n,
                         "group_placement_radius")
        margin = limited(a.get("min_distance_to_map_edge", 0), 0, n//2, "min_distance_to_map_edge")
        low = limited(a.get("min_distance_to_players", 0), 0, 2*n, "min_distance_to_players")
        high = limited(a.get("max_distance_to_players", 0 if oid == 109 and not a.get("find_closest") else 2*n),
                       low, 2*n, "max_distance_to_players")
        if oid == 117:
            supported = {"set_place_for_every_player", "min_distance_to_players", "max_distance_to_players",
                         "number_of_objects", "actor_area", "actor_area_radius"}
            if (a.get("set_place_for_every_player") and "max_distance_to_players" in a and not block.repeat
                    and a.keys() <= supported and groups == 1 and 4 <= low and high == low + 1
                    and name == "wall" and spec.dimensions == (1, 1)):
                return self._enclosure(block, low)
            self.issues.add("block", "rms_wall_line",
                            "此石墙指令只绘出锚点，尚未还原围墙和连接段，不能用于对局", block.where)
        gap = limited(a.get("min_distance_group_placement", 0), 0, 2*n, "min_distance_group_placement")
        temporary = limited(a.get("temp_min_distance_group_placement", 0), 0, 2*n,
                            "temp_min_distance_group_placement")
        # The measured placement pass removes the whole closed square.
        # Keep the independent layout's historical minimum for other maps.
        if order and temporary:
            temporary += 1
        avoid = limited(a.get("avoid_forest_zone", 0), 0, n, "avoid_forest_zone")
        forest_zone = self.exclude(self.forest, avoid) if avoid else set()
        medium = (SOURCES[SOURCE_IDS[oid]][1] if oid in SOURCE_IDS else
                  spec.medium if spec is not None else "land")
        passable = (".", "=") if medium == "land" else ("~", "=")
        dims = spec.dimensions if spec and spec.footprint and not neutral else (1, 1)
        if tight and dims != (1, 1):
            raise ValueError(f"紧密组不支持多格对象 {oid}")
        # In the measured editor exports, these resources don't exist
        # when requested as player possessions. Do not silently give them
        # to Gaia. A later region lookup must still see the last land frame.
        if origins[0][0] and neutral and oid not in HERDS and not a.get("set_gaia_object_only"):
            if oid in (48, 59, 65, 66, 102, 285, 349):
                self.issues.add("review", f"player_resource_{oid}",
                                f"对象 {oid} 不能归玩家，按编辑器对照未投放。若需中立资源，请指定 set_gaia_object_only",
                                block.where)
                for owner, origin in origins:
                    self.areas.selection(block, owner, number)
                    if order:
                        # The location order is drawn even when no object of
                        # this type can belong to the requested player.
                        next(order.frame(self, block, owner, origin, margin, high), None)
                return
            self.issues.add("review", f"neutral_owner_{oid}",
                            f"对象 {oid} 按玩家分区作中立投放，未确认原版归属", block.where)

        def valid(x, y, *, member=False, inside=False):
            # Only the anchor of a tight group has map edge and forest clearance.
            # Every tile still has to be free, in bounds and on the right terrain.
            edge = 0 if member else margin
            if not (edge <= x < n-edge and edge <= y < n-edge):
                return False
            if not inside and permits is not None and not permits(x, y, member):
                return False
            tile = self.tiles[y][x]
            if "terrain_to_place_on" in a and tile != a["terrain_to_place_on"]:
                return False
            return ((x, y) not in self.occupied and (member or (x, y) not in forest_zone)
                    and terrain_symbol(tile) in passable)

        def footprint(p, reserved):
            x, y = p
            pos = (x+(dims[0]%2)*.5, y+(dims[1]%2)*.5)
            cells = Grid.footprint(pos, dims)
            member = tight and bool(reserved)
            if not all((i, j) not in reserved and valid(i, j, member=member, inside=bool(order) and (i, j) != p)
                       for i, j in cells):
                return None
            if dims != (1, 1) and any(terrain_symbol(self.tiles[j][i]) == "=" for i, j in cells):
                return None
            return pos, cells

        override = a.get("override_actor_radius_if_required")
        if override:
            self.issues.add("review", "rms_area_override",
                            "仅支持在原投放区内完成摆放。需要放宽半径时停止，不向区外补放", block.where)
        anchors = []
        for owner, origin in origins:
            frame = owner or self.land_context.get(a.get("place_on_specific_land_id"))
            area = a.get("actor_area_to_place_in")
            if (frame is None and oid == 66 and area is not None and not block.repeat
                    and a.keys() <= {"number_of_objects", "actor_area_to_place_in"}
                    and self.areas.outside_inherited_land(area)):
                # Four editor exports omit the entire gold placement here.
                # Keep unknown zones and more complex combinations blocked.
                self.issues.add("review", "rms_empty_area",
                                f"投放区 {area} 未覆盖沿用的分区 {self.areas.context}，"
                                f"按编辑器对照未投放 {groups*number} 个金矿，未改用全图", block.where)
                continue
            permits = self.areas.selection(block, frame, number)
            destinations = [origin] if origin else self.homes.values()

            def in_band(x, y):
                if not destinations:  # global geometry with no player-distance constraint
                    return True
                distance = min(max(abs(x-i), abs(y-j)) for i, j in destinations)
                return low <= distance <= high

            removed = set()
            if order:
                points = order.frame(self, block, frame, origin, margin, high)
                choices = [p for p in points if valid(*p) and p not in self.exclusions and in_band(*p)]
                if not a.get("find_closest"):
                    choices.reverse()
                if oid in (83, 448):
                    order.skip(2)
            else:
                # A finite per-origin band is contained in its clipped square.
                if origin:
                    x0, y0 = origin
                    xs = range(max(0, x0-high), min(n, x0+high+1))
                    ys = range(max(0, y0-high), min(n, y0+high+1))
                else:
                    xs = ys = range(n)
                self.charge(len(xs)*len(ys))
                choices = [(x, y) for y in ys for x in xs
                           if valid(x, y) and (x, y) not in self.exclusions and in_band(x, y)]
                self.rng.shuffle(choices)
            centres = len(choices)
            candidates = choices.copy() if groups > 1 and (temporary or gap) else ()
            if a.get("find_closest"):
                # Ties retain seeded order. The ordinary distance bands are square.
                self.charge(len(choices)*max(1, len(choices).bit_length()))
                choices.sort(key=lambda p: math.dist(p, origin), reverse=True)
            elif (not order and not anchors and tight and _space_groups(choices, max(temporary, gap), groups, self.charge)):
                self.issues.add("review", "rms_group_search",
                                f"对象 {oid} 的顺序选点无法满足组距，先搜索 {groups} 个相容中心，再核验所有成员",
                                self.at)
            for group_index in range(groups):
                tried = best = 0
                while choices:
                    self.charge(1+(len(anchors) if temporary else 0))
                    candidate = choices.pop()
                    if candidate in removed or candidate in self.exclusions or not valid(*candidate):
                        continue
                    if temporary and any(max(abs(candidate[0]-x), abs(candidate[1]-y)) < temporary
                                         for x, y in anchors):
                        continue
                    if not footprint(candidate, set()):
                        continue
                    # Reserve a complete group first. A failed attempt must never
                    # leave a partial group behind or top it up somewhere else.
                    tried += 1
                    reserved, planned = set(), []
                    if order:
                        nearby = order.members(candidate, radius, number, n, margin, tight, reserved, removed, footprint)
                    else:
                        nearby = self.group_tiles(candidate, radius, reserved, tight=tight,
                                                  square=loose or "group_placement_radius" in a)
                    for p in nearby:
                        if loose and (not in_band(*p) or p in self.exclusions):
                            continue
                        placed = footprint(p, reserved)
                        if placed:
                            planned.append(placed)
                            reserved.update(placed[1])
                        if len(planned) == number and not (order and tight):
                            break
                    if len(planned) == number:
                        break
                    best = max(best, len(planned))
                else:
                    self.failure, note = _placement_limit(
                        oid, owner, origin, self.homes.values(), n, group_index+1, groups, number,
                        centres, candidates, low, high, temporary, gap, tried, best, self.at)
                    if override:
                        self.issues.add("block", "rms_area_expansion",
                                        "原投放区内未能完成摆放，尚不支持扩大 actor_area 半径", block.where)
                    raise ValueError(
                        f"找不到对象 {oid} 的合法位置。第 {group_index+1}/{groups} 组，"
                        f"可试中心 {tried} 个，最多放下 {best}/{number} 个。"
                        f"距分区至少 {low} 格，临时组距 {temporary} 格。{note}。未向其他位置补放")
                if order and oid in (83, 448):
                    order.skip(3)
                anchors.append(candidate)
                if gap:
                    self.exclusions.update(self.exclude([candidate], gap-1))
                # A Gaia building uses its full footprint above but never a player seat.
                player = 0 if a.get("set_gaia_object_only") or (neutral and oid not in HERDS) else owner
                for placed in planned:
                    self.place(oid, player, *placed)
                    if "actor_area" in a:
                        x, y = map(math.floor, placed[0])
                        self.areas.paint(a["actor_area"], a.get("actor_area_radius", 1), x, y, self.areas.context)

    def build(self, source, *, editor_order=False):
        phases = defaultdict(list)
        for block in self.program.blocks:
            phases[block.name].append(block)
        self.land_pass(self.program.blocks, source)
        if len(self.homes) != self.count:
            # An explicit neutral land experiment may describe a complete
            # geometry without any player homes. Reject partial assignments
            # and rules requiring homes rather than silently dropping them.
            requires_homes = {"set_place_for_every_player", "min_distance_to_players",
                              "max_distance_to_players", "set_avoid_player_start_areas"}
            if (self.homes or not phases["create_land"] or any(
                    b.name in ("create_connect_teams_lands", "create_connect_all_players_land",
                               "create_connect_to_nonplayer_land")
                    or requires_homes.intersection(b.attributes)
                    for b in self.program.blocks)):
                raise ValueError("缺少玩家分区，未自动生成出生点")
            self.issues.add("block", "geometry_only",
                            "脚本只定义全图布局，缺少玩家分区。可预览和比较，不能开局")
            source["geometryOnly"] = True
        self.landscape(phases, source)
        self.coastline(source, "terrain_generation")
        self.connections(source)
        if "connections" in source:
            self.coastline(source, "connection_generation")
        # Determine the allowance from actual terrain after replacements, never
        # from a request to scatter a large number of explicit tree objects.
        count = sum(tile in FORESTS for row in self.tiles for tile in row)
        self.dense = dense_terrain(count, self.count, self.size)
        if self.dense:
            source["terrainTrees"] = count
        first_tree = len(self.objects) + 1
        self.populate_forest()
        last_tree = len(self.objects)
        # Standalone declarations exist before object placement regardless
        # of their order among create_object instructions.
        for x, y, area, radius, location in self.program.actor_areas:
            self.at = location
            self.areas.paint(area, radius, x, y)
        self.placement = begin_placement(self, source, phases["create_object"])
        for b in phases["create_object"]:
            self.at = b.where
            self.actors(b)
        if self.placement:
            self.placement.info["endDraws"] = self.land_rng.draws
        players = [dict(id=i, team=t, age=1, cap=200, civ="", stock=list(self.profile.options["stock"]),
                        diplomacy=[0 if i == j or (t and t == other) else 3
                                   for j, other in enumerate(self.teams, 1)])
                   for i, t in enumerate(self.teams, 1)]
        tiles = [(terrain, z) for row, heights in zip(self.tiles, self.levels) for terrain, z in zip(row, heights)]
        if self.wall_preview:
            source["wallEnclosurePreview"] = 1
        doc = project(dict(source=source, width=self.size, height=self.size, tiles=tiles,
                           players=players, objects=self.objects), self.profile)
        if editor_order:
            # Keep the raw draw order, all reference numbers and the marker
            # lists intact. Only reset() sees the new registration sequence.
            # Explicit tree objects remain in the scripted phase.
            rank = {"o"+str(o["ref"]): (o["owner"], first_tree <= o["ref"] <= last_tree)
                    for o in self.objects}
            for field in ("units", "nodes"):
                doc["scenario"][field].sort(key=lambda row: rank[row["label"]])
        if self.cliff_paths:
            # These are simulator-generated obstacles. They have no DE object
            # instance IDs, so keep the segments separately from source objects.
            doc["cliffPaths"] = [[list(p) for p in path] for path in self.cliff_paths]
            layout = doc["scenario"]["map"]
            rows = [list(r) for r in layout["rows"]]
            for path in self.cliff_paths:
                for x, y in path:
                    rows[y][x] = "#"
            layout["rows"] = ["".join(r) for r in rows]
        if self.masks:
            doc["terrainMasks"] = [[x, y, *m] for (x, y), m in sorted(self.masks.items())]
        for i in self.homes:
            if not any(u["owner"] == i and u["kind"] == self.profile.options["worker"]
                       for u in doc["scenario"]["units"]):
                self.issues.add("review", "no_workers", "脚本未放置开局村民，保留原脚本，请观察城镇中心生产", i)
        return doc


def generate(name, data, profile, *, seed=771, players=2, size=120, dependencies=None, teams=None,
             team_positions=True, editor_order=False):
    """Parse, generate, then project. Report the three outcomes independently."""
    limited(players, 2, 8, "players")
    teams = roster(teams, players)
    if type(editor_order) is not bool:
        raise ValueError("编辑器登记顺序选项无效")
    if type(team_positions) is not bool:
        raise ValueError("固定队伍位置选项无效")
    limited(size, 40, 480, "size")
    limited(seed, -(2**31), 2**31-1, "seed")
    issues = Issues()
    reader = Reader(name, data, dependencies or {}, seed & 0xffffffff, players, size, issues)
    source = dict(format="rms", version=VERSION, sha256=sha256(data).hexdigest(),
                  seed=seed, size=size, players=players, teams=teams, deSeedParity="not_verified",
                  parsed=False, generated=False)
    try:
        program = reader.parse()
    except ValueError as exc:
        issues.add("block", "rms_syntax", str(exc))
        program = reader.program
    source.update(sections=program.sections, statements=program.statements, blocks=len(program.blocks),
                  dependencies=program.dependencies, branches=program.branches)
    source["behaviorVersion"] = program.behavior_version or 0
    source["parseDraws"] = program.parse_draws
    source["teamPositions"] = team_positions
    if program.circle is not None:
        source["circleRadius"] = list(program.circle)
        issues.add("review", "rms_ring", "按百分比半径和格数偏移生成环形分区，尚未用相同设置的原版存档核验")
    if any(b.name.startswith("create_connect_") for b in program.blocks):
        source.update(connectionVersion=3, accumulateConnections=program.accumulate)
        mode = "叠加先前指令结果" if program.accumulate else "向后续指令撤销每格最近一次涂色"
        issues.add("review", "rms_connections",
                   f"连接 v3 · {mode}。按地形序列逐边估计宽度，地形着色不保证单位能通行")
    if any(b.name in ("create_land", "create_player_lands")
           and ("number_of_tiles" in b.attributes or "land_percent" in b.attributes)
           for b in program.blocks):
        issues.add("review", "rms_land",
                   "按每区初始方框计算扩张目标" if program.behavior_version
                   else "按旧版分区编号累计初始方框面积，未声明面积时按全图目标扩张")
    if program.expressions or program.decimals:
        source["expressions"] = program.expressions
        note = f"从左到右计算了 {program.expressions} 个算式" if program.expressions else "使用了小数"
        issues.add("review", "rms_math", note + "，常量保留小数。浮点精度与原版尚未校准")
    if program.actor_areas or program.area_rules:
        source["actorAreas"] = dict(static=len(program.actor_areas), attributes=program.area_rules)
        issues.add("review", "rms_actor_areas",
                   "按格心方形近似投放区，同分区同号沿用首次半径。避让取各席并集，紧密组仅中心避让。仅实测平地子集使用叠加权重，其他情况下按独立顺序投放")
    if program.map_id is not None:
        source["mapId"] = program.map_id
    if program.color_correction is not None:
        source["colorCorrection"] = program.color_correction.upper()
    if program.waves is not None:
        source["waves"] = bool(program.waves)
    for unused in sorted(reader.sources.keys()-program.dependencies.keys()-{reader.name}):
        issues.add("info", "unused", "本次未用到该依赖", unused)
    source["parsed"] = not any(i["level"] == "block" for i in issues.output())
    # Check known object IDs even when another directive blocked the script.
    catalog, _ = converted.script_catalog(profile)
    inventory = None
    for b in program.blocks:
        if (b.name == "create_object" and b.number not in {None, 285, 293}
                and b.number not in SOURCE_IDS and b.number not in ANIMALS and b.number not in DECORATION
                and catalog.objects.get(b.number) not in profile.rules.types):
            # Aliases come from the script, never from the validated catalog.
            # A name that sounds like an animal cannot override the numeric ID.
            if inventory is None:
                inventory = converted.load_index(profile)["units"] if getattr(catalog, "digest", None) else {}
            row = inventory.get(str(b.number), {})
            title = row.get("name_zh") or row.get("name")
            detail = f"（脚本名称 {b.symbol.upper()}）" if b.symbol else ""
            detail += f"。转换档登记为「{title}」，当前规则不支持" if title else "。本机无可用映射"
            issues.add("block", f"object_{b.number}", f"无法映射 RMS 对象 {b.number}{detail}", b.where)
    if editor_order:
        source["registrationOrder"] = "editor.v1"
        issues.add("review", "rms_registration", "按席位登记对象，地形树排在同席脚本对象之后。"
                   "来自编辑器样本，未验证原局顺序，可能改变资源编号和 AI 决策")
    positions = "开启" if team_positions else "关闭"
    issues.add("review", "rms_algorithm", f"固定队伍位置已{positions}。后续地形、连接和物体使用近似算法，"
               "未核验整图同种子一致性")
    issues.add("review", "rms_settings", "按所选队伍、黑暗时代、200 人口及转换档初始库存开局，须手动指定文明")
    if not any(i["level"] == "block" for i in issues.output()):
        builder = None
        try:
            builder = Builder(program, size, players, seed, profile, issues, teams, team_positions=team_positions)
            doc = builder.build(source, editor_order=editor_order)
            if doc["markers"].get("neutralBuildings"):
                source["neutralBuildingPreview"] = 1
            if not any(i["level"] == "block" for i in (*issues.output(), *doc["issues"])):
                create(doc, profile, seed=0, duration=1)
            source["generated"] = True
            doc["issues"] = issues.output()+doc["issues"]
            return doc
        except ValueError as exc:
            if builder and builder.failure:
                source["placementFailure"] = builder.failure
            issues.add("block", "rms_generation", str(exc), builder.at if builder else None)
    # A diagnostic envelope can be selected to inspect errors. Never display
    # or launch a fabricated alternative when the actual layout was not built.
    cfg = dict(schema="sim.scenario.v1", map=dict(rows=["#"*size]*size, heights=[[0]*size]*size),
               slots=[], units=[], nodes=[])
    return assemble(profile, source, cfg, issues, markers=dict(animals=[], relics=[]))
