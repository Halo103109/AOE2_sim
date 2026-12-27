"""Read the initial world only. No scenario AI, XS, victory trigger or replay body runs.

The optional readers run in a fresh interpreter. They receive the selected bytes,
never the path to the mod, the private library or an executable supplied by a map.
"""
from __future__ import annotations

import contextlib
from hashlib import sha256
from importlib import metadata, util
import io
import json
import math
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import zlib

PACKAGES = {".aoe2record": ("mgz", "1.8.51"), ".aoe2scenario": ("AoE2ScenarioParser", "0.9.9")}
MAX_BINARY = 64 * 1024**2
MAX_INFLATED = 128 * 1024**2
MAX_OUTPUT = 20 * 1024**2
MAX_OBJECTS = 60_000
MAX_CELLS = 250_000
# Version directories actually shipped with the pinned reader. In particular
# do not let it try to load an adjacent revision for an unknown scenario.
DE_SCENARIOS = {36, 37, *range(40, 50), 51, *range(53, 60)}


def dimensions(w, h):
    if not (type(w) is type(h) is int and 8 <= w <= 1024 and 8 <= h <= 1024 and w*h <= MAX_CELLS):
        raise ValueError("地图尺寸超出范围，最多 250000 格")


def _inflate(data):
    d = zlib.decompressobj(-15)
    plain = d.decompress(data, MAX_INFLATED + 1)
    if not d.eof or d.unconsumed_tail or len(plain) > MAX_INFLATED:
        raise ValueError("地图压缩数据不完整或解压后超过 128 MiB")
    return plain


def read_binary(data, ext, *, timeout=60):
    if not data or len(data) > MAX_BINARY:
        raise ValueError("所选文件为空或超过 64 MiB")
    package, version = PACKAGES[ext]
    spec = util.find_spec(package)
    if not spec or not spec.origin:
        raise ValueError(f"读取 {ext} 需要安装 {package}=={version}")
    # -I ignores cwd, user site and PYTHONPATH. Only the installed parser's
    # directory is added (also supports an explicit, isolated pip --target).
    cmd = [sys.executable, "-I", "-B", "-X", "utf8", str(Path(__file__).resolve()),
           ext, str(Path(spec.origin).resolve().parents[1])]
    try:
        with tempfile.TemporaryDirectory() as root:
            done = subprocess.run(cmd, input=data, cwd=root, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, timeout=timeout, check=False,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise ValueError("解析超时，已停止子进程") from None
    if done.returncode or not done.stdout or len(done.stdout) > MAX_OUTPUT:
        raise ValueError("解析器未完成，输入损坏、格式不兼容或超过解析预算")
    result = json.loads(done.stdout)
    if "error" in result:
        raise ValueError(result["error"])
    result["source"]["sha256"] = sha256(data).hexdigest()
    return result


def _limit_worker():
    # Limit common hostile allocations as well as the parent wall-time limit.
    limit = 1024**3
    if os.name == "posix":
        import resource
        if hasattr(resource, "RLIMIT_AS") and sys.platform != "darwin":
            resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
    elif os.name == "nt":
        import ctypes
        from ctypes import wintypes as wt

        class Basic(ctypes.Structure):
            _fields_ = [("user", ctypes.c_int64), ("job", ctypes.c_int64), ("flags", wt.DWORD),
                        ("min_ws", ctypes.c_size_t), ("max_ws", ctypes.c_size_t), ("active", wt.DWORD),
                        ("affinity", ctypes.c_size_t), ("priority", wt.DWORD), ("schedule", wt.DWORD)]

        class Limits(ctypes.Structure):
            _fields_ = [("basic", Basic), ("io", ctypes.c_uint64 * 6), ("process_mem", ctypes.c_size_t),
                        ("job_mem", ctypes.c_size_t), ("peak", ctypes.c_size_t * 2)]

        api = ctypes.WinDLL("kernel32", use_last_error=True)
        api.CreateJobObjectW.restype = wt.HANDLE
        api.GetCurrentProcess.restype = wt.HANDLE
        api.SetInformationJobObject.argtypes = (wt.HANDLE, wt.INT, wt.LPVOID, wt.DWORD)
        api.AssignProcessToJobObject.argtypes = (wt.HANDLE, wt.HANDLE)
        job = api.CreateJobObjectW(None, None)
        info = Limits()
        info.basic.flags = 0x100  # JOB_OBJECT_LIMIT_PROCESS_MEMORY
        info.process_mem = limit
        if not (job and api.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))
                and api.AssignProcessToJobObject(job, api.GetCurrentProcess())):
            raise ValueError("无法为解析器设置独立内存上限")


def _lobby_seed(stream, parser, count, version, save):
    """Optional recording tail. Do not retain chat, file names, or player details."""
    # The points section follows the last player. Match mgz 1.8.51's
    # parse_players alignment without having to decode all players twice.
    marker = b"\x66\x66\x06\x40" if save >= 61.5 else b"\x00\x00\x00@"
    offset = stream.getvalue().find(marker, stream.tell())
    if offset == -1:
        return None
    try:
        stream.seek(offset)
        for _ in range(count):
            _, entries = struct.unpack("<fi", stream.read(8))
            if not 0 <= entries <= 100_000:
                return None
            stream.seek(5 + entries*44, 1)
            points, = struct.unpack("<i", stream.read(4))
            if not 0 <= points <= 100_000:
                return None
            stream.seek(8 + points*32, 1)
        parser.parse_scenario(stream, count, version, save)
        return parser.parse_lobby(stream, version, save)["seed"]
    except (struct.error, ValueError, KeyError, IndexError, AttributeError, AssertionError, OverflowError):
        return None


# DE 67.2+ inserted a length-prefixed field per seat and eight bytes
# between the settings and AI metadata. Read only observed versions.
# Format notes: https://github.com/happyleavesaoc/aoc-mgz/pull/147
RECENT_DE = {67.2, 68.0, 68.9}


def _de_options(stream, parser, version, save):
    if save < 67:
        return parser.parse_de(stream, version, save)
    if save not in RECENT_DE:
        raise ValueError(f"尚未核对 DE 录像格式 {save}，不会按旧格式读取")
    # Present a view of just the DE settings to the pinned mgz reader. The
    # original stream, map, object table and lobby are never rewritten.
    src = stream.getbuffer()
    start = stream.tell()
    top = min(len(src), start + 8 * 1024**2)

    def uint(pos):
        if pos + 4 > top:
            raise ValueError("录像设置不完整")
        return struct.unpack_from("<I", src, pos)[0]

    def field(pos):
        if pos+4 > top or src[pos:pos+2] != b"\x60\x0a":
            raise ValueError("新版录像的席位文本字段未对齐")
        end = pos + 4 + struct.unpack_from("<H", src, pos+2)[0]
        if end > top:
            raise ValueError("新版录像的席位文本字段不完整")
        return end

    # First 24 bytes include the DLC count. 106 bytes of fixed settings
    # follow the list. There are 8 records including the vacant seats.
    n = uint(start+20)
    if n > 1024:
        raise ValueError("录像的内容包数量异常")
    pos = start + 24 + 4*n + 106
    compact = io.BytesIO()
    prev = start
    for _ in range(8):
        choices = uint(pos+24)
        if choices > 1024:
            raise ValueError("录像的文明选择表过大")
        pos = field(pos + 28 + 4*choices) + 1
        for _ in range(3):
            pos = field(pos)
        pos += 30  # type, ids and flags, ending with the slot's reserved word
        compact.write(src[prev:pos])
        prev = pos = field(pos)  # do not decode or retain the extra string
    seats_end = compact.tell()
    compact.write(src[prev:top])
    compact.seek(0)
    de = parser.parse_de(compact, version, save)
    end = prev + compact.tell() - seats_end + 8
    if not prev < end <= top:
        raise ValueError("录像设置过大或结构不完整")
    stream.seek(end)
    return de


def _recent_lobby_seed(stream, de, width, save):
    """Validate the modern lobby tail. Do not accept a zero from a missing marker.

    In 67.2, 68.0 and 68.9 the settings revisions are 4.7, 4.9 and 5.0.
    Their variable section (much larger in 68.9) precedes a lobby containing
    the same size, cap, visibility and locked-team flag as the opening.
    Only the lengths of the chat entries are needed. Never decode their text.
    """
    raw = stream.getvalue()
    floor = max(stream.tell(), len(raw) - 8 * 1024**2)
    revision = {67.2: 4.7, 68.0: 4.9, 68.9: 5.0}[save]
    anchor = raw.find(struct.pack("<d", revision), floor)
    if anchor == -1:
        return None
    # 24 trailing bytes in all three tested revisions follow the signed seed.
    stop = len(raw)-28
    signature = struct.pack("<II", width, de["population_limit"])
    begin = anchor + 8 + 60
    valid = 0
    for _ in range(64):
        hit = raw.find(signature, begin, stop)
        if hit < 0:
            break
        begin = hit+1
        if (hit+24 > stop or struct.unpack_from("<I", raw, hit-8)[0] != de["visibility_id"]
                or raw[hit+9] != int(de["lock_teams"])):
            continue
        entries = struct.unpack_from("<I", raw, hit+20)[0]
        if entries > 4096:
            continue
        pos = hit+24
        for _ in range(entries):
            if pos+4 > stop:
                break
            pos += 4 + struct.unpack_from("<I", raw, pos)[0]
        else:
            valid += pos == stop
    else:
        return None  # too many candidate matches
    return struct.unpack_from("<i", raw, stop)[0] if valid == 1 else None


def _record(data):
    from mgz.fast import header as h
    size, = struct.unpack_from("<I", data)
    if not 8 < size <= len(data)-4:
        raise ValueError("录像头长度无效")
    raw = _inflate(data[8:size])
    stream = io.BytesIO(raw)
    version, _, save, _ = h.parse_version(stream, io.BytesIO(data[size:size+4]))
    if version is not h.Version.DE or not math.isfinite(save) or save < 37:
        raise ValueError("目前仅解析 DE 37 及以上格式的录像头")
    de = _de_options(stream, h, version, save)
    _, count = h.parse_metadata(stream, save)
    if not 2 <= count <= 9:
        raise ValueError("录像应当包含 1 到 8 个活动席位")
    w, height, zones = struct.unpack_from("<III", raw, stream.tell()+8)
    dimensions(w, height)
    if zones > 256:
        raise ValueError("录像地图分区过多")
    terrain = h.parse_map(stream, version, save)
    if terrain["restore_time"]:
        raise ValueError("续存录像不是初始开局，拒绝按新开局导入")
    if terrain["dimension"] != w or len(terrain["tiles"]) != w * height:
        raise ValueError("录像头地图格数不一致")
    # Do not require mgz's later scenario/lobby or action decoder. The initial
    # player and map sections precede them, even in a recorded custom scenario.
    gaia = raw.find(b"\x05\x00Gaia\x00", stream.tell())
    rep = count if save >= 61.5 else 9
    offset = gaia - count - 7 - rep * 4
    if offset < stream.tell():
        raise ValueError("找不到录像的中立阵营")
    stream.seek(offset)
    options = {x["number"]: x for x in de["players"] if x["number"] > 0}
    slots, objects = [], []
    for owner in range(count):
        start = stream.tell()
        # mgz skips the resource table. DE stores food/wood/stone/gold as
        # little-endian floats. Sim's order is food/wood/gold/stone.
        pos = start + 2 + count + rep*4 + 5
        length, = struct.unpack_from("<h", raw, pos)
        pos += 3 + length
        entries, = struct.unpack_from("<I", raw, pos)
        if not 1 <= length <= 8192 or not 4 <= entries <= 4096:
            raise ValueError("录像席位或初始库存表长度异常")
        food, wood, stone, gold = struct.unpack_from("<4f", raw, pos + 5)
        player, _ = h.parse_player(stream, owner, count, save)
        if owner:
            opt = options.get(owner, {})
            slots.append(dict(id=owner, team=opt.get("team_id"), diplomacy=player["diplomacy"][:count],
                              civ=opt.get("civilization_id") or player["civilization_id"],
                              stock=[food, wood, gold, stone], cap=de["population_limit"],
                              age=de["starting_age_id"] + 1))
        # Recover actual object resource amounts instead of assigning a
        # standard value to each tile. Match both instance and exact pose.
        matches = {}
        for found in h.REGEXES[owner].finditer(raw, start, stream.tell()):
            p = found.start()
            # The static object prefix also records health, garrison link,
            # completion status and a facet. A cliff's position alone does
            # not tell us which adjacent piece the path should connect to.
            (unit_class, kind, inside, hp, state, ident, facet,
             x, y, z, resource, amount) = struct.unpack_from("<BxH2xifB3xIBfff8xhf", raw, p)
            key = (ident, kind, x, y)
            if key in matches:
                raise ValueError("录像对象记录不唯一")
            matches[key] = (z, resource, amount, unit_class, inside, hp, state, facet)
        for row in player["objects"]:
            if len(objects) >= MAX_OBJECTS:
                raise ValueError("地图对象过多")
            x, y = row["position"]["x"], row["position"]["y"]
            ident, kind = row["instance_id"], row["object_id"]
            z, resource, amount, unit_class, inside, hp, state, facet = matches.pop((ident, kind, x, y))
            objects.append(dict(owner=owner, id=kind, ref=ident, pos=[x, y], z=z,
                                classId=unit_class, garrison=inside, hp=hp, status=state, facet=facet,
                                resource=resource, amount=amount, group=row["index"]))
    seed = (_recent_lobby_seed(stream, de, w, save) if save in RECENT_DE
            else _lobby_seed(stream, h, count, version, save))
    return dict(source=dict(format="aoe2record", version=str(save), build=de["build"], seed=seed,
                            **({"headerAdapter": "de-67-68.v1"} if save in RECENT_DE else {}),
                            mapId=de["rms_map_id"], headerOnly=True, visible=terrain["all_visible"],
                            custom=bool(de.get("rms_mod_id")), startingResources=de["starting_resources_id"],
                            reveal=de["visibility_id"], victory=de["victory_type_id"],
                            ageLimit=de["ending_age_id"], allTechs=de["all_technologies"],
                            treaty=de["treaty_length"], turbo=de["turbo_enabled"],
                            sharedExploration=de["shared_exploration"]),
                # Generation inputs only. The fixed layout has already been
                # placed, so do not change its source, fingerprint or seats.
                recordingLobby=dict(teamPositions=de.get("team_positions"),
                                    teamTogether=de.get("team_together"), lockTeams=de.get("lock_teams")),
                width=w, height=height, tiles=[[a & 255, b] for a, b in terrain["tiles"]],
                players=slots, objects=objects)


def _scenario(data):
    from AoE2ScenarioParser.exceptions.asp_exceptions import UnsupportedVersionError
    from AoE2ScenarioParser.scenarios import aoe2_scenario
    from AoE2ScenarioParser.scenarios.aoe2_de_scenario import AoE2DEScenario
    if not (data[:2] == b"1." and len(data) >= 4 and data[2:4].isdigit() and int(data[2:4]) in DE_SCENARIOS):
        raise ValueError("不支持此场景版本，允许 DE 1.36、1.37、1.40–1.49、1.51、1.53–1.59")
    # Private hook is confined to this short-lived, pinned parser process.
    aoe2_scenario._decompress_bytes = _inflate
    path = Path("selected.aoe2scenario")
    path.write_bytes(data)
    try:
        scene = AoE2DEScenario.from_file(str(path))
    except UnsupportedVersionError:
        # A 1.54 header alone cannot identify the trigger data layout.
        suffix = "（读取器要求触发器数据版本至少 4.1）" if data[:4] == b"1.54" else ""
        raise ValueError(f"场景 {data[:4].decode()} 的内部版本未获支持{suffix}") from None
    grid = scene.map_manager
    w, h = grid.map_width, grid.map_height
    dimensions(w, h)
    tiles = [None] * (w * h)
    layers = []
    for cell in grid.terrain:
        if not (0 <= cell.x < w and 0 <= cell.y < h):
            raise ValueError("场景地形坐标越界")
        index = cell.y*w+cell.x
        if tiles[index] is not None:
            raise ValueError("重复地形格")
        tiles[index] = [int(cell.terrain_id), cell.elevation]
        # DE stores a signed secondary layer, separate from base terrain
        # and height. Preserve the exact cell even for unknown layers.
        if cell.layer != -1:
            layers.append([cell.x, cell.y, cell.layer])
    if None in tiles:
        raise ValueError("场景地形不完整")
    slots = []
    for p in scene.player_manager.players:
        if not p.player_id or not p.active:
            continue
        civ = getattr(p.civilization, "name", p.civilization)
        slots.append(dict(id=int(p.player_id), team=None, diplomacy=list(p.diplomacy or []),
                          civ=str(civ).lower(), age=int(p.starting_age)-1,
                          stock=[p.food, p.wood, p.gold, p.stone], cap=p.population_cap,
                          restrictions=bool(p.disabled_buildings or p.disabled_techs or p.disabled_units)))
    minor = int(data[2:4])
    objects = []
    for obj in scene.unit_manager.get_all_units():
        if len(objects) >= MAX_OBJECTS:
            raise ValueError("地图对象过多")
        objects.append(dict(owner=int(obj.player), id=int(obj.unit_const), ref=obj.reference_id,
                            pos=[obj.x, obj.y], z=obj.z, garrison=obj.garrisoned_in_id,
                            status=obj.status, rotation=obj.rotation))
        if obj.initial_animation_frame:
            objects[-1]["initialFrame"] = obj.initial_animation_frame
        # Reading an unsupported attribute raises even when the parser's
        # constructor has a default. Follow the pinned reader's field gates.
        if minor >= 59 and obj.capture_flag != -1:
            objects[-1]["captureFlag"] = int(obj.capture_flag)
        if (minor >= 54 and obj.caption_string_id != -1) or (minor >= 55 and obj.caption_string):
            # Do not retain scenario text or render it as a UI label.
            objects[-1]["hasCaption"] = True
    # Only read the flag, not the referenced path or external XS file.
    external = bool(minor >= 40 and scene.xs_manager.script_name)
    return dict(source=dict(format="aoe2scenario", version=str(scene.scenario_version),
                            build=None, triggers=len(scene.trigger_manager.triggers), externalXS=external),
                width=w, height=h, tiles=tiles, terrainLayers=layers, players=slots, objects=objects)


def _local_only(event, args):
    """The parser has no reason to launch a validator or contact another process."""
    if event in {"subprocess.Popen", "os.system", "os.startfile", "os.exec", "os.posix_spawn",
                 "os.fork", "socket.connect", "socket.bind", "socket.getaddrinfo", "socket.sendto"}:
        raise PermissionError("地图读取不允许启动外部程序或联网")


def _worker():
    ext, packages = sys.argv[1:]
    package, version = PACKAGES[ext]
    sys.path.insert(0, packages)
    try:
        _limit_worker()
        if metadata.version(package) != version:
            raise ValueError(f"解析器版本不匹配，需要 {package}=={version}")
        data = sys.stdin.buffer.read(MAX_BINARY+1)
        if len(data) > MAX_BINARY:
            raise ValueError("文件超出大小限制")
        sys.addaudithook(_local_only)
        with open(os.devnull, "w") as null, contextlib.redirect_stdout(null):
            result = _record(data) if ext == ".aoe2record" else _scenario(data)
        result["source"]["parser"] = f"{package} {version}"
        payload = json.dumps(result, separators=(",", ":"), allow_nan=False)
        if len(payload) > MAX_OUTPUT:
            raise ValueError("解析输出过大")
    except Exception as exc:
        reason = str(exc)[:200] if isinstance(exc, ValueError) else type(exc).__name__
        payload = json.dumps({"error": f"读取 {ext} 失败，{reason}"})
    sys.stdout.write(payload)


if __name__ == "__main__":
    _worker()
