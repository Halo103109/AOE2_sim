"""Loopback-only HTTP and WebSocket adapter.

No filesystem path comes from a browser. Replays use IDs, imported scripts arrive as bytes.
"""
from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

from aiohttp import WSMsgType, web

from ..converted import verified, TITLES, load_index, BOOK, WEAPONS
from .archive import Store, encoded, packed
from .catalog import catalog, local_names
from .imports import MAX_HEAD, MAX_UPLOAD, Conflict
from .repertoire import deeds
from .room import Room
from .scenes import DIFFICULTIES, build, wildlife_choice
from .weapons import describe

LOG = logging.getLogger(__name__)
OFF = "本次以 --builtin-only 启动，未启用外部 AI"
ASSETS = Path(__file__).with_name("static")
FILES = {"/": "index.html", "/studio.js": "studio.js", "/studio.css": "studio.css",
         "/notices.txt": "notices.txt"}
HEADERS = {"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store",
           "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY",
           "Content-Security-Policy": "default-src 'self'; connect-src 'self' ws://127.0.0.1:*; "
           "base-uri 'none'; frame-ancestors 'none'; object-src 'none'; style-src 'self' 'unsafe-inline'; "
           "img-src 'self' data: blob:"}


def response(data):
    return web.Response(body=data if isinstance(data, bytes) else encoded(data),
                        content_type="application/json", headers=HEADERS)


@web.middleware
async def local_only(req, handler):
    address = req.transport.get_extra_info("sockname")
    expected = f"127.0.0.1:{address[1]}"
    origin = req.headers.get("Origin")
    if (req.host != expected or req.remote != "127.0.0.1"
            or (origin is not None or req.path == "/control" or req.method == "POST") and origin != "http://" + expected):
        raise web.HTTPForbidden(text="Only the local Studio page may access this resource")
    return await handler(req)


async def page(req):
    file = FILES[req.path]
    mime = {".js": "text/javascript", ".css": "text/css", ".html": "text/html", ".txt": "text/plain"}[Path(file).suffix]
    return web.Response(body=(ASSETS / file).read_bytes(), content_type=mime,
                        charset="utf-8", headers=HEADERS)


def receipt(msg):
    """Number of the painted picture, or None if this is another message."""
    if msg.type != WSMsgType.TEXT or not msg.data.startswith('{"shown":') or len(msg.data) > 40:
        return None
    try:
        data = json.loads(msg.data)
    except ValueError:
        return None
    return data["shown"] if type(data["shown"]) is int and len(data) == 1 and data["shown"] >= 0 else None


async def serve_channel(req, room):
    if room.attached:
        raise web.HTTPConflict(text="已有一个控制端")
    ws = web.WebSocketResponse(max_msg_size=1024**2, heartbeat=30, compress=False)
    room.attached = True
    received = worker = sending = None
    # A page that sends receipts, {"shown": n}, is never more than ``room.window`` pictures behind.
    # Another client gets one whenever the socket has taken the last.
    pushed, shown = 0, None

    async def incoming():
        nonlocal shown
        while True:
            msg = await ws.receive()
            seen = receipt(msg)
            if seen is None:
                return msg
            shown = max(shown or 0, min(seen, pushed))

    def listen():
        room.waiting = False
        task = asyncio.create_task(incoming())
        # A running pulse stops after its current tick.
        task.add_done_callback(lambda _: setattr(room, "waiting", True))
        return task

    def turn(wanted, number):
        result = room.pulse(wanted=wanted)
        return None if result is None else packed(dict(result, push=number)).decode()

    def answer(payload):
        return packed(room.command(payload)).decode()

    async def step(method, *args):
        nonlocal worker
        # The HTTP handler may be cancelled when its peer disconnects. A Python
        # worker cannot be cancelled mid-step: retain the lease until it finishes.
        worker = asyncio.create_task(asyncio.to_thread(method, *args))
        return await asyncio.shield(worker)

    def release(done=None):
        if room.battle:
            room.battle.pause()
        room.attached = False
        if done is not None and not done.cancelled() and done.exception() is not None:
            LOG.warning("Disconnected Studio command failed: %s", type(done.exception()).__name__)

    try:
        await ws.prepare(req)
        await ws.send_str(encoded(room.message(meta=True)).decode())
        received = listen()
        while not ws.closed:
            b = room.battle
            running = b and b.running
            timeout = (None if not running else 0 if not b.speed or room.clock.pending >= 1
                       else min(.03, .5 / b.speed / b.world.hz))
            ready, _ = await asyncio.wait({received}, timeout=timeout)
            if not ready:
                if sending is not None and sending.done():
                    sending = sending.result()
                wanted = sending is None and (shown is None or pushed - shown < room.window)
                result = await step(turn, wanted, pushed + 1)
                if result is not None:
                    if sending is not None:
                        await sending       # the last picture of a run is always sent
                    pushed += 1
                    # The match goes on while a slow page takes this.
                    sending = asyncio.create_task(ws.send_str(result))
                continue
            msg = received.result()
            if msg.type != WSMsgType.TEXT:
                break
            payload = None
            try:
                payload = json.loads(msg.data)
                result = await step(answer, payload)
            except (KeyError, ValueError, TypeError, ArithmeticError, OSError, RecursionError) as exc:
                result = dict(type="error", message=str(exc)[:600] or "无效操作",
                              ack=payload.get("id") if isinstance(payload, dict) else None)
            except Exception:
                LOG.exception("Studio command failed")
                result = dict(type="error", message="指令失败，详情见本机服务日志",
                              ack=payload.get("id") if isinstance(payload, dict) else None)
            if sending is not None:
                sending = await sending
            await ws.send_str(result if isinstance(result, str) else encoded(result).decode())
            received = listen()
    except (ConnectionResetError, BrokenPipeError):
        # A closing browser can disappear between frame generation and the socket write.
        pass
    finally:
        # Do this before any await: cancellation during socket cleanup must
        # never leave an unowned room permanently locked against reconnects.
        if worker is not None and not worker.done():
            worker.add_done_callback(release)
        else:
            release()
        tasks = [task for task in (received, sending) if task is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    return ws


def script_rows(scripts, rules):
    return [dict(kind=k, label=ai.label, approximate=ai.approximate, gather=ai.gather,
                 playable=ai.choices(rules)) for k, ai in scripts.items()]


def metadata_for(mode, pair, scripts):
    rules = pair.rules
    verified(mode, rules, pair.options)
    info = catalog(rules, pair.options if mode == "match" else None)
    local_names(info, load_index(pair))
    systems = pair.options.get("systems") if mode == "match" else pair.options
    weapons, combat = describe(rules, systems)
    acts = deeds(rules, systems)
    for row in info["units"]:
        spec = rules.types[row["kind"]]
        row.update(weapons[row["kind"]])
        row.update(radius=spec.radius, dimensions=list(spec.dimensions) if spec.footprint else [0, 0],
                   accuracy=spec.accuracy, reload=spec.reload, windup=spec.windup,
                   projectile=spec.projectile, seconds=spec.seconds,
                   capacity=spec.capacity if spec.gathers else None, deeds=list(acts.get(row["kind"], ())))
    info.update(combat=combat, label=rules.label, rules=rules.fingerprint,
                mechanics=BOOK if mode == "match" else WEAPONS,
                provenance=TITLES[rules.fingerprint],
                levels=[dict(kind=k, label=name, seconds=t) for k, (name, t) in DIFFICULTIES.items()],
                scripts=script_rows(scripts, rules))
    if mode == "match":
        info["wildlife"] = wildlife_choice(pair)
    return info


async def upload(req):
    """The selected bytes, refused as soon as they exceed the budget."""
    limit = MAX_UPLOAD + MAX_HEAD
    body = bytearray()
    if (req.content_length or 0) <= limit:
        async for chunk in req.content.iter_chunked(1 << 16):
            body += chunk
            if len(body) > limit:
                break
        else:
            return bytes(body)
    raise ValueError(f"所选内容超过 {MAX_UPLOAD // 1024**2} MB")


def import_routes(app, room, library, refresh):
    """Manage external AIs. Every change needs the page's own Origin (see local_only)."""
    def guarded(action):
        async def handler(req):
            try:
                if library is None:
                    raise ValueError(OFF)
                return response(await action(req))
            except Conflict as exc:
                return web.json_response(dict(message=str(exc), conflict=dict(key=exc.key, label=exc.label)),
                                         status=409, headers=HEADERS)
            except (KeyError, ValueError, TypeError, ArithmeticError, OSError, RecursionError) as exc:
                return web.json_response(dict(message=str(exc)[:600] or "导入失败"), status=400, headers=HEADERS)
            except Exception:
                LOG.exception("Studio import failed")
                return web.json_response(dict(message="导入失败，详情见本机服务日志"), status=500, headers=HEADERS)
        return handler

    def idle():
        if room.battle:
            raise ValueError("正在演练，请先返回配置")

    async def data(req):
        doc = await req.json()
        if not isinstance(doc, dict):
            raise ValueError("导入请求格式错误")
        return doc

    async def listing(req):
        if library is None:
            return response(dict(enabled=False, reason=OFF, packages=[], civ_numbers=False, provenance=""))
        return response(await asyncio.to_thread(library.listing))

    async def select(req):
        idle()
        return await asyncio.to_thread(library.select, await upload(req))

    async def roots(req):
        doc = await data(req)
        return await asyncio.to_thread(library.roots, doc.get("token"), doc.get("entry"))

    async def check(req):
        idle()
        return await asyncio.to_thread(library.check, await data(req))

    def change(method, *args):
        # In one thread call, so a page that disconnects cannot leave a stale controller list.
        with library.lock:
            idle()
            result = method(*args)
            room.scripts = library.scripts()
            refresh()
        return dict(key=result)

    async def commit(req):
        return await asyncio.to_thread(change, library.commit, await data(req))

    async def remove(req):
        return await asyncio.to_thread(change, library.remove, (await data(req)).get("key"))

    async def cancel(req):
        # A change may be waiting for another Studio. Never wait for it in the event loop.
        await asyncio.to_thread(library.cancel, (await data(req)).get("token"))
        return {}

    app.router.add_get("/api/ai", listing)
    for name, action in dict(select=select, roots=roots, check=check, commit=commit,
                             remove=remove, cancel=cancel).items():
        app.router.add_post("/api/ai/" + name, guarded(action))


def map_routes(app, room, lock):
    """Accept user-selected files, never a path on the machine running Studio."""
    from ..maps.binary import MAX_BINARY

    def guard(action):
        async def handle(req):
            try:
                async with lock:
                    if room.battle:
                        raise ValueError("正在演练，请先返回配置")
                    result = await action(req)
                    if room.battle:
                        raise ValueError("已开始演练，请返回配置查看地图")
                    return response(result)
            except (KeyError, ValueError, TypeError, ArithmeticError, OSError, RecursionError) as exc:
                return web.json_response(dict(message=str(exc)[:600] or "无法读取地图"),
                                         status=400, headers=HEADERS)
        return handle

    async def listing(req):
        return await asyncio.to_thread(room.maps.listing)

    async def detail(req):
        return await asyncio.to_thread(room.maps.describe, req.match_info["identity"], detail=True)

    async def access(req):
        return await asyncio.to_thread(room.maps.worker_access, req.match_info["identity"])

    async def selected(req):
        from ..maps.library import filename
        name = filename(req.query.get("name"))
        rms = name.lower().endswith(".rms")
        allowed = {"name", "players", "size", "seed", "bundle", "teams", "teamPositions", "editorOrder"} if rms else {"name"}
        if name.lower().endswith(".aoe2scenario"):
            allowed.update(("baseTerrain", "amountsFrom"))
        if set(req.query) - allowed:
            raise ValueError("不支持的地图参数")
        if "baseTerrain" in req.query and req.query.getall("baseTerrain") != ["1"]:
            raise ValueError("基础地形选项无效")
        limit = 3 * 1024**2 if rms else MAX_BINARY
        data = bytearray()
        async for part in req.content.iter_chunked(65536):
            data.extend(part)
            if len(data) > limit:
                raise ValueError("地图文件超出上限")
        opts = {}
        if "baseTerrain" in req.query:
            opts["base_terrain"] = True
        if "amountsFrom" in req.query:
            from ..maps.library import IDENTITY
            if len(req.query.getall("amountsFrom")) != 1 or not IDENTITY.fullmatch(req.query["amountsFrom"]):
                raise ValueError("请选择一份地图库录像作为储量来源")
            opts["amounts_from"] = req.query["amountsFrom"]
        if rms:
            opts = {k: int(req.query[k]) for k in ("players", "size", "seed") if k in req.query}
            if "teamPositions" in req.query:
                if req.query.getall("teamPositions") not in (["0"], ["1"]):
                    raise ValueError("固定队伍位置选项无效")
                opts["team_positions"] = req.query["teamPositions"] == "1"
            if "editorOrder" in req.query:
                if req.query.getall("editorOrder") != ["1"]:
                    raise ValueError("编辑器登记顺序选项无效")
                opts["editor_order"] = True
            if "teams" in req.query:
                opts["teams"] = req.query["teams"]
            if req.query.get("bundle") == "1":
                import base64
                parts = json.loads(data)
                if not isinstance(parts, dict) or not 1 <= len(parts) <= 65 or name not in parts:
                    raise ValueError("RMS 依赖列表无效")
                data = base64.b64decode(parts.pop(name), validate=True)
                opts["dependencies"] = {k: base64.b64decode(v, validate=True) for k, v in parts.items()}
        return await asyncio.to_thread(room.maps.add, name, bytes(data), **opts)

    app.router.add_get("/api/maps", guard(listing))
    app.router.add_get("/api/maps/{identity}", guard(detail))
    app.router.add_get("/api/maps/{identity}/access", guard(access))
    app.router.add_post("/api/maps/import", guard(selected))


def application(profiles, data_dir=None, scripts=None, library=None):
    from ..maps.library import Library as MapLibrary
    room = Room(profiles, Store(data_dir), library.scripts() if library else scripts,
                MapLibrary(profiles["match"], data_dir))
    info = {mode: metadata_for(mode, profiles[mode], room.scripts) for mode in ("match", "arena")}

    def refresh():
        for mode, data in info.items():
            info[mode] = dict(data, scripts=script_rows(room.scripts, profiles[mode].rules))

    async def metadata(req):
        return response(info)

    preview_lock = asyncio.Lock()

    async def preview(req):
        try:
            config = await req.json()
            if not isinstance(config, dict) or config.get("mode") != "match":
                raise ValueError("请选择常规对局")
            async with preview_lock:
                if room.battle:
                    raise ValueError("正在演练，请先返回配置")
                options = {"maps": room.maps} if "mapKey" in config else {}
                data = await asyncio.to_thread(build, config, profiles["match"],
                                               scripts=room.scripts, preview=True, **options)
            return response(data)
        except (KeyError, ValueError, TypeError, ArithmeticError, OSError, RecursionError) as exc:
            return web.json_response({"message": str(exc)[:300]}, status=400, headers=HEADERS)

    async def archives(req):
        return response(await asyncio.to_thread(room.store.listing))

    async def replay(req):
        try:
            raw = await asyncio.to_thread(room.store.read, req.match_info["name"])
        except (OSError, ValueError, EOFError):
            raise web.HTTPNotFound() from None
        return response(raw)

    def listed(name):
        with room.store.points(name) as (_, body):
            return [row[0] for row in body["points"]]

    async def points(req):
        """Exact restore points of a saved replay. An unusable file gives a reason, not a guess."""
        try:
            return response(dict(points=await asyncio.to_thread(listed, req.match_info["name"]), reason=""))
        except (OSError, ValueError) as exc:
            return response(dict(points=[], reason=str(exc)[:300]))

    async def control(req):
        return await serve_channel(req, room)

    app = web.Application(middlewares=[local_only], client_max_size=1024**2)
    for path in FILES:
        app.router.add_get(path, page)
    app.router.add_get("/api/catalog", metadata)
    app.router.add_post("/api/preview", preview)
    app.router.add_get("/api/replays", archives)
    app.router.add_get("/api/replays/{name}", replay)
    app.router.add_get("/api/points/{name}", points)
    app.router.add_get("/control", control)
    import_routes(app, room, library, refresh)
    map_routes(app, room, preview_lock)
    return app
