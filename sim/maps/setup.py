"""Launch a fixed opening through scenario.reset. No generator or resource top-up."""
from __future__ import annotations

from copy import deepcopy

from .. import match, scenario
from ..per.bindings import Seat
from ..per.host_map import SIZES, TYPE_TAGS
from ..progression import prepare
from ..settlement import Governor
from . import fog, health
from .projection import GAME


def opening_error(exc):
    return dict(level="block", code="opening", count=1, examples=[],
                message=f"开局校验失败，未调整位置或替换单位 · {str(exc)[:240]}")


def _require_playable(doc):
    markers = doc.get("markers", {})
    if (markers.get("neutralBuildings") or markers.get("gates")
            or any(a[0] == "whale" for a in markers.get("animals", ()))
            or any(i["level"] == "block" for i in doc["issues"])):
        raise ValueError("该地图只能预览，请检查未支持项")


def check(doc, cfg, preview=False):
    _require_playable(doc)
    if not preview and cfg.get("mapReview") is not True:
        raise ValueError("请先阅读地图差异并确认仅用于本机诊断")
    if cfg.keys() - {"version", "mode", "mapKey", "mapReview", "limit_s", "seed",
                     "reverse", "seats", "victory"}:
        raise ValueError("固定地图不能覆盖资源、人口、野生动物或地形")
    slots = doc["scenario"]["slots"]
    if len(slots) != len(cfg["seats"]):
        raise ValueError("固定地图不能增减席位")
    for seat, slot in zip(cfg["seats"], slots):
        if any(slot[k] != seat[k] for k in ("age", "team")) or slot["civ"] and slot["civ"] != seat["civ"]:
            raise ValueError("固定地图不能更改原有文明、队伍或时代")
        if not seat["civ"] and not preview:
            raise ValueError(f"请为席位 {slot['id']} 明确选择文明")


def lobby(doc, identity, *, seed=771, limit_s=3000, reverse=False, acknowledge=False):
    """Keep the physical opening fixed. Exchange policy fields only when comparing AIs."""
    seats = [{k: row[k] for k in ("team", "age", "civ")} for row in doc["scenario"]["slots"]]
    return dict(version=1, mode="match", mapKey=identity, mapReview=acknowledge,
                seed=seed, limit_s=limit_s, reverse=reverse, seats=seats)


def settings(doc, seats, duration):
    cfg = doc["scenario"]
    water = any("~" in r for r in cfg["map"]["rows"])
    return match.Match(teams=tuple(s["team"] for s in seats),
                       strategies=tuple(s["strategy"] for s in seats),
                       civs=tuple(s["civ"] for s in seats),
                       ages=tuple(s["age"] for s in seats),
                       terrain="coast" if water else "open", limit_s=duration,
                       cap=cfg["slots"][0]["cap"], interval=3, hz=2)


def tag_map(doc):
    """Map identity uses the recording, never a random-map preset inferred from player count."""
    rows = doc["scenario"]["map"]["rows"]
    source = doc["source"]
    kind = source.get("mapId", -1 if source["format"] == "aoe2scenario" else 59)
    tag = next((k for k, n in TYPE_TAGS.items() if n == kind and k != "custom_map-map"), "custom-map")
    size = next((k for k, n in SIZES.items() if n == len(rows) == len(rows[0])), None)
    return tag, size


def resource_tag(doc):
    """The PER contract has no 'standard' tier. It uses low for DE standard/low."""
    tier = doc["source"].get("startingResources", 0)
    return {0: "low", 1: "low", 2: "medium", 3: "high"}.get(tier, "low") + "-resources-start"


def _mirror(start, width, reverse):
    x, y = start
    return (width-x if reverse else x, y)


def _opening_herds(w, rows, owners):
    """Bind the existing food sites, without an extra inventory or a sight source."""
    if owners is None:
        # Generated RMS and older library entries have no recorded keepers.
        if w.livestock:
            w.livestock.capture(w)
        return
    if not w.livestock:
        if any(owners.values()):
            raise ValueError("当前转换档无法表示开局家畜归属")
        return
    # scenario.reset registers resources in document order. Check the binding
    # rather than inferring an ID from the raw object index or a coordinate.
    # Initial sight sees the exact ownership. Capture starts on the first step.
    pending = dict(owners)
    for row, (uid, node) in zip(rows, w.nodes.items(), strict=True):
        animal = w.livestock.animals.get(uid)
        if animal is None:
            continue
        keeper = pending.pop(row["label"], None)
        if (type(keeper) is not int or keeper != 0 and keeper not in w.players
                or row.get("source") != "herd" or tuple(row["pos"]) != node.pos
                or row["amount"] != node.amount):
            raise ValueError("家畜标签、资源或开局席位不符")
        animal.keeper = keeper
    if pending:
        raise ValueError("开局家畜缺少对应食物源")


def _opening_prey(w, doc, rows, reverse):
    """Identify individual hunting sites without changing the harvest rules.

    Retain only species understood by the PER host. Labels carry the original
    object reference, including when animals overlap or a map is mirrored.
    """
    original = {"o"+str(o["ref"]): o for o in doc.get("original", {}).get("objects", ())
                if o["id"] in (48, 65) and o["owner"] == 0 and o.get("status", 2) == 2
                and o.get("garrison", -1) == -1}
    w.fixed_prey = {}
    if not original:
        return
    for row, (uid, node) in zip(rows, w.nodes.items(), strict=True):
        if row.get("source") != "hunt":
            continue
        obj = original.get(row["label"])
        if not obj:
            continue
        if (node.kind != "food" or node.medium != "land"
                or _mirror(obj["pos"], w.grid.width, reverse) != node.pos
                or obj.get("amount", row["amount"]) != node.amount):
            raise ValueError("猎物标签、位置或食物量与原始对象不符")
        w.fixed_prey[uid] = GAME[obj["id"]]


def _placed_scouts(doc):
    """Resolve exact editor references only. Generated maps have no exception."""
    placed = doc["markers"].get("placedScouts")
    if not placed:
        return {}
    src = doc["source"]
    if src["format"] != "aoe2scenario" or src.get("version") != "1.59":
        raise ValueError("预放侦察兵与场景版本不符")
    seats = {p["id"]: i for i, p in enumerate(doc["original"]["players"], 1)}
    rows = {"o"+str(o["ref"]): o for o in doc["original"]["objects"] if o["id"] == 448}
    units = {u["label"]: u for u in doc["scenario"]["units"]}
    for label, seat in placed.items():
        o = rows.get(label)
        if (not o or o.get("status") != 2 or o.get("captureFlag") != 0 or o.get("garrison") != -1
                or seats.get(o["owner"]) != seat or label not in units or units[label]["pos"] != o["pos"]):
            raise ValueError("预放侦察兵缺少对应场景对象")
    return {label: (seat, "scout") for label, seat in placed.items()}


def create(doc, profile, *, seed, duration, reverse=False, civs=()):
    _require_playable(doc)
    cfg = deepcopy(doc["scenario"])
    layout = cfg["map"]
    width = len(layout["rows"][0])
    if reverse:
        for name in ("rows", "heights"):
            layout[name] = [row[::-1] for row in layout[name]]
        for group in ("units", "nodes"):
            for item in cfg[group]:
                item["pos"] = _mirror(item["pos"], width, True)
    for slot in cfg["slots"]:
        k = slot["id"]
        if civs:
            slot["civ"] = civs[k-1]
        x, _ = _mirror(doc["starts"][str(k)], width, reverse)
        slot["facing"] = 1 if x < width/2 or x == width/2 and not reverse else -1
    rules = health.resolve(doc, cfg["slots"], profile.rules)
    systems = profile.options.get("systems")
    if systems and "wildlife" in systems:
        raise ValueError("地图导入不允许叠加野生动物开局")
    core = None
    if doc.get("townCenterCore") == 618:
        # Preserve exact positions. Reserve the complete lot before placing
        # any mobiles, regardless of the order of a player's object table.
        core = profile.options["base"], -1 if reverse else 1
        cfg["units"].sort(key=lambda u: u["kind"] != core[0])
    w = scenario.reset(dict(cfg, systems=systems, hz=2, victory="conquest",
                            limit_s=duration), seed=seed, rules=rules, trace=False,
                       town_center_core=core, preplaced_mobiles=_placed_scouts(doc))
    if len(w.units) != len(cfg["units"]) or len(w.nodes) != len(cfg["nodes"]):
        raise ValueError("创建的对象数与地图不一致")
    if w.construction:
        # Only imported matches advertise resource-aware TC settings.
        w.construction.wood_rallies = {}
    _opening_herds(w, cfg["nodes"], doc["markers"].get("herdOwners"))
    _opening_prey(w, doc, cfg["nodes"], reverse)
    return w


def policies(doc, w, opts, profile, reverse):
    """Never hand an AI the map document, resource layer, or enemy opening positions.

    A PER seat needs an entry for every player. Until scouting, its enemy
    destination is the public map centre, as is the built-in sweep target.
    """
    grid = w.grid
    # The public map name and bounds do not grant exact knowledge of a coast.
    book = dict(profile.options, terrain_kind="open")
    homes = {int(k): _mirror(pos, grid.width, reverse) for k, pos in doc["starts"].items()}
    centre = (grid.width/2, grid.height/2)
    teams = dict(enumerate(opts.teams, 1))
    controllers, public = {}, {}
    for k, plan in enumerate(opts.strategies, 1):
        slot = w.players[k].slot
        known = {i: p if w.allied(i, k) else centre for i, p in homes.items()}
        knowledge = fog.empty(w)
        seat = Seat(k, knowledge.rows, known, teams=teams, cap=slot.cap, facing=slot.facing, civ=slot.civ)
        seat.grid = knowledge
        public[k] = seat
        ai = Governor(knowledge.rows, w.rules, prepare(w.rules, book, slot.civ),
                      plan, homes[k], [centre], slot.cap, slot.facing)
        ai.grid = knowledge
        controllers[k] = ai
    fog.refresh(w, controllers)
    return controllers, public, book
