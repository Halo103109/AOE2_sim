"""Simulation, pictures and commands at any speed. Public data, a hand-driven clock, no time limits to miss."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import importlib.util
import json
from random import Random
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sim import converted, viewer
from sim.studio import room as module
from sim.studio.archive import Store, encoded, packed
from sim.studio.battle import SPEEDS, Battle
from sim.studio.clock import Pacer
from sim.studio.film import STREAMS
from sim.studio.room import BEHIND, DISPLAYS, SLICE, Room
from sim.studio.scenes import build
from sim.tests import studio_standin as standin


def arena(seconds=20, n=6):
    units = [dict(owner=o, kind=k, pos=[x + 1.5 * (i % 3), 5 + 1.5 * (i // 3)])
             for o, k, x in ((1, "archer", 5), (2, "skirmisher", 17)) for i in range(n)]
    return dict(mode="arena", seed=5, limit_s=seconds, seats=[{}, {}], rows=["." * 32] * 18, units=units)


MATCH = dict(mode="match", limit_s=60, seats=[dict(difficulty="extreme"), {}])


class Clock:
    """A tick costs ``tick`` seconds, everything else is free unless a test moves ``now``."""
    def __init__(self, tick=.004):
        self.now, self.tick = 100., tick

    def monotonic(self):
        return self.now


class Base(unittest.TestCase):
    def setUp(self):
        self.enterContext(standin.pinned())
        self.clock = Clock()
        self.enterContext(patch.object(module, "time", self.clock))
        self.room = Room(standin.profiles(), Store(self.enterContext(TemporaryDirectory())))
        self.seq = 0

    def send(self, op, **more):
        self.seq += 1
        return self.room.command(dict(id=self.seq, op=op, **more))

    def begin(self, config, speed):
        self.send("load", config=config, speed=speed)
        battle, step = self.room.battle, self.room.battle._step

        def timed():
            step()
            self.clock.now += self.clock.tick
        battle._step = timed
        self.send("play")
        return battle


class Pace(Base):
    def outcome(self, config, speed, wanted, *, display="smooth", tick=.004):
        self.clock.tick = tick
        battle = self.begin(config, speed)
        self.send("display", display=display)
        messages, pulses = [], 0
        while battle.running:
            before = battle.world.tick
            message = self.room.pulse(wanted=wanted())
            if message:
                messages.append(json.loads(packed(message)))
            if battle.world.tick == before:
                self.clock.now += .02
            pulses += 1
            self.assertLess(pulses, 20000)
        body = json.loads(self.room.store.read(self.room.saved))
        for key in ("created", "meta"):
            body.pop(key)
        body["summary"]["status"].pop("speed")
        points = [(p.tick, p.state) for p in self.room.points.rows]
        self.send("clear")
        return body, points, messages

    def test_speed_display_and_a_slow_page_never_change_the_match_or_its_record(self):
        """Each tick, decision, recorded frame, deed and restore point, whoever watches and how."""
        for config in (arena(12), dict(MATCH, limit_s=30)):
            choose = Random(3)
            plain = Battle(build(config, standin.profiles()[config["mode"]]))
            plain.advance(100000)
            expected = self.outcome(config, 1, lambda: True)
            self.assertEqual(expected[0]["summary"]["checksum"], plain.world.checksum())
            self.assertEqual(expected[0]["summary"]["decisions"], json.loads(encoded(dict(plain.decisions))))
            for speed, wanted, display, tick in ((16, lambda: True, "smooth", .02), (0, lambda: True, "smooth", .001),
                                                 (0, lambda: True, "fast", .02), (0, lambda: False, "smooth", .02),
                                                 (4, lambda: choose.random() < .3, "fast", .1)):
                with self.subTest(mode=config["mode"], speed=speed, display=display, tick=tick):
                    self.assertEqual(self.outcome(config, speed, wanted, display=display, tick=tick)[:2], expected[:2])

    def test_deeds_between_the_shown_pictures_all_arrive_once(self):
        choose = Random(9)
        body, _, messages = self.outcome(arena(), 0, lambda: choose.random() < .1, tick=.02)
        ticks = [m["frame"]["tick"] for m in messages]
        self.assertLess(len(ticks), body["summary"]["status"]["tick"] / 4)
        self.assertEqual((ticks, ticks[-1]), (sorted(set(ticks)), body["frames"][-1]["tick"]))
        for name in STREAMS:
            told = [row for m in messages for row in m["actions"][name]]
            # The page already has tick 0 from the answer to ``load``.
            self.assertEqual(told, [row for row in body["actions"][name] if row[0] > 0], name)

    def test_the_last_picture_does_not_wait_for_the_page(self):
        _, _, messages = self.outcome(arena(), 0, lambda: False)
        self.assertEqual(len(messages), 1)
        self.assertFalse(messages[0]["status"]["running"])
        self.assertIsNotNone(messages[0]["saved"])

    def test_a_command_or_the_slice_ends_a_pulse_and_no_due_tick_is_lost(self):
        battle = self.begin(arena(), 0)
        self.room.pulse()
        first = battle.world.tick
        self.assertGreaterEqual(first * .004, SLICE)
        self.assertLess((first - 1) * .004, SLICE)
        self.room.waiting = True
        self.room.pulse()
        self.assertEqual(battle.world.tick, first + 1)
        self.send("speed", speed=16)
        self.clock.now += .125                      # eight ticks at 16 times 4 a second
        self.room.pulse()
        self.assertEqual((battle.world.tick, self.room.clock.pending), (first + 2, 7))
        self.room.waiting = False
        self.clock.tick = 0
        self.room.pulse()
        self.assertEqual((battle.world.tick, self.room.clock.pending >= 0), (first + 9, True))

    def test_the_shown_speed_is_match_time_per_real_time(self):
        """Neither pictures nor a speed that the machine cannot reach enter into it."""
        for speed, tick, expected in ((1, .001, 1), (16, .001, 16), (16, .05, 5), (0, .05, 5), (0, .01, 25)):
            for wanted in (True, False):
                self.clock.tick = tick
                battle = self.begin(arena(200), speed)
                start = self.clock.now
                while self.clock.now - start < 2.2:
                    before = battle.world.tick
                    self.room.pulse(wanted=wanted)
                    if battle.world.tick == before:
                        self.clock.now += .001
                self.assertAlmostEqual(self.room.clock.actual, expected, delta=.05 * expected)
                self.send("clear")
        pacer = Pacer()
        pacer.defer(500)
        self.assertEqual(pacer.pending, 8)          # a backlog stays bounded


class Pictures(Base):
    def test_pictures_follow_their_cost_and_the_chosen_display(self):
        battle = self.begin(arena(), 0)
        for display, (rate, share) in DISPLAYS.items():
            self.send("display", display=display)
            self.room.cost = 0
            self.assertEqual(self.room.interval(), 1 / rate)
            self.room.cost = .02
            self.assertEqual(self.room.interval(), max(1 / rate, .02 / share))
            self.room.cost = 9
            self.assertEqual(self.room.interval(), 1)
        battle.set_speed(16)                        # the choice is only for the highest speed
        self.assertEqual((self.room.interval(), self.room.window), (1, 1))
        battle.set_speed(4)                         # 16 ticks a second: a picture of each, whatever it costs
        self.assertEqual((self.room.interval(), self.room.window), (1 / DISPLAYS["smooth"][0], BEHIND))
        self.room.cost = 0
        self.assertEqual(self.room.interval(), 1 / DISPLAYS["smooth"][0])
        for bad in (None, "", "off", ["fast"], 1):
            with self.assertRaises(ValueError):
                self.send("display", display=bad)
        self.assertEqual(self.send("load", config=arena())["display"], "fast")

    def test_a_picture_that_waited_is_shown_without_another_tick(self):
        battle = self.begin(arena(), .25)
        self.clock.now += .25
        while battle.world.tick < 1:
            self.room.pulse(wanted=False)
            self.clock.now += .25
        self.room.clock.reset(self.clock.now)
        self.assertEqual(self.room.pulse()["frame"]["tick"], 1)
        self.assertIsNone(self.room.pulse())

    def test_shared_text_is_the_picture_of_this_moment(self):
        self.send("load", config=arena())
        def check(message, shared):
            battle = self.room.battle
            self.assertEqual(json.loads(packed(message)), json.loads(encoded(message)))
            self.assertEqual(encoded(message["frame"]), encoded(battle.snapshot(self.room.seat)))
            self.assertEqual(hasattr(message["frame"], "raw"), shared)
        for _ in range(9):
            check(self.send("tick"), True)
        check(self.send("edit", change=dict(op="add", owner=1, kind="archer", points=[[9, 14]])), True)
        check(self.send("view", seat=2), False)
        self.assertLess(len(self.send("view", seat=2)["frame"]["stats"]), 2)
        check(self.send("view", seat=None), True)

        def broken(view):
            raise RuntimeError("stop")
        self.room.battle.s.controllers[2] = broken
        while not self.room.battle.error:
            message = self.send("tick")
        check(message, False)                       # seat 1 had already decided: the counters moved
        self.assertIn("stop", message["status"]["error"])

    def test_the_referee_frame_is_the_same_without_the_seats(self):
        for config in (arena(12), dict(MATCH, limit_s=30)):
            battle = Battle(build(config, standin.profiles()[config["mode"]]))
            battle.advance(30)
            whole, alone = viewer.frame(battle.world), viewer.frame(battle.world, seats=False)
            self.assertEqual(alone, dict(whole, views=dict(ref=whole["views"]["ref"])))


class Headless(unittest.TestCase):
    def test_runs_without_a_page_do_not_load_studio(self):
        code = "import sys, sim.run, sim.match, sim.armies; print([m for m in sys.modules if m.startswith('sim.studio')])"
        out = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True, check=True).stdout
        self.assertEqual(out.strip(), "[]")


@unittest.skipUnless(importlib.util.find_spec("aiohttp"), "Studio requires aiohttp")
class Channel(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from aiohttp import ClientSession
        from aiohttp.test_utils import TestServer
        from sim.studio import server
        self.enterContext(standin.pinned())
        folder = self.enterContext(TemporaryDirectory())
        standin.write(folder)
        profiles = {mode: converted.load(mode, folder) for mode in ("match", "arena")}
        rooms, real = [], server.Room
        with patch.object(server, "Room", lambda *a: rooms.append(real(*a)) or rooms[-1]):
            app = server.application(profiles, folder)
        self.room, = rooms
        service = await self.enterAsyncContext(TestServer(app))
        self.url = str(service.make_url("/")).rstrip("/")
        self.http = await self.enterAsyncContext(ClientSession())
        await self.enterAsyncContext(asyncio.timeout(40))
        self.ws = await self.enterAsyncContext(self.http.ws_connect(self.url + "/control", origin=self.url))
        self.assertEqual((await self.ws.receive_json())["type"], "ready")
        self.seq = 0

    async def send(self, op, **more):
        """The answer, and the pictures that came before it."""
        self.seq += 1
        await self.ws.send_json(dict(id=self.seq, op=op, **more))
        pictures = []
        while (message := await self.ws.receive_json()).get("ack") != self.seq:
            pictures.append(message)
        return message, pictures

    async def until(self, tick):
        while self.room.battle.world.tick < tick:
            self.assertFalse(self.room.battle.closed, "the match ended too early for this test")
            await asyncio.sleep(.005)

    async def test_a_page_that_does_not_paint_gets_one_picture_while_the_match_goes_on(self):
        await self.ws.send_str('{"shown":0}')
        await self.send("load", config=dict(MATCH, limit_s=3000), speed=0)
        await self.send("play")
        await self.until(40)
        first = await self.ws.receive_json()
        self.assertEqual(first["push"], 1)
        await self.until(first["frame"]["tick"] + 80)
        answer, queued = await self.send("view", seat=None)     # a command does not need a receipt
        self.assertEqual(queued, [])
        self.assertGreaterEqual(answer["frame"]["tick"], first["frame"]["tick"] + 80)
        await self.ws.send_str('{"shown":1}')
        second = await self.ws.receive_json()
        self.assertEqual((second["push"], second["frame"]["tick"] > answer["frame"]["tick"]), (2, True))
        await self.ws.send_str('{"shown":99}')                  # no credit for pictures that do not exist
        third = await self.ws.receive_json()
        self.assertEqual(third["push"], 3)
        await self.until(third["frame"]["tick"] + 80)
        paused, queued = await self.send("pause")
        self.assertEqual((queued, paused["status"]["running"]), ([], False))
        self.assertEqual(paused["frame"]["tick"], self.room.battle.world.tick)

    async def test_at_an_ordinary_speed_a_slow_page_still_gets_every_tick_within_a_bound(self):
        await self.ws.send_str('{"shown":0}')
        await self.send("load", config=dict(MATCH, limit_s=3000), speed=2)
        await self.send("play")
        ticks = [(await self.ws.receive_json())["frame"]["tick"] for _ in range(BEHIND)]
        await self.until(ticks[-1] + 3)
        answer, queued = await self.send("pause")
        self.assertEqual((len(ticks), queued), (BEHIND, []))
        self.assertLess(ticks[-1], answer["frame"]["tick"])
        # A pulse that was late runs several ticks at once, as it always did.
        self.assertGreaterEqual(len(ticks), (ticks[-1] - ticks[0] + 1) / 2)

    async def test_a_client_without_receipts_still_sees_the_run_to_its_end(self):
        await self.send("load", config=arena(20, 3), speed=0)
        await self.send("play")
        ticks = []
        while (state := await self.ws.receive_json())["status"]["running"]:
            ticks.append(state["frame"]["tick"])
        self.assertEqual(ticks, sorted(set(ticks)))
        self.assertEqual((state["frame"]["tick"], bool(state["saved"])), (self.room.battle.world.tick, True))

    async def test_a_malformed_receipt_is_answered_as_a_bad_command(self):
        for text in ('{"shown":-1}', '{"shown":true}', '{"shown":"1"}', '{"shown":1,"op":"play"}', '{"shown":'):
            await self.ws.send_str(text)
            self.assertEqual((await self.ws.receive_json())["type"], "error", text)


if __name__ == "__main__":
    unittest.main()
