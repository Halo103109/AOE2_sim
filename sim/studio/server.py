"""Loopback-only HTTP and WebSocket adapter. No paths come from a browser except replay IDs."""
from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

from aiohttp import WSMsgType, web

from ..converted import verified, TITLES, load_index, BOOK, WEAPONS
from .archive import Store, encoded
from .catalog import catalog, local_names
from .room import Room
from .scenes import DIFFICULTIES, build

LOG = logging.getLogger(__name__)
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


async def serve_channel(req, room):
    if room.attached:
        raise web.HTTPConflict(text="已有一个控制端")
    ws = web.WebSocketResponse(max_msg_size=1024**2, heartbeat=30, compress=False)
    room.attached = True
    received = worker = None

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
        received = asyncio.create_task(ws.receive())
        while not ws.closed:
            b = room.battle
            running = b and b.running
            timeout = None if not running else .001 if not b.speed else min(.03, .5 / b.speed / b.world.hz)
            ready, _ = await asyncio.wait({received}, timeout=timeout)
            if not ready:
                result = await step(room.pulse)
                if result is not None:
                    await ws.send_str(encoded(result).decode())
                continue
            msg = received.result()
            if msg.type != WSMsgType.TEXT:
                break
            payload = None
            try:
                payload = json.loads(msg.data)
                result = await step(room.command, payload)
            except (KeyError, ValueError, TypeError, ArithmeticError, OSError, RecursionError) as exc:
                result = dict(type="error", message=str(exc)[:600] or "无效操作",
                              ack=payload.get("id") if isinstance(payload, dict) else None)
            except Exception:
                LOG.exception("Studio command failed")
                result = dict(type="error", message="指令失败，详情见本机服务日志",
                              ack=payload.get("id") if isinstance(payload, dict) else None)
            await ws.send_str(encoded(result).decode())
            received = asyncio.create_task(ws.receive())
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
        if received is not None:
            received.cancel()
            await asyncio.gather(received, return_exceptions=True)
    return ws


def metadata_for(mode, pair, scripts):
    rules = pair.rules
    verified(mode, rules, pair.options)
    info = catalog(rules, pair.options if mode == "match" else None)
    local_names(info, load_index(pair))
    for row in info["units"]:
        spec = rules.types[row["kind"]]
        row.update(radius=spec.radius, dimensions=list(spec.dimensions) if spec.footprint else [0, 0],
                   accuracy=spec.accuracy, reload=spec.reload, windup=spec.windup,
                   projectile=spec.projectile, seconds=spec.seconds,
                   capacity=spec.capacity if spec.gathers else None)
    info.update(label=rules.label, rules=rules.fingerprint,
                mechanics=BOOK if mode == "match" else WEAPONS,
                provenance=TITLES[rules.fingerprint],
                levels=[dict(kind=k, label=name, seconds=t) for k, (name, t) in DIFFICULTIES.items()],
                scripts=[dict(kind=k, label=ai.label, approximate=ai.approximate,
                                   gather=ai.gather, playable=ai.choices(rules))
                         for k, ai in scripts.items()])
    return info


def application(profiles, data_dir=None, scripts=None):
    room = Room(profiles, Store(data_dir), scripts)
    info = {mode: metadata_for(mode, profiles[mode], room.scripts) for mode in ("match", "arena")}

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
                data = await asyncio.to_thread(build, config, profiles["match"],
                                               scripts=room.scripts, preview=True)
            return response(data)
        except (KeyError, ValueError, TypeError, ArithmeticError, RecursionError) as exc:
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
    return app
