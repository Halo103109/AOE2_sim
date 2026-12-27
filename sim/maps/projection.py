"""Translate DE map data into an inert, auditable sim.scenario.v1 opening.

The source provenance and original objects live next to the scenario. Only
validated runtime fields ever enter World. Nothing here grants training status.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from hashlib import sha256
import json
import math

from .. import converted
from ..map import Grid, SYMBOL
from ..per.host_map import TYPE_TAGS
from ..per.host_scenario import civ_name
from .binary import dimensions, MAX_OBJECTS
from . import cliffs, health

SCHEMA = "sim.fixed-map.v1"
PROJECTION = 1
MAX_ENTITIES = 4096
# Only lots observed in the paired editor experiments. No ownership logic.
NEUTRAL_LOTS = {70: "房屋", 12: "兵营"}
GATE_FORMS = {64: (4, 1), 88: (1, 4)}
# Fixed trees are resource nodes, not mobile actors. A densely forested
# layout gets a separate allowance without increasing the non-tree limit.
MAX_WITH_TREES = 8192
# Small two-seat 1.59 exports and terrain-generated RMS forests can spend
# more of the budget on trees. Explicit RMS objects cannot opt in.
DENSE_TREE_LIMIT = 10240
DENSE_OTHER_LIMIT = 256
DENSE_SIDE = 128
WATER = {1, 15, 22, 23, 57, 58, 95, 96, 114, 116, 130}
FORD = {4, 26, 28, 54, 59, 90, 111, 115}
BEACH = {2, 37, 51, 52, 53, 91, 107, 108, 109}
ROCK = {47}
# Mod-defined terrain cannot be inferred safely from the id alone.
LAND = set(range(134)) - WATER - FORD - BEACH - ROCK - {68, *range(84, 88), *range(93, 100)}
# AoE2ScenarioParser 0.9.9 TerrainId.MODDABLE_* base families. Use only for
# editor files on explicit request. This does not load a mod's definitions.
BASE_TERRAIN = {84: ".", 85: ".", 86: ".", 87: ".", 93: "=", 94: "=", 97: "~", 98: "~", 99: "~"}
BASE_NAMES = {".": "草地", "=": "浅滩", "~": "水域"}
TREES = {284, 302, 348, 349, 350, 351, *range(399, 412), 413, 414, 768, 1051, 1052, 1053, 1054, 1063, 1144,
         1146, 1248, 1249, 1250, 1347, 1348, 1349, 1350, 1717, 1984, 2016, 2017, 2025,
         2027, 2028, 2567, 2570, 2580, 2583, 2599, 2731, 2732}
HERDS = {594: "sheep", 1060: "goat", 705: "cow", 1596: "cow", 1598: "cow", 1600: "cow",
         305: "llama", 1963: "llama", 833: "turkey", 1142: "buffalo", 1243: "goose", 1245: "pig"}
GAME = {48: "boar", 65: "deer", 1026: "ostrich", 1019: "zebra", 1239: "ibex", 1796: "gazelle", 2340: "mouflon",
        1301: "elephant", 1139: "rhino", 2100: "hare", 2737: "elk",
        2084: "wild_chicken", 2086: "wild_chicken", 2088: "wild_chicken"}
WILD = {96: "hawk", 126: "wolf", 89: "wolf", 486: "bear", 1031: "crocodile", 1029: "lion", 1137: "tiger",
        2089: "bear", 2090: "bear", 2091: "wolf", 1965: "arctic_wolf", 1958: "arctic_fox",
        884: "wild_camel", 1135: "komodo_dragon", 1056: "falcon", 835: "wild_horse",
        1241: "snow_leopard", 2026: "crane", 2490: "owl", 2593: "condor",
        2092: "wild_horse", 2093: "wild_horse", 2094: "wild_horse", 2095: "wild_horse"}
ANIMALS = HERDS | GAME | WILD
# Defaults apply only to resource objects without an amount, such as editor
# placements. Never override quantities measured in a recorded opening.
SOURCES = {
    "forest": ("wood", "land", 100), "gold_vein": ("gold", "land", 800),
    "stone_vein": ("stone", "land", 350), "berry": ("food", "land", 125),
    "deep_fish": ("food", "water", 225), "shore_fish": ("food", "water", 200),
    "herd": ("food", "land", 100), "hunt": ("food", "land", 140),
}
# Elk and wild chicken quantities measured in DE 188329, still estimates
# when an editor file does not include a quantity or specify a build.
SCENARIO_AMOUNTS = {48: 340, 705: 150, 1596: 150, 1598: 150, 1600: 150, 1301: 400, 1139: 400,
                    2737: 380, 2084: 75, 2086: 75, 2088: 75, 2340: None}
SOURCE_IDS = {66: "gold_vein", 102: "stone_vein", 59: "berry", 1059: "berry", 69: "shore_fish",
              **dict.fromkeys({53, 450, 455, 456, 457, 458}, "deep_fish"),
              **dict.fromkeys(TREES, "forest"), **dict.fromkeys(HERDS, "herd"), **dict.fromkeys(GAME, "hunt")}
# Composite town centers in recorded games also have these child objects.
TC_PARTS = {618, 619, 620, 890, 1649}
PLACEHOLDERS = {1543, 1544, 1545, 1546, 1547, 1900, 1902, 1905, 1912, 1921}
DECORATION = {649, 709, 711, 809, 859, 917, 1028, 1091,
              1305, 1330, 1358, 1359, 1360, 1362, 1364, 1365, 1366, 1909}


def canonical(data):
    return json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":")).encode("utf-8")


def key(data):
    return sha256(canonical(data)).hexdigest()


class Issues:
    """Count every occurrence, retaining locations for diagnostics without flooding Studio."""

    def __init__(self):
        self.rows = {}

    def add(self, severity, code, message, where=None):
        row = self.rows.setdefault((severity, code, message),
                                   dict(level=severity, code=code, message=message, count=0, examples=[]))
        row["count"] += 1
        if where is not None and len(row["examples"]) < 4:
            row["examples"].append(where)

    def output(self):
        return list(self.rows.values())


def exact_int(n, low, high, label):
    if type(n) not in (int, float) or not low <= n <= high or n != int(n):
        raise ValueError(f"{label}需要 {low} 至 {high} 的整数")
    return int(n)


def point(value, w, h):
    if not (isinstance(value, (list, tuple)) and len(value) == 2
            and all(type(x) in (int, float) and 0 <= x < stop for x, stop in zip(value, (w, h)))):
        raise ValueError("地图对象坐标无效")
    return list(value)


def terrain_symbol(k):
    if k in WATER:
        return "~"
    if k in FORD or k in BEACH:
        return "="
    if k in ROCK:
        return "#"
    if k in LAND:
        return "."
    return None


def _diplomacy(raw, issues):
    # DE scenario arrays are zero-based. Recording diplomacy includes Gaia.
    players = raw["players"]
    record = raw["source"]["format"] == "aoe2record"
    table = {}
    ids = {p["id"] for p in players}
    for row in players:
        alliances = {row["id"]}
        for other in ids - alliances:
            index = other if record else other - 1
            entries = row["diplomacy"]
            relation = entries[index] if index < len(entries) else None
            if relation == (2 if record else 0):
                alliances.add(other)
            elif relation != (4 if record else 3):
                issues.add("block", "diplomacy", "非敌对或非同盟关系无法表示", [row["id"], other])
        table[row["id"]] = frozenset(alliances)
    for owner, members in table.items():
        if any(table[k] != members for k in members):
            issues.add("block", "asymmetric_teams", "不支持单向同盟或不对称外交", owner)
    if len(set(table.values())) < 2:
        issues.add("block", "no_opponent", "完整对局需要两个敌对阵营")
    if raw["source"]["format"] == "rms":
        return {p["id"]: p["team"] for p in players}
    # The record header uses 1 for no team and n+1 for team n.
    # Preserve the original numbers when verified against the diplomacy table.
    if record and all(type(p.get("team")) is int and 1 <= p["team"] <= 33 for p in players):
        teams = {p["id"]: p["team"]-1 or None for p in players}
        for k, team in teams.items():
            same = {k} | {i for i, t in teams.items() if t and t == team}
            if same != table[k]:
                issues.add("block", "team_conflict", "队伍编号与开局外交不一致", k)
        return teams
    return {k: (min(group) if len(group) > 1 else None) for k, group in table.items()}


def _slots(raw, cat, profile, issues):
    players = raw["players"]
    if len(players) < 2 or len(players) > 8:
        issues.add("block", "seats", "导入开局需要 2 到 8 个活动席位")
    mapping = {row["id"]: i for i, row in enumerate(players, 1)}
    if len(mapping) != len(players):
        raise ValueError("地图席位编号重复")
    sides = _diplomacy(raw, issues)
    named = {cat.civilizations.get(civ_name(k)): k for k in profile.rules.civilizations}
    out = []
    for row in players:
        sid = mapping[row["id"]]
        value = row["civ"]
        civ = named.get(value) if type(value) is int else value
        if civ == "magyars":
            civ = "magyar"
        if civ not in profile.rules.civilizations:
            issues.add("review", "civilization", f"席位 {sid} 的文明 {value} 需手动指定", sid)
            civ = ""
        if row.get("restrictions"):
            issues.add("block", "restrictions", "场景包含自定义禁用单位、建筑或科技", sid)
        n = row["age"]
        if n not in (1, 2, 3, 4):
            issues.add("block", "age", f"不支持原始开局时代 {n}", sid)
        cap = row["cap"]
        if not isinstance(cap, int) or not 5 <= cap <= 500:
            issues.add("block", "cap", f"人口上限 {cap} 超出 Studio 范围", sid)
        stock = [exact_int(x, 0, 999999, "原始资源") for x in row["stock"]]
        out.append(dict(id=sid, team=sides[row["id"]], age=n, civ=civ, cap=cap, stock=stock))
    return mapping, out


def _project_object(obj, pos, owner, catalog, scenario, issues, annotations, caps):
    oid, where = obj["id"], [obj["ref"], *pos]
    unit = catalog.objects.get(oid)
    if oid in (293, 1875, 1876):
        unit = "villager"
    if oid in (1875, 1876):
        issues.add("review", f"villager_{oid}", f"村民 {oid} 按普通村民开局，派工由本局 AI 决定", where)
    tag = "o" + str(obj["ref"])
    if obj.get("garrison", -1) != -1:
        issues.add("block", "garrison", "开局驻军尚未还原", where)
    if obj.get("status", 2) != 2:
        # DE records also contain retired, zero-stock decorative objects.
        # Never apply this exception to a tree, a unit or an unknown ID.
        if (obj.get("status") == 7 and obj.get("classId") == 10 and owner == 0
                and oid in DECORATION and not obj.get("amount") and obj.get("resource") == -1):
            issues.add("info", f"decoration_state_{oid}", f"中立装饰 {oid} 状态 7，储量为零，仅记录来源", where)
            return
        issues.add("block", "object_state", f"对象 {oid} 不是已完成状态（{obj.get('status')}）", where)
    if owner == 0 and cliffs.known(obj):
        if obj.get("amount") or obj.get("resource") not in (None, -1):
            issues.add("block", f"cliff_stock_{oid}", f"悬崖对象 {oid} 意外带有资源，禁止省略", where)
            return
        issues.add("review", "cliffs", "保留悬崖占地与原始位置，未校准斜边碰撞", where)
        return "#"
    if oid == 285 and not owner:
        annotations["relics"].append(pos)
        issues.add("review", "relic", "已保留遗迹位置，当前规则未启用拾取与存放", where)
        return
    if oid in ANIMALS:
        annotations["animals"].append([ANIMALS[oid], pos, owner, oid, obj.get("amount")])
        if oid in WILD:
            issues.add("review", f"beast_{oid}", f"{ANIMALS[oid]} 仅保留出生点，不模拟攻击", where)
            return
        issues.add("review", "animal_food", "动物按原位置的食物源处理，未启用实机行为", where)
    source = SOURCE_IDS.get(oid)
    if oid in (302, 1053, 1054):
        issues.add("review", f"bush_{oid}", f"灌木 {oid} 的木材按树木阻挡处理，碰撞待核验", where)
    if source and (not owner or oid in HERDS):
        resource, medium, fallback = SOURCES[source]
        if "amount" in obj:
            amount = obj["amount"]
            # A zero is an observed state, never a missing default.
            if not amount:
                issues.add("info", "empty", f"对象 {oid} 初始储量为零，保留原始记录", where)
                return
            if obj.get("resource") not in (None, {"food": 0, "wood": 1, "stone": 2, "gold": 3}[resource],
                                           17 if resource == "food" else None):
                issues.add("block", "resource_id", f"资源类型与对象 {oid} 不符", where)
                return
        else:
            amount = SCENARIO_AMOUNTS.get(oid, fallback)
            if amount is None:
                issues.add("block", f"missing_amount_{oid}", f"猎物 {ANIMALS[oid]}（{oid}）缺少食物储量，保留位置，未估算", where)
                return
            issues.add("review", f"assume_{oid}", f"对象 {oid} 未给储量，使用待标定值 {amount}", where)
        if type(amount) not in (int, float) or not 1 <= amount <= 10**7 or amount != int(amount):
            issues.add("block", "resource_amount", f"对象 {oid} 的储量不能精确表示", where)
            return
        scenario["nodes"].append(dict(label=tag, kind=resource, source=source, amount=int(amount),
                                      pos=pos, medium=medium, blocks=source == "forest"))
        if source == "herd":
            # Bind the recorded seat by entity label, including Gaia. Two
            # animals may legitimately occupy the same initial coordinates.
            annotations.setdefault("herdOwners", {})[tag] = owner
            if owner:
                issues.add("review", "ownership", "家畜开局归属按原席位，后续认领和移动按模拟器规则", where)
        return
    if owner and unit in catalog.rules.types:
        spec = catalog.rules.types[unit]
        if spec.footprint:
            try:
                Grid.footprint(pos, spec.dimensions)
            except ValueError:
                issues.add("block", f"footprint_{oid}",
                           f"建筑 {oid}（{unit}）与占地网格未对齐，保留原坐标，未吸附或移动", where)
        actor = dict(label=tag, owner=owner, kind=unit, pos=pos)
        if "hp" in obj and oid not in (1875, 1876):
            hp = obj["hp"]
            if not 0 < hp <= 10**7:
                issues.add("block", f"health_{oid}", f"对象 {oid} 的原始生命值无法表示", where)
            elif unit in caps:
                limit = caps[unit]
                if hp > limit:
                    issues.add("block", f"health_{oid}", f"对象 {oid} 的录像生命 {hp:g} 超过修正上限 {limit:g}", where)
                else:
                    actor["hp"] = hp
                    issues.add("review", f"health_{oid}",
                               f"对象 {oid} 保留录像生命 {hp:g}，转换档基础值 {spec.hp:g}，本席上限 {limit:g}", where)
            elif hp < spec.hp:
                actor["hp"] = hp
                issues.add("review", f"health_{oid}", f"对象 {oid} 生命低于基础值，按原局当前生命开局", where)
            elif hp > spec.hp:
                # Do not silently make new civ or tech rules for one unit.
                issues.add("review", f"health_{oid}",
                           f"对象 {oid} 的录像生命 {hp:g} 高于转换档基础值 {spec.hp:g}，保留来源，运行上限按本机文明和科技",
                           where)
        scenario["units"].append(actor)
        return
    if oid in PLACEHOLDERS and not owner:
        if obj.get("amount"):
            issues.add("block", f"placeholder_{oid}", f"占位对象 {oid} 意外带有资源", where)
            return
        issues.add("info", f"placeholder_{oid}", f"地图生成占位对象 {oid} 只保留来源", where)
        return
    if oid in (332, 1872, 1873, 1874):
        # LARGE_TEMP_MAP_REVEAL (332) carries a non-economic counter
        # (type 12, value 1 in DE 188329). Do not turn it into food or LOS.
        if obj.get("amount") and obj.get("resource") != 12:
            issues.add("block", f"revealer_stock_{oid}", f"视野对象 {oid} 携带未知储量", where)
            return
        issues.add("review", f"revealer_{oid}", f"临时视野对象 {oid} 未启用，使用实际单位视野", where)
        return
    if oid == 2625:
        annotations["animals"].append(["whale", pos, owner, oid, obj.get("amount")])
        issues.add("block", "whale_2625", "鲸鱼 2625 的海上黄金采集尚未实现，已保留实例与原始储量", where)
        return
    if oid in (389, 396, 623):
        issues.add("review", f"rock_{oid}", f"岩石装饰 {oid} 不额外阻挡通路，碰撞待标定", where)
        return
    if oid in DECORATION:
        if obj.get("amount"):
            issues.add("block", f"decoration_{oid}", f"辅助对象 {oid} 意外带有资源，禁止省略", where)
            return
        issues.add("info", f"decoration_{oid}", f"辅助或装饰对象 {oid} 只保留来源", where)
        return
    issues.add("block", f"object_{oid}", f"无法映射对象 {oid}，未替换", where)


def _courtyard(raw, bases, issues):
    """Activate the approximation only when a recorded opening needs it.

    In quick starts, villagers and a herd animal can already stand under
    the roof. Part 618 is consistently at (+1,-1) from the centre. Its
    position is observed, whereas its 2x2 collision area is an estimate.
    """
    if (raw["source"]["format"] != "aoe2record" or not bases
            or sum(map(len, bases.values())) > MAX_ENTITIES):
        return False
    parts = {(o["owner"], *o["pos"]) for o in raw["objects"] if o["id"] == 618}
    centers = [(k, x, y) for k, points in bases.items() for x, y in points]
    if not all((k, x+1, y-1) in parts for k, x, y in centers):
        return False
    # Bounded lookup even for a file with many overlapping bases.
    lots = {(x+dx, y+dy) for _, x, y in centers for dx in range(-2, 2) for dy in range(-2, 2)}
    needed = False
    for obj in raw["objects"]:
        if obj["id"] not in (83, 293, 1875, 1876) and obj["id"] not in HERDS:
            continue
        tile = tuple(map(math.floor, obj["pos"]))
        if tile in lots:
            issues.add("review", "tc_courtyard",
                       "原位保留城镇中心下的单位和家畜。建筑占地 4×4，通行阻挡暂按 618 部件附近 2×2，未实机标定",
                       [obj["ref"], *obj["pos"]])
            needed = True
    return needed


def _editor_lots(catalog, actors, cells, ids, issues):
    """Report all incompatible terrain under placed buildings, not only the first spawn failure."""
    if len(actors) > MAX_ENTITIES:
        return  # capacity_error blocks these inputs
    for actor in actors:
        spec = catalog.rules.types[actor["kind"]]
        if not spec.footprint:
            continue
        try:
            tiles = Grid.footprint(actor["pos"], spec.dimensions)
        except ValueError:
            continue  # Already recorded by _project_object with raw coordinates.
        for x, y in tiles:
            if not (0 <= y < len(cells) and 0 <= x < len(cells[y])):
                issues.add("block", "lot_bounds", "原始建筑占地超出地图边界", [actor["label"], x, y])
                continue
            symbol = cells[y][x]
            k = ids[y][x]
            if symbol == "#" and terrain_symbol(k) is None:
                continue  # Unresolved terrain already blocks this preview.
            if symbol != SYMBOL[spec.medium]:
                seat = actor["owner"]
                issues.add("block", f"lot_terrain_{seat}_{k}",
                           f"席位 {seat} 的建筑 {actor['kind']} 占地包含不可建造的地形 {k}，未改位",
                           [actor["label"], x, y])


def inactive_wood(format_name, obj):
    """The recorded value survives in these non-active tree headers."""
    return (format_name == "aoe2record" and obj["id"] in TREES and not obj["owner"]
            and obj.get("status") == 7 and obj.get("classId") == 10 and obj.get("resource") == 1
            and obj.get("hp") == 0 and obj.get("group") == 0 and obj.get("garrison") == -1)


def _recorded_gates(raw, seats):
    """Match two recorded end objects to a single centre. Never infer collision."""
    if raw["source"]["format"] != "aoe2record":
        return {}, {}
    if not any(o["id"] in GATE_FORMS for o in raw["objects"]):
        return {}, {}
    candidates = defaultdict(list)
    refs = Counter(o["ref"] for o in raw["objects"])
    # Match observed headers only. Positions do not get rounded onto a wall.
    for obj in raw["objects"]:
        if obj["id"] not in (64, 88, 81, 95):
            continue
        hp = obj.get("hp")
        if (not obj["owner"] or obj["owner"] not in seats or obj.get("classId") != 80 or obj.get("status") != 2
                or obj.get("garrison") != -1 or obj.get("resource") != -1 or obj.get("amount") != 0
                or obj.get("group") != 0 or obj.get("facet") != 7
                or type(hp) not in (int, float) or not 0 < hp < math.inf):
            continue
        try:
            x, y = point(obj["pos"], raw["width"], raw["height"])
        except ValueError:
            continue
        candidates[obj["id"], obj["owner"], hp, x, y].append(obj)
    linked, ends = {}, {}
    uses = Counter()
    for (oid, owner, hp, x, y), entries in candidates.items():
        if oid not in GATE_FORMS or len(entries) != 1:
            continue
        gate = entries[0]["ref"]
        if refs[gate] != 1:
            continue
        pieces = []
        for delta in (-1.5, 1.5):
            key = (81, owner, hp, x+delta, y) if oid == 64 else (95, owner, hp, x, y+delta)
            rows = candidates.get(key, ())
            if len(rows) == 1 and refs[rows[0]["ref"]] == 1:
                piece = rows[0]
                pieces.append(dict(id=piece["id"], ref=piece["ref"], pos=list(piece["pos"])))
        if len(pieces) == 2:
            linked[gate] = pieces
            uses.update(p["ref"] for p in pieces)
    # A shared end may not be assigned by input order.
    linked = {k: v for k, v in linked.items() if all(uses[p["ref"]] == 1 for p in v)}
    for gate, pieces in linked.items():
        for p in pieces:
            ends[p["ref"]] = gate
    return linked, ends


def _gate_spans(gates, units, width, height, issues):
    """Measure wall gaps, never make a gate passable or infer lock state."""
    # The two editor forms align to different grid axes. An isolated
    # centre or a wall owned by another seat does not confirm the span.
    walls = defaultdict(list)
    for unit in units:
        if unit["kind"] == "wall":
            walls[tuple(unit["pos"])].append(unit["owner"])
    spans, occupied = [], Counter()
    for gate in gates:
        size = GATE_FORMS[gate["id"]]
        try:
            gap = Grid.footprint(gate["pos"], size)
        except ValueError:
            gap = ()
        if not gap or any(not (0 <= x < width and 0 <= y < height) for x, y in gap):
            issues.add("block", f"footprint_{gate['id']}", "城门与网格未对齐或跨出边界，仅标记中心", gate["ref"])
            continue
        occupied.update(gap)
        spans.append((gate, size, gap))
    for gate, size, gap in spans:
        left, top = gap[0]
        dx, dy = int(size[0] > 1), int(size[1] > 1)
        ends = [(left + .5 + step * dx, top + .5 + step * dy) for step in (-1, 4)]
        if (all(walls.get(pos) == [gate["owner"]] for pos in ends)
                and all(occupied[x, y] == 1 and (x + .5, y + .5) not in walls for x, y in gap)):
            gate["size"] = list(size)
        else:
            issues.add("review", "gate_span", "未确认由同一席墙段夹出的独立四格缺口，仅标记城门中心", gate["ref"])


def _editor_layers(raw, width, height, issues):
    """Keep the secondary field separate from the base terrain and collision mask."""
    seen, rows = set(), []
    for px, py, value in raw["terrainLayers"]:
        x = exact_int(px, 0, width - 1, "附加地形横坐标")
        y = exact_int(py, 0, height - 1, "附加地形纵坐标")
        k = exact_int(value, -32768, 32767, "附加地形层")
        if k == -1 or (x, y) in seen:
            raise ValueError("附加地形层为空或坐标重复")
        seen.add((x, y))
        rows.append([x, y, k])
        if k == 32:
            issues.add("review", "layer_32", "附加层 32 仅在预览标记，通行按主地形，未实机标定", [x, y])
        else:
            issues.add("block", f"layer_{k}", f"暂不支持附加地形层 {k}，已保留位置", [x, y])
    return rows


def layer_difference(a, b):
    """Comparable same-size sparse fields. An absent field is never proof of equality."""
    if a is None or b is None:
        return None
    left = {(x, y): k for x, y, k in a}
    right = {(x, y): k for x, y, k in b}
    return sum(left.get(p) != right.get(p) for p in left.keys() | right.keys())


def _capture(obj, editor, catalog, issues):
    """Classify automatic ownership changes separately from commanded conversion."""
    flag, oid, ref = obj["captureFlag"], obj["id"], obj["ref"]
    if (editor and type(flag) is int and obj.get("status") == 2
            and obj.get("garrison", -1) == -1):
        if flag == 0:
            name = "villager" if oid == 293 else catalog.objects.get(oid)
            owned = (obj["owner"] and name in catalog.rules.types and oid not in ANIMALS
                     and oid not in SOURCE_IDS and oid not in TC_PARTS)
            if owned or not obj["owner"] and (oid in GAME or oid == 285):
                issues.add("info", "capture_off", "保留俘获标记 0，未启用靠近自动易主", ref)
                return
        if oid == 594 and flag in (0, 2):
            # DE update 185872: sheep can still transfer via their own task
            # even when the editor's generic capture flag is Never.
            issues.add("review", f"capture_sheep_{flag}",
                       f"绵羊俘获标记 {flag}，保留初始归属，后续按家畜认领规则近似", ref)
            return
    issues.add("block", f"capture_{flag}", f"对象设置了尚未支持的俘获规则 {flag}", ref)


def project(raw, profile, *, base_terrain=False):
    """Build a map and a coverage report without dropping unknown entries from the source."""
    w, h = raw["width"], raw["height"]
    dimensions(w, h)
    if len(raw["tiles"]) != w*h or len(raw["objects"]) > MAX_OBJECTS:
        raise ValueError("原始对象或格数超出范围")
    issues = Issues()
    catalog, _ = converted.script_catalog(profile)
    src = raw["source"]
    if type(base_terrain) is not bool or base_terrain and src["format"] != "aoe2scenario":
        raise ValueError("基础地形解释仅适用于编辑器场景")
    if base_terrain:
        src = dict(src)  # Keep the raw editor metadata reusable for strict comparisons.
    if src.get("build") != 188329:
        issues.add("review", "version", "原始版本未知或与 DAT 188329 不同，不能认定原版一致")
    if src.get("triggers"):
        issues.add("block", "triggers", f"场景有 {src['triggers']} 个触发器，未执行剧情或脚本")
    if src.get("externalXS"):
        issues.add("block", "external_xs", "场景引用外部 XS，未读取或执行")
    if src.get("headerOnly"):
        issues.add("review", "header_only", "只导入录像初始局面，不执行原局脚本和后续操作")
        if src.get("seed") is None:
            issues.add("review", "missing_seed", "录像的大厅段无法解读，未知原局种子")
    if src.get("custom"):
        issues.add("review", "custom", "录像使用自定义地图，模组规则未载入")
    if src.get("visible") or src.get("reveal"):
        issues.add("review", "visibility", "原局已探索或全图可见，诊断改用逐席战争迷雾")
    if src.get("format") == "aoe2record":
        if src.get("mapId") not in TYPE_TAGS.values():
            issues.add("review", "map_type", f"地图编号 {src.get('mapId')} 无 PER 标签，使用 custom-map")
        if src.get("victory") != 1:
            issues.add("review", "victory", "原局胜利条件不属于征服，诊断局使用征服")
        if src.get("ageLimit") != 3:
            issues.add("review", "age_limit", "原局时代上限未知或不同，模拟器使用帝王时代上限")
        if src.get("startingResources") not in (0, 1, 2, 3):
            issues.add("review", "resources", "库存按原数值，未知资源等级的 PER 标签近似为低资源")
        if len(raw["players"]) > 2:
            issues.add("review", "team_vision", "队伍按原局，盟友视野共享规则以模拟器配置为准")
        for field, title in (("allTechs", "全科技"), ("treaty", "停战期"), ("turbo", "极速经济")):
            if src.get(field):
                issues.add("block", "mode_"+field, f"当前固定地图尚未支持{title}")
    else:
        issues.add("review", "resource_label", "开局库存逐席保留，PER 资源等级标签按低资源近似")
    mapping, slots = _slots(raw, catalog, profile, issues)
    correction, caps = health.projection(src, slots, profile.rules, issues)
    ids, heights, cells = [], [], []
    for y in range(h):
        terrain, elevation, row = [], [], []
        for x, (k, z) in enumerate(raw["tiles"][w*y:w*(y+1)]):
            k = exact_int(k, 0, 65535, "地形编号")
            symbol = terrain_symbol(k)
            if src["format"] == "aoe2scenario" and k in BASE_TERRAIN:
                base = BASE_TERRAIN[k]
                label = BASE_NAMES[base]
                if base_terrain:
                    symbol = base
                    src["baseTerrain"] = True
                    issues.add("review", f"base_terrain_{k}",
                               f"可定制地形 {k} 按基础{label}解释，未读取模组定义", [x, y])
                else:
                    symbol = "#"
                    issues.add("block", f"terrain_{k}",
                               f"可定制地形 {k}。确认未改动通行后才可按基础{label}重新导入", [x, y])
            elif symbol is None:
                issues.add("block", f"terrain_{k}", f"未识别地形 {k}，禁止开局", [x, y])
                symbol = "#"  # An explicit blocked preview, never passable grass.
            if k in BEACH:
                issues.add("review", "beach", "海滩按陆海均可经过的不可建造格表示", [x, y])
            row.append(symbol)
            terrain.append(k)
            elevation.append(exact_int(z, 0, 255, "高程"))
        cells.append(row)
        ids.append(terrain)
        heights.append(elevation)

    scenario = dict(schema="sim.scenario.v1", map=dict(rows=[], heights=heights), slots=slots, units=[], nodes=[])
    annotations = dict(animals=[], relics=[])
    if "terrainLayers" in raw:
        annotations["terrainLayers"] = _editor_layers(raw, w, h, issues)
    editor = src["format"] == "aoe2scenario" and src.get("version") == "1.59"
    enclosures = src["format"] == "rms" and src.get("wallEnclosurePreview") == 1
    recorded_gates, gate_ends = _recorded_gates(raw, mapping)
    live_trees = set()
    bases = defaultdict(set)
    for obj in raw["objects"]:
        if (editor and obj["id"] == 411 and not obj["owner"] and obj.get("status") == 2
                and obj.get("garrison", -1) == -1 and "amount" not in obj and "resource" not in obj
                and "captureFlag" not in obj):
            live_trees.add(tuple(obj["pos"]))
        if obj["id"] == 109:
            x, y = obj["pos"]
            # A 4x4 base must have an integral centre. Invalid bases still
            # pass through _project_object for individual diagnostics.
            if 0 <= x < w and 0 <= y < h and x == int(x) and y == int(y):
                bases[obj["owner"]].add((x, y))
    courtyard = _courtyard(raw, bases, issues)
    refs = set()
    cliff_parts = []
    disabled = {}
    for obj in raw["objects"]:
        oid = obj["id"]
        if obj.get("initialFrame"):
            issues.add("info", "editor_frame", "已记录非零初始动画帧，未驱动模拟器动作", obj["ref"])
        if "captureFlag" in obj:
            _capture(obj, editor, catalog, issues)
        if obj.get("hasCaption"):
            issues.add("info", "editor_caption", "对象有自定义标题，仅记录存在标记，不读取为界面内容", obj["ref"])
        owner = mapping.get(obj["owner"], 0)
        if obj["owner"] and not owner:
            issues.add("block", "owner", f"对象 {oid} 属于未启用的席位 {obj['owner']}", obj["ref"])
            continue
        if obj["ref"] in refs:
            issues.add("block", "ref", "对象引用编号重复", obj["ref"])
        refs.add(obj["ref"])
        try:
            pos = point(obj["pos"], w, h)
        except ValueError:
            issues.add("block", "position", f"对象 {oid} 的坐标越界", obj["ref"])
            continue
        # A recorded inactive tree may still carry its old wood value, even
        # when a *different* tree is active at this coordinate. It cannot give
        # the preview inventory or forest a second entry. Keep it blocking.
        if inactive_wood(src["format"], obj):
            issues.add("block", "object_state", f"录像树木 {oid} 状态 7，零生命，仅保留原始记录，不计入木材和林线",
                       [obj["ref"], *pos])
            continue
        # A retired editor object has no stock field. Keep its source but
        # never allocate a second wood inventory at a confirmed live tree.
        if (editor and obj.get("status") == 7 and not owner and obj.get("garrison", -1) == -1
                and "amount" not in obj and "resource" not in obj and "classId" not in obj
                and "captureFlag" not in obj):
            if oid == 1358:
                issues.add("info", "decoration_state_1358", "编辑器中立装饰 1358 状态 7，仅记录来源", obj["ref"])
                continue
            if oid == 411 and tuple(pos) in live_trees:
                issues.add("review", "retired_tree_411", "树木 411 状态 7 与活树同位，仅为活树分配木材和阻挡", obj["ref"])
                continue
        if owner and oid in TC_PARTS:
            # A mod may repeat thousands of parts. Check only nearby
            # integer positions, independent of the total number of bases.
            x, y = pos
            if any((i, j) in bases[obj["owner"]] and math.hypot(x-i, y-j) <= 2.5
                   for i in range(math.ceil(x-2.5), math.floor(x+2.5)+1)
                   for j in range(math.ceil(y-2.5), math.floor(y+2.5)+1)):
                issues.add("info", "tc_parts", "城镇中心附属部件已归入主建筑", obj["ref"])
                continue
        # DE editor exports may contain a placed scout even if this
        # civilization cannot train one. Never substitute an eagle or
        # grant access to the production line.
        if (editor and oid == 448 and owner and obj.get("status") == 2
                and obj.get("captureFlag") == 0 and obj.get("garrison", -1) == -1
                and catalog.objects.get(oid) == "scout"):
            civ = slots[owner-1]["civ"]
            if civ and civ not in disabled:
                disabled[civ] = profile.rules.profile(civ)[-1]
            if civ and "scout" in disabled[civ]:
                annotations.setdefault("placedScouts", {})["o"+str(obj["ref"])] = owner
                issues.add("review", "placed_scout_448",
                           "保留编辑器预放的侦察兵 448，不解锁本文明生产或替换兵种，原版开局变化待校准", obj["ref"])
        if owner and oid in (81, 95) and obj["ref"] in gate_ends:
            issues.add("block", f"object_{oid}", f"城门端部 {oid} 与同席城门位置吻合，未模拟独立通行或受击",
                       [obj["ref"], gate_ends[obj["ref"]], *pos])
            continue
        recorded = recorded_gates.get(obj["ref"]) if oid in GATE_FORMS else None
        if (owner and oid in GATE_FORMS and (enclosures or recorded or editor and obj.get("status") == 2)
                and obj.get("garrison", -1) == -1 and catalog.objects.get(oid) not in catalog.rules.types):
            annotations.setdefault("gates", []).append(
                dict(id=oid, ref=obj["ref"], owner=owner, pos=pos, size=None, capture=obj.get("captureFlag"),
                     **({"ends": recorded} if recorded else {})))
            issues.add("block", f"object_{oid}", f"城门 {oid} 仅预览位置，转换档未提供可用的通行规则",
                       [obj["ref"], *pos])
            continue
        if (not obj["owner"] and oid in NEUTRAL_LOTS and obj.get("status", 2) == 2
                and obj.get("garrison", -1) == -1):
            # Keep Gaia out of the players array and out of sim.scenario.v1.
            # These rectangles exist only on the pregame inspection surface.
            name = catalog.objects.get(oid)
            spec = catalog.rules.types.get(name)
            if spec and spec.footprint:
                try:
                    cells_in_lot = Grid.footprint(pos, spec.dimensions)
                    if not all(0 <= x < w and 0 <= y < h for x, y in cells_in_lot):
                        raise ValueError("off map")
                except ValueError:
                    issues.add("block", f"footprint_{oid}", f"中立建筑 {oid} 占地越界或未对齐，保留原坐标", obj["ref"])
                else:
                    annotations.setdefault("neutralBuildings", []).append(
                        dict(id=oid, ref=obj["ref"], pos=pos, size=list(spec.dimensions),
                             capture=obj.get("captureFlag")))
                    issues.add("block", f"object_{oid}",
                               f"中立{NEUTRAL_LOTS[oid]} {oid} 仅预览占地，尚不支持归属和俘获", [obj["ref"], *pos])
                    continue
        if _project_object(obj, pos, owner, catalog, scenario, issues, annotations, caps.get(owner, {})) == "#":
            x, y = int(pos[0]), int(pos[1])
            if src["format"] == "aoe2record":
                cliff_parts.append(obj)
            elif editor:
                piece = cliffs.editor_piece(obj, w, h)
                if piece is None:
                    issues.add("review", "cliff_orientation", "悬崖方向或锚点未确认，只保留源位置", obj["ref"])
                else:
                    (x, y), oriented = piece
                    cliff_parts.append(oriented)
            cells[y][x] = "#"
    if "gates" in annotations:
        _gate_spans(annotations["gates"], scenario["units"], w, h, issues)
    if cliff_parts:
        cliffs.connect(cliff_parts, cells, issues)
    if src["format"] == "aoe2scenario":
        _editor_lots(catalog, scenario["units"], cells, ids, issues)
    scenario["map"]["rows"] = ["".join(r) for r in cells]
    return assemble(profile, src, scenario, issues, terrainIds=ids, markers=annotations,
                    **({"townCenterCore": 618} if courtyard else {}),
                    original=dict(players=raw["players"], objects=raw["objects"]), **correction)


def whale_gold(format_name, obj):
    # Do not infer standard stock from other maps. Editor placements can
    # lack both quantity and kind. Measured zero is distinct from missing.
    value = obj.get("amount")
    if (format_name == "aoe2record" and obj["id"] == 2625 and obj.get("resource") == 3
            and type(value) in (int, float) and 0 <= value <= 10**7 and int(value) == value):
        return int(value)
    return None


def whale_markers(doc):
    """Read diagnostic stock from the original header, leaving saved map keys intact."""
    if not any(a[0] == "whale" for a in doc["markers"]["animals"]):
        return []
    raw = doc["original"]
    seats = {p["id"]: i for i, p in enumerate(raw["players"], 1)}
    seats[0] = 0
    rows = doc["scenario"]["map"]["rows"]
    marks = []
    for obj in raw["objects"]:
        if obj["id"] != 2625 or obj["owner"] not in seats:
            continue
        try:
            pos = point(obj["pos"], len(rows[0]), len(rows))
        except ValueError:
            continue  # same off-map exclusion as project()
        marks.append(dict(id=2625, ref=obj["ref"], owner=seats[obj["owner"]], pos=pos,
                          resource=obj.get("resource"), gold=whale_gold(doc["source"]["format"], obj)))
    return marks


def offshore_stock(doc):
    """Optional inventory, never mixed with supply, player stock or worker access."""
    return whale_inventory([obj["gold"] for obj in whale_markers(doc)])


def whale_inventory(values):
    if not values:
        return {}
    known = [v for v in values if v is not None]
    return dict(offshoreGold=dict(whales=len(values), unknown=len(values) - len(known),
                                  knownGold=sum(known) if known else None, includedInSupply=False))


def dense_terrain(count, seats, side):
    return (type(count) is int and seats == 2 and side <= DENSE_SIDE
            and MAX_WITH_TREES - DENSE_OTHER_LIMIT <= count <= side * side)


def _small_forest(source, scenario):
    if len(scenario["slots"]) != 2:
        return False
    if source.get("format") == "rms":
        rows = scenario["map"]["rows"]
        return (source.get("version") in ("sim.rms.subset.v5", "sim.rms.subset.v6", "sim.rms.subset.v7",
                                         "sim.rms.subset.v8", "sim.rms.subset.v9",
                                         "sim.rms.subset.v10")
                and dense_terrain(source.get("terrainTrees"), 2, len(rows))
                and all(len(row) == len(rows) for row in rows))
    if source.get("format") != "aoe2scenario" or source.get("version") != "1.59":
        return False
    rows = scenario["map"]["rows"]
    return 0 < len(rows) <= DENSE_SIDE and all(0 < len(row) <= DENSE_SIDE for row in rows)


def capacity_error(total, trees, *, small_forest=False):
    limit = (DENSE_TREE_LIMIT if small_forest and total - trees <= DENSE_OTHER_LIMIT
             else MAX_WITH_TREES)
    if total > limit:
        return f"单位和资源总量超过 {limit} 个，未截断"
    if total - trees > MAX_ENTITIES:
        return f"树木以外的对象超过 {MAX_ENTITIES} 个，未截断"
    return None


def assemble(profile, source, scenario, issues, **layers):
    starts = {}
    for u in scenario["units"]:
        if u["kind"] == profile.options["base"]:
            seat = str(u["owner"])
            if seat in starts:
                issues.add("review", "many_bases", "同席多个基地，以文件中首个基地为公开出生点", u["owner"])
            starts.setdefault(seat, u["pos"])
    for seat in scenario["slots"]:
        if str(seat["id"]) not in starts:
            issues.add("block", "missing_start", f"席位 {seat['id']} 缺少城镇中心，未自动补建")
    total = len(scenario["nodes"]) + len(scenario["units"])
    trees = sum(n["source"] == "forest" and n["blocks"] for n in scenario["nodes"])
    small = total > MAX_WITH_TREES and _small_forest(source, scenario)
    error = capacity_error(total, trees, small_forest=small)
    if error:
        issues.add("block", "budget", error)
    elif total > MAX_ENTITIES:
        issues.add("review", "large_forest",
                   f"含 {trees} 棵阻挡树，共 {total} 个单位和资源点，回放和恢复可能较慢")
    if len({p["cap"] for p in scenario["slots"]}) > 1:
        issues.add("block", "population", "各席人口上限不同，当前对局接口不能统一表示")
    return dict(schema=SCHEMA, revision=PROJECTION, rules=profile.rules.fingerprint, source=source,
                trainingEligible=False, starts=starts, scenario=scenario, issues=issues.output(), **layers)
