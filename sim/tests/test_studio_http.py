"""Local-only control protocol, live restoration, and saved replay correctness."""
from __future__ import annotations

import asyncio
import importlib.util
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from sim import converted


@unittest.skipUnless(os.environ.get("AOE2_TEST_PROFILES") and importlib.util.find_spec("aiohttp"),
                     "requires the Studio extra and an explicit joint profile")
class Transport(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from aiohttp import ClientSession
        from aiohttp.test_utils import TestServer
        from sim.studio.server import application

        directory = self.enterContext(TemporaryDirectory())
        root = Path(os.environ["AOE2_TEST_PROFILES"])
        profiles = {mode: converted.load(mode, root) for mode in ("match", "arena")}
        server = await self.enterAsyncContext(TestServer(application(profiles, directory)))
        self.url = str(server.make_url("/")).rstrip("/")
        self.client = await self.enterAsyncContext(ClientSession())

    async def connect(self):
        return await self.client.ws_connect(self.url + "/control", origin=self.url)

    async def test_assets_permissions_and_replay_bounds(self):
        from aiohttp import WSServerHandshakeError

        for path in ("/", "/studio.js", "/studio.css", "/notices.txt", "/api/catalog"):
            async with self.client.get(self.url + path) as page:
                self.assertEqual(page.status, 200)
                self.assertGreater(len(await page.read()), 128)
                self.assertEqual(page.headers["X-Frame-Options"], "DENY")
                if path == "/api/catalog":
                    data = await page.json()
                    for key in ("match", "arena"):
                        profile = data[key]
                        self.assertEqual(profile["rules"], converted.LIVE)
                        self.assertEqual(len(profile["units"]), 143)
                        self.assertFalse(any(u["label"] == u["kind"] for u in profile["units"]))
        for headers in ({"Host": "another.invalid"}, {"Origin": "https://example.invalid"}):
            async with self.client.get(self.url + "/", headers=headers) as page:
                self.assertEqual(page.status, 403)
        with self.assertRaises(WSServerHandshakeError) as error:
            await self.client.ws_connect(self.url + "/control", origin="https://example.invalid")
        self.assertEqual(error.exception.status, 403)
        async with self.client.get(self.url + "/api/replays/other.json") as page:
            self.assertEqual(page.status, 404)
        async with self.client.post(self.url + "/api/preview", json={}) as page:
            self.assertEqual(page.status, 403)
        async with self.client.post(self.url + "/api/preview", headers={"Origin": self.url},
                                    json=dict(mode="match", seats=[{}, {}])) as page:
            self.assertEqual(page.status, 200)
            self.assertEqual(len((await page.json())["spawns"]), 2)

    async def test_disconnect_during_worker_pauses_before_next_controller(self):
        import threading
        from types import SimpleNamespace
        from unittest.mock import patch
        from aiohttp import WSMsgType
        from sim.studio.server import serve_channel

        started, finish = threading.Event(), threading.Event()
        released = asyncio.Event()

        class Socket:
            closed = False

            async def prepare(self, request):
                pass

            async def send_str(self, text):
                pass

            async def receive(self):
                return SimpleNamespace(type=WSMsgType.TEXT, data='{"op":"play","id":1}')

        class Running:
            running = False

            def pause(self):
                self.running = False
                released.set()

        class InFlight:
            attached = False
            battle = Running()

            def message(self, **kwargs):
                return {"type": "ready"}

            def command(self, payload):
                started.set()
                if not finish.wait(5):
                    raise AssertionError("worker did not settle")
                self.battle.running = True
                return {"type": "ready"}

        room = InFlight()
        with patch("sim.studio.server.web.WebSocketResponse", return_value=Socket()):
            task = asyncio.create_task(serve_channel(None, room))
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 3))
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                self.assertTrue(room.attached)
            finally:
                finish.set()
            await asyncio.wait_for(released.wait(), timeout=3)
            self.assertFalse(room.attached)
            self.assertFalse(room.battle.running)

    async def test_detach_stops_clock_and_reconnect_restores_live_state(self):
        from aiohttp import WSServerHandshakeError

        ws = await self.connect()
        self.assertEqual((await ws.receive_json())["type"], "ready")
        with self.assertRaises(WSServerHandshakeError) as error:
            await self.connect()
        self.assertEqual(error.exception.status, 409)
        await ws.send_json(dict(id=1, op="load", config=dict(mode="match", seats=[{}, {}], limit_s=8)))
        initial = await ws.receive_json()
        self.assertEqual(initial["meta"]["rules"], converted.LIVE)
        await ws.send_json(dict(id=2, op="speed", speed=1000))
        self.assertEqual((await ws.receive_json())["type"], "error")
        await ws.send_json(dict(id=3, op="play"))
        self.assertTrue((await ws.receive_json())["status"]["running"])
        await ws.close()
        # A completed client close does not imply that the server has released
        # the exclusive control lease. Retry 409 only, as the UI does on reload.
        async with asyncio.timeout(5):
            while True:
                try:
                    ws = await self.connect()
                    break
                except WSServerHandshakeError as exc:
                    if exc.status != 409:
                        raise
                    await asyncio.sleep(.05)
        state = await ws.receive_json()
        self.assertFalse(state["status"]["running"])
        self.assertEqual(state["meta"]["initial"], initial["meta"]["initial"])
        await ws.send_json(dict(id=4, op="speed", speed=0))
        self.assertEqual((await ws.receive_json())["status"]["speed"], 0)
        await ws.send_json(dict(id=5, op="play"))
        async with asyncio.timeout(15):
            state = await ws.receive_json()
            while state["status"]["running"]:
                state = await ws.receive_json()
        self.assertEqual(state["frame"]["tick"], 16)
        self.assertEqual(state["status"]["result"]["status"], "timeout")
        async with self.client.get(self.url + "/api/replays/" + state["saved"]) as page:
            data = await page.json()
            self.assertEqual(data["frames"][-1]["tick"], 16)
            self.assertEqual(data["meta"]["mechanics"], converted.BOOK)
        await ws.close()
