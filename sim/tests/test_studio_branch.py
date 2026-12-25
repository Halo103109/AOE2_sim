"""Branching a live or saved Studio battle from an exact restore point. Public data only.

The original run is the reference. A branch must hold the same complete state at the start,
stay equal to the original under equal input, and never change it.
"""
from __future__ import annotations

import asyncio
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sim.per.host_restart import machine_digest
from sim.per.sources import MappingSource
from sim.session import ReplayError
from sim.studio import branch
from sim.studio.archive import Store
from sim.studio.battle import Battle
from sim.studio.branch import Point, Points, bindings, encode, freeze, restore
from sim.studio.packages import LocalAI
from sim.studio.room import Room
from sim.studio.scenes import build
from sim.tests import studio_standin as standin
from sim.tests import test_host_process_restart as fixture
from sim.tests.test_studio_parity import EXTRA, server

ROWS = ["." * 30] * 18
ARENA = dict(mode="arena", seed=5, limit_s=60, rows=ROWS, victory="last_standing",
             seats=[dict(tactic="kite", formation="line"), dict(tactic="focus")],
             units=[dict(owner=1, kind="archer", pos=[9, y]) for y in (5, 7, 9, 11)]
             + [dict(owner=2, kind="knight", pos=[21, y]) for y in (6, 9)])
MATCH = dict(mode="match", seed=11, limit_s=240, spacing=30, terrain="open", stock=[500, 500, 300, 200],
             seats=[dict(strategy="rush", difficulty="extreme"), dict(strategy="boom", difficulty="hard")])
ISLANDS = dict(MATCH, terrain="islands", seats=[dict(age=3, difficulty="extreme"), dict(age=3, difficulty="extreme")])
SCRIPTED = dict(MATCH, seats=[dict(ai="p"), dict(ai="p"), dict(difficulty="extreme", strategy="rush")])


def script():
    return LocalAI("公开脚本", MappingSource({"p.per": fixture.PER, "seat.xs": fixture.XS}), "p.per",
                   approximate=True, gather=True)


def signature(battle):
    """Everything a later tick depends on, and everything that the page shows."""
    return dict(state=sha256(encode(battle)).hexdigest(), world=battle.world.checksum(), frame=battle.snapshot(),
                machines={k: machine_digest(ai) for k, ai in branch._scripts(battle).items()})


class Case(unittest.TestCase):
    def setUp(self):
        self.enterContext(standin.pinned())
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.profiles, self.scripts = standin.profiles(), {"p": script()}
        self.room, self.seq = self.new_room(), 0

    def new_room(self):
        return Room(self.profiles, Store(self.folder), self.scripts)

    def fresh(self, config):
        return Battle(build(config, self.profiles[config["mode"]], scripts=self.scripts))

    def send(self, op, room=None, **data):
        self.seq += 1
        return (room or self.room).command(dict(id=self.seq, op=op, **data))

    def load(self, config, ticks):
        self.send("load", config=config)
        self.room.battle.advance(ticks, sampled=self.room.sample)
        self.assertFalse(self.room.battle.error)
        return self.room.battle

    def files(self):
        return {p.name: p.read_bytes() for p in self.room.store.root.iterdir()}


class State(Case):
    def test_restored_battle_equals_the_original_now_and_after_every_later_tick(self):
        for name, config, ticks, more in (("arena", ARENA, 34, 40), ("match", MATCH, 61, 24),
                                          ("islands", ISLANDS, 61, 24), ("scripts", SCRIPTED, 61, 24)):
            with self.subTest(case=name):
                original = self.fresh(config)
                original.advance(ticks)
                self.assertFalse(original.error)
                before = signature(original)
                point = freeze(original)
                copy = restore(point, self.fresh(config))
                self.assertEqual(signature(original), before)     # writing a point changes nothing
                self.assertEqual(signature(copy), before)
                for _ in range(more):
                    if original.closed:
                        break
                    original.advance(1)
                    copy.advance(1)
                    self.assertEqual(copy.world.checksum(), original.world.checksum())
                    if original.world.tick % 8 == 0:
                        self.assertEqual(signature(copy), signature(original))
                self.assertEqual(signature(copy), signature(original))
                self.assertGreater(original.world.tick, ticks)
                self.assertGreater(sum(original.decisions.values()), 0)

    def test_scripts_keep_memory_timers_and_random_state(self):
        original = self.fresh(SCRIPTED)
        original.advance(61)
        copy = restore(freeze(original), self.fresh(SCRIPTED))
        for k in (1, 2):
            a, b = original.s.controllers[k], copy.s.controllers[k]
            self.assertIsNot(a, b)
            self.assertTrue(a.goals and a.state.random.getstate() == b.state.random.getstate())
            self.assertEqual((a.goals, a.timers, a.disabled, a.strategic, a.orders, a.last_view),
                             (b.goals, b.timers, b.disabled, b.strategic, b.orders, b.last_view))
        # A reset controller is what a frame-based restart would give. It must not pass as equal.
        copy.s.controllers[1].reset()
        self.assertNotEqual(signature(copy)["state"], signature(original)["state"])

    def test_two_branches_and_the_original_are_isolated(self):
        original = self.fresh(ARENA)
        original.advance(20)
        point, before = freeze(original), signature(original)
        first, second = (restore(point, self.fresh(ARENA)) for _ in range(2))
        add = dict(op="add", owner=1, kind="knight", points=[[5.5, 3.5]])
        first.amend(add)
        first.advance(12)
        self.assertEqual((signature(original), signature(second)), (before, before))
        second.amend(add)
        second.advance(12)
        self.assertEqual(signature(second), signature(first))     # equal commands, equal outcome
        original.advance(12)
        self.assertNotEqual(signature(original)["world"], signature(first)["world"])
        self.assertEqual((len(original.interventions), len(first.interventions)), (0, 1))

    def test_damaged_or_incomplete_state_is_refused(self):
        original = self.fresh(ARENA)
        original.advance(8)
        good = freeze(original)
        for bad in (Point(8, good.state, good.blob[:-9]), Point(8, "0" * 64, good.blob),
                    Point(9, good.state, good.blob), Point(8, good.state, b"")):
            with self.assertRaisesRegex(ReplayError, "恢复点无法使用"):
                restore(bad, self.fresh(ARENA))
        with self.assertRaises(ValueError):
            restore(good, original)

    def test_state_that_cannot_be_written_gives_a_reason_and_the_match_goes_on(self):
        battle = self.fresh(MATCH)
        points = Points(battle)
        battle.s.controllers[1] = lambda view: ()
        battle.advance(points.stride, sampled=points.capture)
        self.assertEqual((battle.world.tick, battle.error, points.ticks), (points.stride, "", [0]))
        self.assertIn("无法保存", points.reason)
        with self.assertRaisesRegex(ValueError, "无法保存"):
            points.at(points.stride)

    def test_points_are_thinned_on_a_grid_and_keep_both_ends(self):
        battle = self.fresh(dict(ARENA, victory="sandbox"))
        points = Points(battle, limit=4)
        battle.advance(230, sampled=points.capture)
        points.capture(battle, True)
        self.assertLessEqual(len(points.rows), 4)
        self.assertEqual((points.ticks[0], points.ticks[-1]), (0, 230))
        self.assertTrue(all(t % points.stride == 0 for t in points.ticks[:-1]))


class Rooms(Case):
    def test_branch_from_the_past_keeps_the_original_run_and_its_files(self):
        original = self.load(ARENA, 40)
        self.send("view", seat=2)
        self.send("speed", speed=4)
        self.assertEqual(self.room.points.ticks, [0, 32])
        reference = restore(self.room.points.at(32), self.fresh(ARENA))
        at_front = signature(original)
        state = self.send("branch", tick=32)
        run = state["meta"]["run"]
        self.assertEqual((state["status"]["tick"], state["seat"], state["status"]["speed"],
                          state["status"]["running"]), (32, 2, 4, False))
        self.assertNotEqual(run["id"], original.run["id"])
        self.assertEqual((run["parent"]["run"], run["parent"]["tick"]), (original.run["id"], 32))
        self.assertEqual(run["parent"]["checksum"], reference.world.checksum())
        self.assertEqual(run["parent"]["state"], signature(self.room.battle)["state"])
        self.assertEqual(signature(original), at_front)
        kept = self.files()
        replay = json.loads(self.room.store.read(run["parent"]["replay"]))
        self.assertEqual((replay["meta"]["run"]["id"], replay["frames"][-1]["tick"]), (original.run["id"], 40))
        self.assertEqual(replay["frames"][32], json.loads(json.dumps(reference.snapshot())))
        self.room.battle.advance(8, sampled=self.room.sample)
        self.assertEqual(signature(self.room.battle), at_front)    # same input, same battle at tick 40
        saved = self.send("save")["saved"]
        self.assertNotEqual(saved, run["parent"]["replay"])
        self.assertEqual({k: v for k, v in self.files().items() if k in kept}, kept)
        again = json.loads(self.room.store.read(saved))
        self.assertEqual((again["meta"]["run"], again["frames"][0]["tick"]), (run, 32))

    def test_saved_replay_continues_exactly_in_a_new_room(self):
        for name, config, ticks in (("arena", ARENA, 37), ("scripts", SCRIPTED, 70)):
            with self.subTest(case=name):
                original = self.load(config, ticks)
                saved = self.send("save")["saved"]
                before = self.files()
                other = self.new_room()
                with other.store.points(saved) as (_, body):
                    self.assertEqual(body["points"][-1][0], ticks)
                state = self.send("branch", other, replay=saved, tick=ticks, speed=16)
                self.assertEqual((state["meta"]["run"]["parent"]["run"], state["status"]["speed"]),
                                 (original.run["id"], 16))
                self.assertEqual(signature(other.battle), signature(original))
                original.advance(20)
                other.battle.advance(20)
                self.assertEqual(signature(other.battle), signature(original))
                self.assertEqual(self.files(), before)
                self.send("clear")

    def test_missing_points_are_named_with_the_nearest_exact_ones(self):
        original = self.load(ARENA, 40)
        for tick, text in ((33, "第 32、40 拍|第 0、32 拍"), (-1, "没有保存完整状态"), (True, "编号无效"),
                           (None, "编号无效")):
            with self.assertRaisesRegex(ValueError, text):
                self.send("branch", tick=tick)
            self.assertIs(self.room.battle, original)
        self.assertEqual(self.send("branch", tick=40)["status"]["tick"], 40)      # the paused front

    def test_finished_battle_has_no_point_at_its_end(self):
        battle = self.load(dict(ARENA, limit_s=10), 40)
        self.assertTrue(battle.closed)
        with self.assertRaisesRegex(ValueError, "不能从这里分支"):
            self.send("branch", tick=40)
        self.assertEqual(self.send("branch", tick=32)["status"]["result"], None)

    def test_original_stays_live_when_it_cannot_be_kept(self):
        original = self.load(ARENA, 40)
        for name in ("save", "save_points"):
            with patch.object(Store, name, side_effect=OSError("disk full")):
                with self.assertRaisesRegex((OSError, ValueError), "disk full"):
                    self.send("branch", tick=32)
            self.assertIs(self.room.battle, original)
        self.assertEqual(self.send("branch", tick=32)["status"]["tick"], 32)
        room = Room(self.profiles, None, self.scripts)
        self.send("load", room, config=ARENA)
        with self.assertRaisesRegex(ValueError, "未能完整保存原对局"):
            self.send("branch", room, tick=0)

    def test_replay_without_usable_points_is_refused_before_any_battle(self):
        self.load(SCRIPTED, 4)
        saved = self.send("save")["saved"]
        room = self.new_room()
        path = room.store._points(saved)
        raw = path.read_bytes()

        def refused(text):
            with self.assertRaisesRegex(ValueError, text):
                self.send("branch", room, replay=saved, tick=4)
            self.assertIsNone(room.battle)

        with patch.object(branch, "engine_digest", return_value="another"):
            refused("另一版本")
        room.scripts = {}
        refused("控制器")
        changed = LocalAI("改动", MappingSource({"p.per": fixture.PER + b"\n(defrule (true) => (set-goal 9 9))",
                                               "seat.xs": fixture.XS}), "p.per", approximate=True, gather=True)
        room.scripts = {"p": changed}
        refused("脚本或开局与原对局不同")
        room.scripts = self.scripts
        for data, text in ((raw[:-20], "无法使用"), (raw.replace(b'"seed":11', b'"seed":12'), "已损坏"),
                           (b"", "已损坏")):
            self.assertNotEqual(data, raw)
            path.write_bytes(data)
            refused(text)
        path.unlink()
        refused("没有精确恢复点")
        self.assertTrue(room.store.read(saved))       # watching still works
        for name in ("", "../x", "x.json.gz"):
            with self.assertRaisesRegex(ValueError, "回放编号无效"):
                self.send("branch", room, replay=name, tick=4)

    def test_intervention_replaces_the_point_of_its_tick(self):
        self.load(ARENA, 6)
        self.send("pause")
        before = self.room.points.at(6).state
        self.send("edit", change=dict(op="add", owner=1, kind="knight", points=[[5.5, 3.5]]))
        self.assertEqual(self.room.points.ticks, [0, 6])
        self.assertNotEqual(self.room.points.at(6).state, before)
        edited = signature(self.room.battle)
        self.send("branch", tick=6)
        self.assertEqual(signature(self.room.battle), edited)
        self.assertEqual(self.room.battle.status()["edits"], 1)

    def test_bindings_cover_the_opening(self):
        self.assertNotEqual(bindings(self.fresh(ARENA)), bindings(self.fresh(dict(ARENA, seed=6, reverse=True))))


@unittest.skipUnless(EXTRA, "Studio requires aiohttp")
class Service(unittest.IsolatedAsyncioTestCase):
    async def test_branch_and_reconnect_through_the_real_control_channel(self):
        from aiohttp import ClientSession
        with TemporaryDirectory() as tmp:
            d = Path(tmp)
            standin.write(d)
            (d / "p.per").write_text("(defrule (true) => (set-goal 1 1) (enable-timer 1 4) (disable-self))\n"
                                     "(defrule (timer-triggered 1) => (disable-timer 1) (set-goal 2 1))\n")
            (d / "ai.json").write_text(json.dumps({"p": dict(root=".", entry="p.per", label="公开短脚本")}))
            async with (server(d, d, module="sim.tests.studio_standin",
                               scripts=("--ai-config", str(d / "ai.json"))) as url,
                        ClientSession() as http, asyncio.timeout(80)):
                seq = 0

                async def send(ws, op, **extra):
                    nonlocal seq
                    seq += 1
                    await ws.send_json(dict(id=seq, op=op, **extra))
                    while (state := await ws.receive_json()).get("ack") != seq:
                        pass
                    return state

                async def get(path):
                    async with http.get(url + path) as r:
                        return r.status, await r.read()

                async with http.ws_connect(url + "/control", origin=url) as ws:
                    await ws.receive_json()
                    await send(ws, "load", config=dict(MATCH, seats=[dict(ai="p"), {}]))
                    for _ in range(12):
                        front = await send(ws, "tick")
                    front = await send(ws, "pause")
                    self.assertEqual(front["points"], [0, 12])
                    refused = await send(ws, "branch", tick=7)
                    self.assertEqual(refused["type"], "error")
                    self.assertIn("第 0、12 拍", refused["message"])
                async with http.ws_connect(url + "/control", origin=url) as ws:
                    again = await ws.receive_json()       # the same run, points and front
                    self.assertEqual((again["meta"]["run"]["parent"], again["points"], again["frame"]),
                                     (None, [0, 12], front["frame"]))
                    branch = await send(ws, "branch", tick=12)
                    parent = branch["meta"]["run"]["parent"]
                    self.assertEqual((parent["run"], branch["frame"]), (again["meta"]["run"]["id"], front["frame"]))
                    kept = await get("/api/replays/" + parent["replay"])
                    for _ in range(6):
                        later = await send(ws, "tick")
                    await send(ws, "clear")
                    other = await send(ws, "branch", replay=parent["replay"], tick=12)
                    self.assertNotEqual(other["meta"]["run"]["id"], branch["meta"]["run"]["id"])
                    for _ in range(6):
                        other = await send(ws, "tick")
                    self.assertEqual(other["frame"], later["frame"])
                    self.assertEqual(await get("/api/replays/" + parent["replay"]), kept)
                status, body = await get("/api/points/" + parent["replay"])
                self.assertEqual((status, json.loads(body)), (200, dict(points=[0, 12], reason="")))
                for name in ("other.json", parent["replay"].replace("Z-", "Z-0")[:-9] + ".json.gz"):
                    status, body = await get("/api/points/" + name)
                    self.assertEqual((status, json.loads(body)["points"]), (200, []))
                    self.assertTrue(json.loads(body)["reason"])


if __name__ == "__main__":
    unittest.main()
