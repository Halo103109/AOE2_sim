"""Translate the Studio form into native skirmish or multi-army inputs."""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass
from math import ceil, isfinite, sin, tau
import re

from .. import armies, match, wildlife as wildlife_mod
from ..converted import Converted, resolve_wildlife, verified, wildlife_opening, wildlife_pin
from ..rules import digest
from ..session import Limits

WILDLIFE_MODES = ("converted", "release_only", "illustrative")

# Only the decision interval changes for built-in economy governors.
# PER packages instead receive their actual load-time difficulty symbol.
DIFFICULTIES = {
    "easiest": ("最简单", 10), "standard": ("标准", 6), "moderate": ("中等", 3),
    "hard": ("困难", 2), "hardest": ("极难", 1.5), "extreme": ("极限", 1),
}
COLORS = ("#54a8ff", "#ef6255", "#44c795", "#e6bb58", "#b195fa", "#ef8ac3",
          "#63d7dd", "#eb9354")
BUDGET = Limits(entities=4096, cells=250_000, ticks=120_000, frames=60_000)


def integer(n, lo, hi, label):
    if type(n) is not int or not lo <= n <= hi:
        raise ValueError(f"{label}应为 {lo} 至 {hi} 的整数")
    return n


def choice(value, valid, label):
    if not isinstance(value, str) or value not in valid:
        raise ValueError(f"不支持的{label} {value!r}")
    return value


def fields(obj, allowed):
    if not isinstance(obj, dict) or obj.keys() - set(allowed.split()):
        raise ValueError("场景包含未知字段或对象类型错误")


def point(coords):
    if (not isinstance(coords, list) or len(coords) != 2
            or any(type(c) not in (int, float) or abs(c) > 4096 or not isfinite(c) for c in coords)):
        raise ValueError("单位坐标无效")
    return tuple(coords)


@dataclass
class Scenario:
    source: dict
    mode: str
    seats: list
    seed: int
    reverse: bool
    world: object
    controllers: dict
    periods: dict
    scripts: dict
    configuration: object
    catalog_rules: str = ""


def _seats(config, rules, book, scripts):
    seats = config.get("seats")
    if not isinstance(seats, list) or not 2 <= len(seats) <= 32:
        raise ValueError("每局需要 2 至 32 个席位")
    for index, seat in enumerate(seats):
        fields(seat, "name color team age civ tactic formation techs strategy difficulty ai woodScout foodScout")
        for field, label in (("woodScout", "寻林"), ("foodScout", "寻食")):
            if field in seat and ("mapKey" not in config or config["mode"] != "match"
                                  or type(seat[field]) is not bool or seat.get("ai", "builtin") != "builtin"):
                raise ValueError(f"{label}选项只适用于固定地图的内置 AI，必须使用布尔值")
        name = seat.setdefault("name", f"玩家 {index + 1}")
        if not isinstance(name, str) or not name.strip() or len(name) > 32:
            raise ValueError("玩家名称长度应为 1 至 32 个字符")
        color = seat.setdefault("color", COLORS[index % len(COLORS)])
        if not isinstance(color, str) or not re.fullmatch("#[0-9a-fA-F]{6}", color):
            raise ValueError("请选择有效的玩家颜色")
        if seat.setdefault("team", None) is not None:
            integer(seat["team"], 1, 32, "队伍编号")
        integer(seat.setdefault("age", 4 if config["mode"] == "arena" else 1), 1, 4, "时代")
        choice(seat.setdefault("civ", ""), ["", *rules.civilizations], "文明")
        if config["mode"] == "arena":
            if seat.get("ai", "builtin") != "builtin":
                raise ValueError("自由布兵使用战术控制器，完整经济脚本只可用于常规对局")
            choice(seat.setdefault("tactic", "charge"), armies.TACTICS, "战术")
            choice(seat.setdefault("formation", ""), ("", "line", "box", "column",
                                                     "staggered", "spread", "flank"), "阵型")
            techs = seat.setdefault("techs", [])
            if not isinstance(techs, list) or not all(isinstance(t, str) for t in techs):
                raise ValueError("科技列表格式错误")
        else:
            choice(seat.setdefault("ai", "builtin"), ["builtin", *scripts], "控制器")
            if seat["ai"] != "builtin":
                # Before any world exists: preview, world, script and report share this one value.
                check = getattr(scripts[seat["ai"]], "check_civ", None)
                try:
                    if check:
                        check(seat["civ"])
                except ValueError as exc:
                    raise ValueError(f"席位 {index + 1} · {exc}") from exc
            choice(seat.setdefault("difficulty", "moderate"), DIFFICULTIES, "难度")
            choice(seat.setdefault("strategy", book["default"]), book["plans"], "策略")
    if len({s["team"] if s["team"] else -i for i, s in enumerate(seats, 1)}) < 2:
        raise ValueError("至少需要两个敌对阵营")
    return seats


def _arena(cfg, seats, rules, seed, rev, duration, systems):
    rows = cfg.get("rows")
    if (not isinstance(rows, list) or not 8 <= len(rows) <= 128
            or not isinstance(rows[0], str) or not 8 <= len(rows[0]) <= 192
            or any(not isinstance(s, str) or len(s) != len(rows[0])
                   or set(s) - set(".#~") for s in rows)):
        raise ValueError("战场网格无效")
    units = cfg.get("units")
    if not isinstance(units, list) or not 2 <= len(units) <= 1500:
        raise ValueError("请放置 2 至 1500 个对象")
    by_owner = defaultdict(list)
    for unit in units:
        fields(unit, "owner kind pos hp garrison")
        owner = integer(unit.get("owner"), 1, len(seats), "单位所属席位")
        kind = choice(unit.get("kind"), rules.types, "单位")
        record = dict(kind=kind, pos=list(point(unit.get("pos"))))
        for field in ("hp", "garrison"):
            if field in unit:
                record[field] = integer(unit[field], int(field == "hp"), 1_000_000, field)
        by_owner[owner].append(record)
    players = []
    for k, seat in enumerate(seats, 1):
        if not by_owner[k]:
            raise ValueError(f"请先为 {seat['name']} 放置单位")
        player = dict(id=k, team=seat["team"], age=seat["age"], civ=seat["civ"],
                      units=by_owner[k], techs=seat["techs"], tactic=seat["tactic"])
        if seat["formation"]:
            player["formation"] = seat["formation"]
        players.append(player)
    victory = choice(cfg.get("victory", "last_standing"), armies.VICTORIES, "胜利条件")
    settings = dict(map={"terrain": "custom", "rows": rows}, seats=players,
                    hz=4, limit_s=duration, interval=1, victory=victory, systems=systems)
    world, controllers = armies.setup(settings, seed=seed, rules=rules, reverse=rev, limits=BUDGET)
    return Scenario(cfg, "arena", seats, seed, rev, world, controllers,
                    {i: world.hz for i in world.players}, {}, settings)


def wildlife_book(wild, profile: Converted):
    """Resolve the match opening book for a Studio wildlife setting."""
    if type(wild) is bool:
        return wildlife_opening(profile, mode="auto") if wild else profile.options
    if wild in WILDLIFE_MODES:
        return wildlife_opening(profile, mode=wild)
    raise ValueError("野生动物选项无效")


def wildlife_choice(pair: Converted):
    """Whether separate animals can be chosen, and where their numbers come from."""
    verified("match", pair.rules, pair.options)
    illus_book = wildlife_opening(pair, mode="illustrative")
    illus_cfg = illus_book["systems"]["wildlife"]
    illus_info = dict(
        available=True,
        verified=False,
        release_verified=False,
        opening_verified=False,
        calibrated=False,
        training_eligible=False,
        label=illus_cfg["label"],
        provenance=illus_cfg["provenance"],
        config=digest(illus_cfg),
        opening_digest=digest(illus_book),
    )

    try:
        resolved = resolve_wildlife(pair, mode="converted")
        conv_book = wildlife_mod.opening(pair.options, resolved, rules=pair.rules)
        conv_cfg = conv_book["systems"]["wildlife"]
        conv_ob = conv_cfg["provenance"].get("opening")
        rel = resolved.release
        release_ver = bool(resolved.verified)
        opening_ver = bool(release_ver and isinstance(conv_ob, dict) and conv_ob.get("verified") is True)
        pin = wildlife_pin(pair.rules.fingerprint)
        is_alt_base = bool(
            pin is not None
            and pin.opening_sha256 is not None
            and pin.opening_sha256 != digest(pair.options)
        )
        partial_reason = (
            "已核验野生动物发布档绑定的是另一份开局摘要，当前开局未核验"
            if is_alt_base
            else "已核验野生动物发布档尚未绑定当前开局摘要，当前开局未核验"
        )
        rel_only_reason = (
            "仅发布档已核验，当前替代开局未核验（研究模式）"
            if is_alt_base
            else "仅发布档已核验，当前开局未核验（研究模式）"
        )
        rel_meta = dict(
            label=conv_cfg["label"],
            build=str(rel.build) if rel is not None else conv_cfg["provenance"].get("build", ""),
            rules_sha256=rel.rules_sha256 if rel is not None else conv_cfg["provenance"].get("rules_sha256", ""),
            release_sha256=rel.release_sha256 if rel is not None else "",
            wildlife_sha256=rel.wildlife_sha256 if rel is not None else "",
            coverage_sha256=rel.coverage_sha256 if rel is not None else "",
            rms_reference_audit=(
                rel.rms_reference_audit
                if rel is not None
                else conv_cfg["provenance"].get("release", {}).get("rms_reference_audit", "")
            ),
            config=digest(conv_cfg),
            opening_digest=digest(conv_book),
            provenance=conv_cfg["provenance"],
        )
        conv_info = dict(
            available=opening_ver,
            verified=opening_ver,
            release_verified=release_ver,
            opening_verified=opening_ver,
            calibrated=False,
            training_eligible=False,
            reason="" if opening_ver else partial_reason,
            **rel_meta,
        )
        if opening_ver:
            release_only_info = dict(
                available=False,
                verified=False,
                release_verified=True,
                opening_verified=True,
                calibrated=False,
                training_eligible=False,
                reason="当前发布档已与当前开局完整核验，请使用已核验转换档模式 (converted)",
            )
        else:
            release_only_info = dict(
                available=release_ver,
                verified=False,
                release_verified=release_ver,
                opening_verified=False,
                calibrated=False,
                training_eligible=False,
                reason=rel_only_reason,
                **rel_meta,
            )
    except (OSError, ValueError) as exc:
        err_text = str(exc)[:300]
        conv_info = dict(
            available=False,
            verified=False,
            release_verified=False,
            opening_verified=False,
            calibrated=False,
            training_eligible=False,
            reason=err_text,
        )
        release_only_info = dict(
            available=False,
            verified=False,
            release_verified=False,
            opening_verified=False,
            calibrated=False,
            training_eligible=False,
            reason=err_text,
        )

    try:
        default_book = wildlife_opening(pair, mode="auto")
    except (OSError, ValueError) as exc:
        return dict(
            available=False,
            verified=False,
            release_verified=False,
            opening_verified=False,
            calibrated=False,
            training_eligible=False,
            reason=str(exc)[:300],
            converted=conv_info,
            release_only=release_only_info,
            illustrative=illus_info,
        )
    default_cfg = default_book["systems"]["wildlife"]
    prov = default_cfg["provenance"]
    is_conv = prov.get("kind") == "converted"
    ob = prov.get("opening") if is_conv else None
    rel_ver = bool(is_conv and "release" in prov and isinstance(ob, dict))
    open_ver = bool(rel_ver and ob.get("verified") is True)
    eff_mode = "converted" if open_ver else "illustrative"
    return dict(
        available=True,
        verified=open_ver,
        release_verified=rel_ver,
        opening_verified=open_ver,
        calibrated=False,
        training_eligible=False,
        mode=eff_mode,
        label=default_cfg["label"],
        provenance=prov,
        config=digest(default_cfg),
        opening_digest=digest(default_book),
        converted=conv_info,
        release_only=release_only_info,
        illustrative=illus_info,
    )


def extent(cfg, book):
    """Map size of sim.match._layout without allocating a grid. Landscapes keep this size."""
    n = len(cfg.teams)
    if cfg.terrain == "islands":
        sea = book.get("islands", {})
        width = 2 * (sea.get("half_width", 11) + sea.get("edge_water", 5)) + (n - 1) * cfg.spacing
        return width, sea.get("north_water", 2) + sea.get("depth", 18) + sea.get("south_water", 16)
    if cfg.terrain == "coast":
        return 32 + (n - 1) * cfg.spacing, 36
    size = 2 * (ceil(cfg.spacing / (2 * sin(tau / (2 * n)))) + 16)
    return size, size


def build(config, profile: Converted, *, scripts=None, preview=False, maps=None):
    """Create a complete candidate before replacing the current local battle."""
    fields(config, "version mode seed reverse limit_s seats rows units victory terrain spacing cap stock wildlife "
                   "mapKey mapReview")
    cfg = deepcopy(config)
    integer(cfg.get("version", 1), 1, 1, "版本")
    mode = choice(cfg.get("mode"), ("match", "arena"), "模式")
    seed = integer(cfg.get("seed", 771), 0, 2**31 - 1, "种子")
    duration = integer(cfg.get("limit_s", 300 if mode == "arena" else 3000), 1, 14400, "对局秒数")
    reverse = cfg.get("reverse", False)
    if type(reverse) is not bool:
        raise ValueError("镜像选项无效")
    rules = profile.rules
    verified(mode, rules, profile.options)
    scripts = scripts or {}
    book = profile.options if mode == "match" else None
    fixed = None
    if "mapKey" in cfg or "mapReview" in cfg:
        if mode != "match" or maps is None or type(cfg.get("mapReview", False)) is not bool:
            raise ValueError("固定地图只可用于本机地图库的诊断对局")
        fixed = maps.get(cfg.get("mapKey"))
    seats = _seats(cfg, rules, book, scripts)
    if mode == "arena":
        if preview:
            raise ValueError("只能预览常规对局地图")
        return _arena(cfg, seats, rules, seed, reverse, duration, profile.options)
    if cfg.get("victory", "conquest") != "conquest":
        raise ValueError("常规对局使用征服胜利")
    if fixed is not None:
        from ..maps import setup
        setup.check(fixed, cfg, preview)
        settings = setup.settings(fixed, seats, duration)
        world = setup.create(fixed, profile, seed=seed, duration=duration, reverse=reverse, civs=settings.civs)
        controllers, public, book = setup.policies(fixed, world, settings, profile, reverse)
    else:
        book = wildlife_book(cfg.get("wildlife", False), profile)
        terrain = choice(cfg.get("terrain", "open"), match.TERRAINS, "地图")
        stock = cfg.get("stock")
        if stock is not None and (not isinstance(stock, list) or len(stock) != 4 or
                                  any(type(n) is not int or not 0 <= n <= 99999 for n in stock)):
            raise ValueError("初始资源应包含食物、木材、黄金、石料")
        settings = match.Match(teams=tuple(s["team"] for s in seats),
                               strategies=tuple(s["strategy"] for s in seats),
                               civs=tuple(s["civ"] for s in seats),
                               ages=tuple(s["age"] for s in seats),
                               terrain=terrain, limit_s=duration, stock=stock,
                               spacing=integer(cfg.get("spacing", 36), 25, 80, "出生间距"),
                               cap=integer(cfg.get("cap", 100), 5, 500, "人口上限"),
                               interval=3, hz=2)
        width, height = extent(settings, book)
        if width * height > BUDGET.cells:
            raise ValueError(f"地图 {width}×{height} 共 {width * height} 格，超过上限 {BUDGET.cells} 格。"
                             "请减少席位或缩小出生间距")
        world, controllers = match.setup(settings, seed=seed, rules=rules, book=book, reverse=reverse)
    BUDGET.grid(world.grid.width, world.grid.height)
    if preview:
        # Use the exact starting world. Never bind or run a local script during configuration.
        from ..viewer import frame
        view = frame(world, None)["views"]["ref"]
        detail = {}
        if fixed is not None:
            from ..maps.library import features
            detail = features(fixed, reverse)
        return dict(rows=list(world.grid.rows), forest=view.get("forest", []), **detail,
                    resources=[(n["kind"], n["pos"]) for n in view["nodes"] if "species" not in n],
                    **({"wildlife": [(a["species"], a["behavior"], a["pos"]) for a in view["wildlife"]]}
                       if "wildlife" in view else {}),
                    civs=[world.players[k].slot.civ for k in sorted(world.players)],
                    spawns=[(u["owner"], u["pos"]) for u in view["units"] if u["kind"] == book["base"]],
                    rules=rules.fingerprint)
    periods, identities = {}, {}
    for k, seat in enumerate(seats, 1):
        if seat["ai"] == "builtin":
            periods[k] = int(DIFFICULTIES[seat["difficulty"]][1] * world.hz)
        else:
            layout = {}
            package = scripts[seat["ai"]]
            if fixed is not None:
                from ..maps.health import bind_catalog
                package = bind_catalog(package, rules, world.rules)
                layout = dict(public=public[k], map_tags=setup.tag_map(fixed),
                              resource_tag=setup.resource_tag(fixed))
            loaded = package.bind(settings, k, seat["difficulty"], world.rules,
                                  seed=seed, reverse=reverse, book=book, **layout)
            controllers[k], periods[k], identities[k] = loaded
    if fixed is not None:
        from ..maps import fog
        fog.refresh(world, controllers)
    return Scenario(cfg, mode, seats, seed, reverse, world, controllers,
                    periods, identities, settings,
                    catalog_rules=rules.fingerprint if fixed is not None and rules is not world.rules else "")
