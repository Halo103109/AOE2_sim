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

from sim import converted, economy, viewer
from sim.per.sources import MappingSource
from sim.studio import room as module
from sim.studio.archive import Store, encoded, packed
from sim.studio.battle import SPEEDS, Battle
from sim.studio.clock import Pacer
from sim.studio.film import STREAMS
from sim.studio.packages import LocalAI
from sim.studio.room import BEHIND, DISPLAYS, SLICE, Room
from sim.studio.scenes import build
from sim.tests import studio_standin as standin

PER_A = """(defrule (true) => (set-goal 1 1) (enable-timer 1 5) (disable-self))
(defrule (timer-triggered 1) => (disable-timer 1) (enable-timer 1 7) (set-goal 2 1))
(defrule (can-train villager) => (train villager))
"""
PER_B = """(defrule (true) => (set-goal 3 2) (enable-timer 2 4) (disable-self))
(defrule (timer-triggered 2) => (disable-timer 2) (enable-timer 2 6) (set-goal 4 1))
(defrule (can-train villager) => (train villager))
"""


def public_scripts():
    return {
        "p1": LocalAI("公开短脚本甲", MappingSource({"p1.per": PER_A.encode()}), "p1.per"),
        "p2": LocalAI("公开短脚本乙", MappingSource({"p2.per": PER_B.encode()}), "p2.per"),
    }


def arena(seconds=20, n=6):
    units = [dict(owner=o, kind=k, pos=[x + 1.5 * (i % 3), 5 + 1.5 * (i // 3)])
             for o, k, x in ((1, "archer", 5), (2, "skirmisher", 17)) for i in range(n)]
    return dict(mode="arena", seed=5, limit_s=seconds, seats=[{}, {}], rows=["." * 32] * 18, units=units)


MATCH = dict(mode="match", limit_s=60, seats=[dict(difficulty="extreme"), {}])
DUAL_PER = dict(mode="match", limit_s=20, seats=[dict(ai="p1", difficulty="extreme"),
                                                 dict(ai="p2", difficulty="hard")])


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
        self.scripts = public_scripts()
        self.room = Room(standin.profiles(), Store(self.enterContext(TemporaryDirectory())), self.scripts)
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
        economy.audit(battle.world)
        if battle.world.systems and battle.world.systems.wildlife:
            battle.world.systems.wildlife.audit(battle.world)
        for key in ("created", "meta"):
            body.pop(key)
        body["summary"]["status"].pop("speed")
        points = [(p.tick, p.state) for p in self.room.points.rows]
        self.send("clear")
        return body, points, messages

    def test_speed_display_and_a_slow_page_never_change_the_match_or_its_record(self):
        """Each tick, decision, recorded frame, deed and restore point, whoever watches and how."""
        cases = (
            ("arena", arena(12)),
            ("match", dict(MATCH, limit_s=24)),
            ("match-wildlife", dict(MATCH, limit_s=24, wildlife=True)),
            ("dual-per", dict(DUAL_PER, limit_s=20)),
            ("dual-per-wildlife", dict(DUAL_PER, limit_s=20, wildlife=True)),
        )
        for name, config in cases:
            choose = Random(3)
            plain = Battle(build(config, standin.profiles()[config["mode"]], scripts=self.scripts))
            plain.advance(100000)
            economy.audit(plain.world)
            if plain.world.systems and plain.world.systems.wildlife:
                plain.world.systems.wildlife.audit(plain.world)
            expected = self.outcome(config, 1, lambda: True)
            self.assertEqual(expected[0]["summary"]["checksum"], plain.world.checksum(), name)
            self.assertEqual(expected[0]["summary"]["decisions"], json.loads(encoded(dict(plain.decisions))), name)
            for speed, wanted, display, tick in ((.5, lambda: True, "smooth", .004),
                                                 (2, lambda: True, "smooth", .004),
                                                 (16, lambda: True, "smooth", .02),
                                                 (0, lambda: True, "smooth", .001),
                                                 (0, lambda: True, "fast", .02),
                                                 (0, lambda: False, "smooth", .02),
                                                 (4, lambda: choose.random() < .3, "fast", .1)):
                with self.subTest(case=name, speed=speed, display=display, tick=tick):
                    self.assertEqual(self.outcome(config, speed, wanted, display=display, tick=tick)[:2], expected[:2])

    def test_pause_step_branch_fog_provenance_and_ledger_with_wildlife_and_dual_per(self):
        """Integrated Room check: speeds, pause/step, branch, fog isolation, provenance and ledger."""
        config = dict(DUAL_PER, limit_s=120, wildlife=True)
        self.clock.tick = .01
        loaded = self.send("load", config=config, speed=.5)
        battle, step = self.room.battle, self.room.battle._step

        def timed():
            step()
            self.clock.now += self.clock.tick
        battle._step = timed

        meta = loaded["meta"]
        self.assertEqual((meta["rules"], meta["provenance"]), (standin.RULES.fingerprint, standin.TITLE))
        self.assertEqual(meta["wildlife"]["provenance"]["kind"], "illustrative")
        self.assertIn("wildlife", loaded["frame"])

        # Run at 0.5x, 2x, and max (both smooth and fast), then pause and step.
        self.send("play")
        for speed, display in ((.5, "smooth"), (2, "smooth"), (0, "smooth"), (0, "fast")):
            self.send("speed", speed=speed)
            self.send("display", display=display)
            for _ in range(4):
                self.clock.now += .25
                self.room.pulse(wanted=True)
        paused = self.send("pause")
        self.assertFalse(paused["status"]["running"])
        self.assertFalse(battle.closed)
        at = paused["frame"]["tick"]
        self.assertGreater(at, 4)

        stepped = self.send("tick")
        self.assertEqual(stepped["frame"]["tick"], at + 1)
        decided = self.send("decision")
        self.assertGreater(decided["frame"]["tick"], at + 1)
        economy.audit(self.room.battle.world)
        self.room.battle.world.systems.wildlife.audit(self.room.battle.world)

        # Fog isolation: seat 1 never sees enemy private fields, referee keys, out-of-sight animals or predator IDs.
        full = self.send("view", seat=None)["frame"]
        fog = self.send("view", seat=1)
        self.assertFalse(hasattr(fog["frame"], "raw"))
        self.assertEqual([r["owner"] for r in fog["frame"]["stats"]], ["1"])
        for key in ("flights", "impacts", "arrivals", "auras"):
            self.assertNotIn(key, fog["frame"])
        for u in fog["frame"]["units"]:
            if u["owner"] != "1":
                for secret in ("act", "face", "on", "struck", "aimIn", "order", "cargo", "maxHp"):
                    self.assertNotIn(secret, u)
        self.assertTrue(0 < len(fog["frame"]["wildlife"]) < len(full["wildlife"]))
        self.assertTrue(all("id" not in a for a in fog["frame"]["wildlife"] if a["behavior"] == "predator"))
        self.send("view", seat=None)

        # Save, branch from live front and from saved replay: both continue identically to the original.
        saved = self.send("save")
        replay_name = saved["saved"]
        self.assertIsNotNone(replay_name)
        replay = json.loads(self.room.store.read(replay_name))
        self.assertIs(replay["meta"]["config"]["wildlife"], True)
        self.assertEqual(replay["meta"]["wildlife"]["provenance"]["kind"], "illustrative")
        self.assertTrue(replay["actions"]["complete"])
        branch_tick = saved["frame"]["tick"]
        parent_run = meta["run"]["id"]

        branched = self.send("branch", tick=branch_tick)
        self.assertEqual((branched["frame"]["tick"], branched["meta"]["run"]["parent"]["run"]), (branch_tick, parent_run))
        self.assertEqual(branched["meta"]["wildlife"], meta["wildlife"])
        self.room.battle.advance(12, sampled=self.room.sample)
        live_branch_sum = self.room.battle.world.checksum()
        economy.audit(self.room.battle.world)
        self.room.battle.world.systems.wildlife.audit(self.room.battle.world)

        self.send("clear")
        from_file = self.send("branch", replay=replay_name, tick=branch_tick, speed=0)
        self.assertEqual((from_file["frame"]["tick"], from_file["meta"]["run"]["parent"]["replay"]),
                         (branch_tick, replay_name))
        self.room.battle.advance(12, sampled=self.room.sample)
        self.assertEqual(self.room.battle.world.checksum(), live_branch_sum)
        economy.audit(self.room.battle.world)
        self.room.battle.world.systems.wildlife.audit(self.room.battle.world)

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
        self.assertEqual((self.room.interval(), self.room.window), (0, BEHIND))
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
        for config in (arena(12), dict(MATCH, limit_s=30), dict(MATCH, limit_s=30, wildlife=True)):
            battle = Battle(build(config, standin.profiles()[config["mode"]]))
            battle.advance(30)
            whole, alone = viewer.frame(battle.world), viewer.frame(battle.world, seats=False)
            self.assertEqual(alone, dict(whole, views=dict(ref=whole["views"]["ref"])))
            if config.get("wildlife"):
                self.assertIn("wildlife", alone["views"]["ref"])

    def test_shared_text_keeps_wildlife_on_referee_and_hides_it_from_seat_view(self):
        loaded = self.send("load", config=dict(MATCH, limit_s=30, wildlife=True))
        self.assertTrue(hasattr(loaded["frame"], "raw"))
        self.assertIn("wildlife", json.loads(packed(loaded))["frame"])
        for _ in range(4):
            msg = self.send("tick")
            if msg["frame"]["tick"] % 4 == 0:
                self.assertTrue(hasattr(msg["frame"], "raw"))
            self.assertEqual(json.loads(packed(msg)), json.loads(encoded(msg)))
        seat = self.send("view", seat=1)
        self.assertFalse(hasattr(seat["frame"], "raw"))
        self.assertLess(len(seat["frame"]["wildlife"]), len(loaded["frame"]["wildlife"]))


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
        with patch.object(server, "Room", lambda *a, **kw: rooms.append(real(*a, **kw)) or rooms[-1]):
            app = server.application(profiles, folder, scripts=public_scripts())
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
        await self.send("load", config=dict(MATCH, limit_s=3000), speed=8)
        await self.send("play")
        ticks = [(await self.ws.receive_json())["frame"]["tick"] for _ in range(BEHIND)]
        await self.until(ticks[-1] + 3)
        answer, queued = await self.send("pause")
        # Also when the server was late and had several ticks to catch up on.
        self.assertEqual((ticks, queued), (list(range(1, BEHIND + 1)), []))
        self.assertLess(ticks[-1], answer["frame"]["tick"])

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

    async def test_multi_client_refused_and_disconnect_pauses_for_reconnect(self):
        from aiohttp import WSServerHandshakeError
        with self.assertRaises(WSServerHandshakeError) as denied:
            await self.http.ws_connect(self.url + "/control", origin=self.url)
        self.assertEqual(denied.exception.status, 409)

        await self.ws.send_str('{"shown":0}')
        await self.send("load", config=dict(MATCH, limit_s=3000, wildlife=True), speed=0)
        await self.send("display", display="fast")
        await self.send("play")
        await self.until(24)
        await self.ws.close()

        async with asyncio.timeout(5):
            while True:
                try:
                    ws2 = await self.enterAsyncContext(self.http.ws_connect(self.url + "/control", origin=self.url))
                    break
                except WSServerHandshakeError as exc:
                    if exc.status != 409:
                        raise
                    await asyncio.sleep(.02)
        self.ws = ws2
        restored = await self.ws.receive_json()
        self.assertEqual(restored["type"], "state")
        self.assertFalse(restored["status"]["running"])
        self.assertEqual(restored["display"], "fast")
        self.assertEqual(restored["frame"]["tick"], self.room.battle.world.tick)
        self.assertEqual(restored["meta"]["wildlife"]["provenance"]["kind"], "illustrative")
        stepped, _ = await self.send("tick")
        self.assertEqual(stepped["frame"]["tick"], restored["frame"]["tick"] + 1)

    async def test_speeds_step_branch_fog_provenance_and_ledger_over_websocket(self):
        async with self.http.get(self.url + "/api/catalog") as res:
            cat = await res.json()
        self.assertEqual((cat["match"]["wildlife"]["available"], cat["match"]["wildlife"]["provenance"]["kind"]),
                         (True, "illustrative"))
        self.assertNotIn("wildlife", cat["arena"])

        config = dict(DUAL_PER, limit_s=120, wildlife=True)
        async with self.http.post(self.url + "/api/preview", json=config, headers={"Origin": self.url}) as res:
            self.assertEqual(res.status, 200)
            self.assertIn("wildlife", await res.json())
        async with self.http.post(self.url + "/api/preview", json=dict(DUAL_PER, limit_s=120),
                                  headers={"Origin": self.url}) as res:
            self.assertEqual(res.status, 200)
            self.assertNotIn("wildlife", await res.json())

        await self.ws.send_str('{"shown":0}')
        loaded, _ = await self.send("load", config=config, speed=.5)
        self.assertEqual(loaded["meta"]["wildlife"]["provenance"]["kind"], "illustrative")
        self.assertEqual(loaded["status"]["speed"], .5)
        await self.send("play")
        for speed, display in ((1, "smooth"), (2, "smooth"), (0, "smooth"), (0, "fast")):
            await self.send("speed", speed=speed)
            await self.send("display", display=display)
        await self.until(20)
        paused, _ = await self.send("pause")
        self.assertFalse(paused["status"]["running"])
        front = paused["frame"]["tick"]

        stepped, _ = await self.send("tick")
        self.assertEqual(stepped["frame"]["tick"], front + 1)
        decided, _ = await self.send("decision")
        self.assertGreater(decided["frame"]["tick"], front + 1)
        economy.audit(self.room.battle.world)
        self.room.battle.world.systems.wildlife.audit(self.room.battle.world)

        full = decided["frame"]
        fog, _ = await self.send("view", seat=1)
        self.assertEqual([r["owner"] for r in fog["frame"]["stats"]], ["1"])
        for key in ("flights", "impacts", "arrivals", "auras"):
            self.assertNotIn(key, fog["frame"])
        for u in fog["frame"]["units"]:
            if u["owner"] != "1":
                for secret in ("act", "face", "on", "struck", "aimIn", "order", "cargo", "maxHp"):
                    self.assertNotIn(secret, u)
        self.assertTrue(0 < len(fog["frame"]["wildlife"]) < len(full["wildlife"]))
        self.assertTrue(all("id" not in a for a in fog["frame"]["wildlife"] if a["behavior"] == "predator"))
        await self.send("view", seat=None)

        saved, _ = await self.send("save")
        name = saved["saved"]
        self.assertIsNotNone(name)
        async with self.http.get(self.url + "/api/replays/" + name) as res:
            replay = await res.json()
        async with self.http.get(self.url + "/api/points/" + name) as res:
            pts = await res.json()
        self.assertEqual((replay["meta"]["wildlife"]["provenance"]["kind"], replay["actions"]["complete"]),
                         ("illustrative", True))
        self.assertIn(saved["frame"]["tick"], pts["points"])

        branched, _ = await self.send("branch", tick=saved["frame"]["tick"])
        self.assertEqual(branched["meta"]["run"]["parent"]["replay"], name)
        await self.send("clear")
        from_saved, _ = await self.send("branch", replay=name, tick=saved["frame"]["tick"], speed=0)
        self.assertEqual((from_saved["frame"]["tick"], from_saved["meta"]["run"]["parent"]["replay"]),
                         (saved["frame"]["tick"], name))
        economy.audit(self.room.battle.world)
        self.room.battle.world.systems.wildlife.audit(self.room.battle.world)


if __name__ == "__main__":
    unittest.main()
