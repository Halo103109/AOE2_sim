"""Run a two-controller crossover on one imported map, then independently replay both suffixes.

Requires the simulator, a compatible profile and,
for non-builtin controllers, an explicitly trusted local registry. No network.
"""

from __future__ import annotations
import argparse
import csv
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile


def require(condition, message):
    if not condition:
        raise ValueError(message)


def arguments(argv=None):
    ap = argparse.ArgumentParser(description="同图换边与跨进程重推，只用于本机诊断。")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--file", type=Path, help="本机 .aoe2scenario、.aoe2record 或 .rms 文件")
    src.add_argument("--map-id", help="已导入的布局指纹，配合 --library 使用")
    ap.add_argument("--library", type=Path, help="原 Studio 数据目录，只读已选择的布局")
    ap.add_argument("--output-root", type=Path, help="输出父目录，每次自动创建全新子目录")
    ap.add_argument("--base-terrain", action="store_true", help="仅限已确认采用基础通行的场景")
    ap.add_argument("--dependency", action="append", default=[], metavar="NAME=FILE")
    ap.add_argument("--map-seed", type=int)
    ap.add_argument("--players", type=int)
    ap.add_argument("--size", type=int)
    ap.add_argument("--teams")
    ap.add_argument("--no-team-positions", action="store_true", help="仅 RMS 关闭固定队伍位置。保留同盟关系")
    ap.add_argument("--editor-order", action="store_true", help="仅 RMS 试用编辑器样本的对象登记顺序")
    ap.add_argument("--civs", help="按原始席位顺序列出文明，用逗号分隔。其余席位可留空")
    ap.add_argument("--ai", required=True, help="两位控制器的注册名，例如 immortal,builtin")
    ap.add_argument("--strategies", help="这两席的内置策略，参见本机配置的 plans")
    ap.add_argument("--food-scout", help="缺食侦察的内置 AI 席号，例如 1,3，换边前指定")
    ap.add_argument("--wood-scout", help="缺木侦察的内置 AI 席号，例如 2，换边前指定")
    ap.add_argument("--seats", help="以逗号分隔的两个席号，默认首席和末席")
    ap.add_argument("--seed", type=int, default=771, help="对局种子，独立于地图种子")
    ap.add_argument("--ticks", type=int, default=240)
    ap.add_argument("--limit-s", type=int, default=3000)
    ap.add_argument("--checkpoint", type=int, help="指定绝对拍，默认短局中间拍，长局取前半段 2 的幂")
    ap.add_argument("--reverse", action="store_true", help="两场都使用同一水平镜像，默认保持原图")
    ap.add_argument("--ack-diagnostic", action="store_true", help="已检查诊断差异。省略时只导入并核查")
    a = ap.parse_args(argv)
    require((a.map_id is not None) == (a.library is not None), "--map-id 和 --library 需要一起使用")
    extension = a.file.suffix.lower() if a.file else None
    if extension != ".rms":
        require(
            not a.dependency and not a.no_team_positions and not a.editor_order
            and all(x is None for x in (a.map_seed, a.players, a.size, a.teams)),
            "仅 RMS 接受地图种子、人数、尺寸、队伍、固定队伍位置、登记顺序和依赖",
        )
    require(not a.base_terrain or extension == ".aoe2scenario", "--base-terrain 仅限场景导入")
    require(2 <= a.ticks <= a.limit_s * 2, "拍数至少为 2，且不能超过对局时限")
    mid = a.ticks // 2
    if a.checkpoint is None:
        a.checkpoint = mid if a.ticks <= 256 else 1 << (mid.bit_length() - 1)
    require(0 < a.checkpoint < a.ticks, "恢复点需要位于开局和终点之间")
    return a


def pair(raw):
    items = [s.strip() for s in raw.split(",")]
    require(len(items) == 2 and all(items), "请用逗号分隔两个非空值")
    return items


def write_json(p, value):
    p.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf8")


def spreadsheet(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def is_link(p):
    item = p.lstat()
    return stat.S_ISLNK(item.st_mode) or bool(getattr(item, "st_file_attributes", 0) & 1024)


def acquire(args, dest, cli):
    if args.map_id is not None:
        identity = args.map_id
        require(re.fullmatch("[a-f0-9]{64}", identity), "需要完整的小写地图指纹")
        old = args.library / "maps" / (identity + ".json")
        require(
            all(not is_link(x) for x in (args.library, old.parent, old)) and old.is_file(),
            "不读取链接或非普通地图库文件",
        )
        require(old.stat().st_size <= 64 * 1024**2, "地图库文件过大")
        (dest / "maps").mkdir()
        shutil.copyfile(old, dest / "maps" / old.name)
        card = cli("card", "inspect", identity)
        require(card["id"] == identity, "指纹与所选地图不符")
    else:
        options = []
        for name, value in [
            ("seed", args.map_seed),
            ("players", args.players),
            ("size", args.size),
            ("teams", args.teams),
        ]:
            if value is not None:
                options.extend(["--" + name, value])
        if args.no_team_positions:
            options.append("--no-team-positions")
        if args.editor_order:
            options.append("--editor-order")
        for dep in args.dependency:
            options.extend(["--dependency", dep])
        if args.base_terrain:
            options.append("--base-terrain")
        card = cli("card", "import", args.file, *options)

    return card


def scout_ids(value, ai_order):
    if value is None:
        return []
    try:
        ids = [int(x) for x in value.split(",")]
    except ValueError:
        raise ValueError("侦察席号需要以逗号分隔") from None
    ais = ai_order.split(",")
    require(len(set(ids)) == len(ids) and all(1 <= k <= len(ais) for k in ids), "侦察席号重复或越界")
    require(all(ais[k - 1] == "builtin" for k in ids), "侦察策略只适用于内置 AI")
    return ids


def verify_swap(a, b, identity, ai_order, seats, u, v):
    require(a["mapKey"] == b["mapKey"] == identity, "地图指纹不同")
    require(a["trainingEligible"] is False and b["trainingEligible"] is False, "缺少诊断标记")
    require(a.get("effectiveRules") == b.get("effectiveRules"), "换边后生效规则不同")
    for field in ("initial", "simulationSeed", "reverse", "rules", "resourceOrder"):
        require(a[field] == b[field], "初始条件不一致 " + field)
    require(len(a["players"]) == len(b["players"]) == seats, "席位数不符")
    for i in range(1, seats + 1):
        before = a["players"][str(i)]
        after = b["players"][str(i)]
        for key in ("civ", "team", "initialView"):
            require(before[key] == after[key], "同席初始信息变化 " + str(i) + " " + key)
        changed = v if i == u else u if i == v else i
        peer = b["players"][str(changed)]
        require(before["ai"] == ai_order.split(",")[i - 1], "原席控制器不符")
        for key in ("ai", "strategy", "woodScout", "foodScout"):
            require(before[key] == peer[key], "换边后决策配置不符 " + key)

    def controls(x):
        return x["ai"], x["strategy"], x["woodScout"], x["foodScout"]

    require(
        controls(a["players"][str(u)]) != controls(a["players"][str(v)]), "两位控制器与策略完全相同，无法比较"
    )


def ledger_columns(player):
    """Player.totals contains only posted transactions. Preserve the raw ledger for replay checks."""
    totals = player["totals"]
    require(isinstance(totals, dict), "缺少资源账本")
    data = {k: totals.get(k, [0] * 4) for k in ("collected", "delivered", "spent", "lost")}
    data["cargo"] = player["cargo"]
    for label, values in data.items():
        require(isinstance(values, list) and len(values) == 4
                and all(type(v) is int and v >= 0 for v in values), "资源记录无效 " + label)
    for c, d, h, lost in zip(data["collected"], data["delivered"], data["cargo"], data["lost"]):
        require(c == d + h + lost, "采集、交付、携带和损失不平衡")
    return data


def verify_recovery(first, again, label):
    require(first["trainingEligible"] is False and again["trainingEligible"] is False, "检测到用途不一致")
    require(first.get("effectiveRules") == again.get("effectiveRules"), label + " 恢复后生效规则不同")
    require(first["eventsAfterTick"] == again["fromTick"], label + " 恢复起拍不同")
    # Older paired reports did not contain this field. Never compare the
    # parent's whole interval against the child's shorter interval.
    if "checkedBlocks" in first or "checkedBlocks" in again:
        require(isinstance(first.get("checkedBlocks"), dict)
                and first["checkedBlocks"] == again.get("checkedBlocks"), label + " 恢复后受阻记录不同")
    if "checkedMovement" in first or "checkedMovement" in again:
        tail = first.get("checkedMovement")
        require(isinstance(tail, dict) and tail == again.get("checkedMovement")
                and set(tail) == set(again["players"]), label + " 恢复后移动统计不同")
        for seat, player in again["players"].items():
            require(isinstance(tail[seat], dict) and tail[seat] == player.get("interval", {}).get("movement"),
                    label + " 恢复段移动统计与席位不同")
    require(set(first["players"]) == set(again["players"]), label + " 恢复后席位编号不同")
    for key in (
        "initial",
        "mapKey",
        "rules",
        "simulationSeed",
        "tick",
        "outcome",
        "checksum",
        "orderedEvents",
        "events",
        "eventsAfterTick",
        "eventsChecked",
        "state",
        "resourceOrder",
    ):
        require(first[key] == again[key], label + " 恢复后不一致 " + key)
    for seat, player in first["players"].items():
        for key in (
            "ai",
            "strategy",
            "civ",
            "team",
            "script",
            "age",
            "orders",
            "decisions",
            "units",
            "woodScout",
            "foodScout",
            "stock",
            "totals",
            "cargo",
            "explored",
            "knownTrees",
            "rejected",
            "approximateCalls",
        ):
            require(player[key] == again["players"][seat][key], label + " 恢复不一致 " + seat + " " + key)


def run(args):
    ais = pair(args.ai)
    strategies = pair(args.strategies) if args.strategies else ["", ""]
    default = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "AOE2Sim" / "map-duels"
    root = (args.output_root or default).absolute()
    root.mkdir(parents=True, exist_ok=True)
    dest = Path(tempfile.mkdtemp(prefix="diagnostic-", dir=root))
    print("本机诊断目录", dest, flush=True)
    env = dict(os.environ, AOE2_DATA_DIR=str(dest), PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")
    prefix = [sys.executable]
    if sys.flags.isolated:
        prefix.append("-I")
    prefix += ["-B", "-X", "utf8", "-m", "sim.maps", "--data-dir", str(dest)]
    if not args.ack_diagnostic or all(x == "builtin" for x in ais):
        prefix += ["--builtin-only"]
    else:
        require(
            bool(env.get("AOE2_STUDIO_AI")),
            "请将 AOE2_STUDIO_AI 指向本机已信任的 AI 登记文件。不会用默认 AI 代替",
        )

    def cli(label, *argv):
        result = subprocess.run(
            prefix + [str(v) for v in argv],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            shell=False,
        )
        if result.returncode:
            raise ValueError(label + " 失败\n" + result.stderr.decode("utf8", errors="replace")[-1000:])
        obj = json.loads(result.stdout)
        require(obj.get("trainingEligible") is False, label + " 缺少禁训标志")
        write_json(dest / (label + ".json"), obj)
        return obj

    card = acquire(args, dest, cli)
    identity = card["id"]
    seats = len(card["slots"])
    print(card["name"], "尺寸", card["width"], "×", card["height"], "席位", seats, "指纹", identity)
    print("差异分组", len(card.get("issues", [])), "详见 card.json")
    for d in card.get("issues", []):
        print(d.get("level"), d.get("code"), d.get("count"), d.get("message"))
    if card["blocked"]:
        raise ValueError("地图含未支持的开局内容。未运行对局")
    metrics = cli("metrics", "metrics", identity)
    require(not metrics["blocked"] and metrics["id"] == identity, "无法核对地图开局")
    if not args.ack_diagnostic:
        print("仅完成导入和地图核查。确认用途后加 --ack-diagnostic 再运行")
        return

    u, v = map(int, pair(args.seats)) if args.seats else (1, seats)
    require(1 <= u <= seats and 1 <= v <= seats and u != v, "需要两个不同的有效席号")

    def spread(items, rest):
        values = [rest] * seats
        values[u - 1], values[v - 1] = items
        return ",".join(values)

    ai_order = spread(ais, "builtin")
    other = []
    food = scout_ids(args.food_scout, ai_order)
    wood = scout_ids(args.wood_scout, ai_order)
    for option, ids in [("--food-scout", food), ("--wood-scout", wood)]:
        if ids:
            other += [option, ",".join(map(str, ids))]
    if args.strategies:
        other += ["--strategy", spread(strategies, "")]
    if args.civs is not None:
        other += ["--civs", args.civs]
    if args.reverse:
        other.append("--reverse")
    require(
        (ais[0], strategies[0], u in food, u in wood) != (ais[1], strategies[1], v in food, v in wood),
        "请选择两个不同的 AI 或两种不同的内置策略",
    )
    common = [
        "play",
        identity,
        "--ai",
        ai_order,
        "--seed",
        args.seed,
        "--ticks",
        args.ticks,
        "--limit-s",
        args.limit_s,
        "--checkpoint",
        args.checkpoint,
        "--ack-diagnostic",
        "--save",
        *other,
    ]
    print("正向", u, ais[0], v, ais[1], flush=True)
    a = cli("forward", *common)
    print("换边", u, ais[1], v, ais[0], flush=True)
    b = cli("swapped", *common, "--swap", f"{u},{v}")
    verify_swap(a, b, identity, ai_order, seats, u, v)
    for k, p in a["players"].items():
        require(p["foodScout"] is (int(k) in food) and p["woodScout"] is (int(k) in wood),
                "正向侦察策略未按要求启用")
    rows = []
    within = {}
    for tag, label, first in [("forward", "正向", a), ("swapped", "换边", b)]:
        print(label, "回放", first["replay"], "复算自第", args.checkpoint, "拍", flush=True)
        require(bool(re.fullmatch(r"[0-9A-Za-z-]+\.json\.gz", first["replay"] or "")), "回放文件名异常")
        tape = dest / "simulations" / "studio" / first["replay"]
        point = tape.with_name(tape.name.removesuffix(".json.gz") + ".points")
        require(tape.is_file() and point.is_file() and point.stat().st_size > 0, "回放和恢复点未配对")
        require(
            args.checkpoint in first["points"] and first["tick"] > args.checkpoint,
            "恢复点未保留或提前终局。可选更早的 --checkpoint",
        )
        again = cli(
            tag + "-resumed",
            "resume",
            first["replay"],
            "--from-tick",
            args.checkpoint,
            "--ticks",
            first["tick"] - args.checkpoint,
            "--ack-diagnostic",
        )
        verify_recovery(first, again, label)
        for seat, player in first["players"].items():
            data = ledger_columns(player)
            blocked = player["interval"]["blocked"]
            motion = player["interval"]["movement"]
            rows.append(
                [
                    label,
                    seat,
                    player["civ"],
                    player["ai"],
                    player["strategy"],
                    int(player["foodScout"]),
                    int(player["woodScout"]),
                    first["seconds"],
                    player["age"],
                    player["orders"],
                    player["rejected"],
                    player["moved"],
                    player["distance"],
                    motion["units"]["orders"],
                    motion["livestock"]["orders"],
                    motion["livestock"]["moved"],
                    motion["livestock"]["distance"],
                    player["explored"],
                    blocked["events"],
                    blocked["returning"],
                    blocked["byDestination"].get("knownTree", 0),
                    blocked["byDestination"].get("unexplored", 0),
                    blocked["byOrder"].get("newMove", 0),
                    blocked["byOrder"].get("samePointRetry", 0),
                    blocked["byOrder"].get("other", 0),
                    blocked["sharedMove"]["events"],
                    blocked["sharedMove"]["groups"],
                    blocked["sharedMove"]["maxActors"],
                    *data["collected"],
                    *data["delivered"],
                    *data["spent"],
                    *player["stock"],
                    *data["cargo"],
                    *data["lost"],
                    first["replay"],
                    first["eventsChecked"],
                    first["orderedEvents"],
                    first["state"],
                    "禁止训练",
                ]
            )
        within[tag] = dict(
            replay=first["replay"],
            outcome=first["outcome"],
            seconds=first["seconds"],
            eventsChecked=first["eventsChecked"],
            ordersMatched=True,
            ledgerMatched=True,
            stateMatched=True,
        )
    headers = [
        "方向",
        "席号",
        "文明",
        "控制器",
        "策略",
        "缺食侦察",
        "缺木侦察",
        "模拟秒",
        "最终时代",
        "命令",
        "拒绝",
        "移动实体",
        "移动距离",
        "单位移动命令",
        "家畜移动命令",
        "移动家畜",
        "家畜移动距离",
        "探索格",
        "受阻事件",
        "受阻前正在返程",
        "受阻目标为已知树格",
        "受阻目标未探索",
        "新移动命令受阻",
        "原移动目标重试受阻",
        "其余受阻",
        "多人同拍同点移动受阻",
        "多人同拍同点组数",
        "最大同点人数",
        *[t + r for t in ("采集", "交付", "支出", "库存", "携带", "损失") for r in ("食物", "木材", "黄金", "石料")],
        "回放",
        "复算事件数",
        "事件顺序摘要",
        "完整状态摘要",
        "用途",
    ]
    require(all(len(r) == len(headers) for r in rows), "账本列数错误")
    with (dest / "seats.csv").open("x", encoding="utf-8-sig", newline="") as fp:
        writer = csv.writer(fp)
        writer.writerow(headers)
        writer.writerows([spreadsheet(x) for x in row] for row in rows)
    write_json(
        dest / "verified.json",
        dict(
            schema="local-map-pair.v1",
            map=identity,
            initial=a["initial"],
            seed=args.seed,
            reverse=args.reverse,
            profiles=a["rules"],
            effectiveRules=a.get("effectiveRules", a["rules"]),
            pair=[u, v],
            seats=seats,
            ticks=args.ticks,
            limit=args.limit_s,
            point=args.checkpoint,
            controllers=ais,
            forwardFoodScouts=food,
            forwardWoodScouts=wood,
            outcomes=within,
            trainingEligible=False,
            deSeedParity="not_verified",
        ),
    )
    for tag, game in (("正向", a), ("换边", b)):
        for k in (u, v):
            info = game["players"][str(k)]
            print(
                tag, k, info["ai"], info["civ"], "交付", ledger_columns(info)["delivered"], "拒绝", info["rejected"]
            )
    print("两局均通过跨进程重推。相同开局的账本见 seats.csv。仅诊断，禁止训练")
    print("回放可使用原版本 Studio 的 --data-dir 打开", dest)


if __name__ == "__main__":
    try:
        run(arguments())
    except (ValueError, OSError, KeyError, TypeError) as exc:
        sys.exit("核验未完成  " + str(exc))
