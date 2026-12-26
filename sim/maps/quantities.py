"""One-way import of observed DE resource amounts into a matching editor layout.

Only values are copied. Matching does not compare player names, object instance
numbers or insertion order, which need not survive a save in the editor.
"""
from __future__ import annotations

from collections import Counter

from .projection import SCENARIO_AMOUNTS, SOURCE_IDS, SOURCES, project


def _location(obj):
    x, y = obj["pos"]
    return obj["owner"], obj["id"], x, y


def _sites(objects):
    rows = {}
    for obj in objects:
        if obj["id"] not in SOURCE_IDS:
            continue
        site = _location(obj)
        if site in rows:
            raise ValueError(f"资源位置有歧义，拒绝配对 · {site}")
        if obj.get("garrison", -1) != -1 or obj.get("status", 2) != 2:
            raise ValueError(f"资源状态不支持配对 · {site}")
        rows[site] = obj
    if not rows:
        raise ValueError("没有可配对的资源点")
    return rows


def _verify_projection(nodes, sites):
    """A playable donor must represent each admitted resource without loss."""
    by_label = {n["label"]: n for n in nodes}
    if len(by_label) != len(nodes) or len(nodes) != len(sites):
        raise ValueError("录像资源总数或引用与开局投影不符")
    seen = set()
    for row in sites:
        tag = "o" + str(row["ref"])
        node = by_label.get(tag)
        source = SOURCE_IDS[row["id"]]
        kind, medium, _ = SOURCES[source]
        if (tag in seen or not node or node["kind"] != kind or node["source"] != source
                or node["medium"] != medium or node["pos"] != row["pos"]
                or node["amount"] != row["amount"]):
            raise ValueError(f"录像资源位置、类型或储量与开局投影不符 · {tag}")
        seen.add(tag)


def _bases(objects):
    return Counter(_location(o) for o in objects if o["id"] == 109)


def _pair(raw, recording, identity):
    """Check all known sites before staging a single new library entry."""
    source = recording["source"]
    if raw["source"]["format"] != "aoe2scenario":
        raise ValueError("只有固定场景可选择储量来源")
    if (source.get("format") != "aoe2record" or source.get("headerOnly") is not True
            or any(i["level"] == "block" for i in recording["issues"])):
        raise ValueError("储量来源须是地图库中可开局的录像")
    if raw["source"].get("triggers") or raw["source"].get("externalXS"):
        raise ValueError("有触发器或外部脚本的场景不能配对储量")
    original = recording["original"]
    layout = recording["scenario"]["map"]
    width, height = raw["width"], raw["height"]
    if (height, width) != (len(layout["rows"]), len(layout["rows"][0])):
        raise ValueError("场景与储量录像的尺寸不同")
    if len(raw["tiles"]) != width*height:
        raise ValueError("场景格数不完整")
    for i, (terrain, elevation) in enumerate(raw["tiles"]):
        y, x = divmod(i, width)
        if terrain != recording["terrainIds"][y][x] or elevation != layout["heights"][y][x]:
            raise ValueError(f"场景与储量录像的地形或高程不同 · ({x}, {y})")
    if sorted(p["id"] for p in raw["players"]) != sorted(p["id"] for p in original["players"]):
        raise ValueError("场景与储量录像的活动席位不同")
    if _bases(raw["objects"]) != _bases(original["objects"]):
        raise ValueError("场景与储量录像的城镇中心位置或所属席位不同")
    left, right = _sites(raw["objects"]), _sites(original["objects"])
    if left.keys() != right.keys():
        missing, extra = left.keys()-right.keys(), right.keys()-left.keys()
        raise ValueError(f"资源对象、归属或位置不同，场景独有 {len(missing)} 个、录像独有 {len(extra)} 个"
                         f" · {min(missing or extra)}")
    changed = Counter()
    assignments = {}
    if len({o["ref"] for o in raw["objects"]}) != len(raw["objects"]):
        raise ValueError("场景对象引用编号重复，不能配对储量")
    for site, item in left.items():
        ref = item["ref"]
        if "amount" in item:
            raise ValueError("场景资源已带储量，不能替换")
        row = right[site]
        oid = row["id"]
        kind, _, default = SOURCES[SOURCE_IDS[oid]]
        value = row.get("amount")
        code = row.get("resource")
        if type(value) not in (int, float) or not 0 < value <= 10**7 or value != int(value):
            raise ValueError(f"录像资源没有可用的正整数储量 · {site}")
        if code != {"food": 0, "wood": 1, "stone": 2, "gold": 3}[kind] and not (kind == "food" and code == 17):
            raise ValueError(f"录像资源类型不符 · {site}")
        estimate = SCENARIO_AMOUNTS.get(oid, default)
        if estimate != value:
            changed[oid, estimate, int(value)] += 1
        assignments[ref] = dict(amount=int(value), resource=code)
    _verify_projection(recording["scenario"]["nodes"], right.values())
    evidence = dict(mapKey=identity, sha256=source["sha256"], version=source["version"], build=source["build"],
                    matched=len(assignments), different=sum(changed.values()), cells=width*height,
                    changes=[dict(id=oid, estimate=q, measured=v, count=n)
                             for (oid, q, v), n in sorted(changed.items())])
    return evidence, assignments


def project_with_amounts(raw, profile, identity, recording, *, base_terrain=False):
    """Use recorded quantities once. The resulting map is self-contained."""
    evidence, matched = _pair(raw, recording, identity)
    source = dict(raw["source"], resourceRecord=evidence)
    staged = [dict(o, **matched[o["ref"]]) if o["ref"] in matched else o for o in raw["objects"]]
    doc = project(dict(raw, source=source, objects=staged), profile, base_terrain=base_terrain)
    # The original editor object records did not contain the measured amounts.
    doc["original"]["objects"] = raw["objects"]
    actual = {o["label"]: o["amount"] for o in doc["scenario"]["nodes"]}
    expected = {"o"+str(ref): row["amount"] for ref, row in matched.items()}
    if expected != actual:
        raise ValueError("投影后的资源数量或引用与配对结果不同，拒绝部分采用")
    note = (f"仅储量取自录像 {identity[:8]}，逐点匹配 {len(matched)} 处，"
            f"其中 {evidence['different']} 处与默认估量不同或无估量。附加层、模组与同版本一致性未核验")
    doc["issues"].append(dict(level="review", code="resource_record", message=note, count=1, examples=[]))
    return doc
