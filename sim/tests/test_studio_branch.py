"""Branching a live or saved Studio battle from an exact restore point. Public data only.

The original run is the reference. A branch must hold the same complete state at the start,
stay equal to the original under equal input, and never change it.
"""
from __future__ import annotations

import asyncio
import gzip
from hashlib import sha256
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sim import converted
from sim.per.host_restart import machine_digest
from sim.per.sources import MappingSource
from sim.session import ReplayError
from sim.studio import branch
from sim.studio.archive import Store, _Hashed
from sim.studio.battle import Battle
from sim.studio.branch import Point, Points, bindings, encode, freeze, restore
from sim.studio.packages import LocalAI
from sim.studio.room import Room
from sim.studio.imports import Library
from sim.studio.scenes import build
from sim.tests import studio_standin as standin
from sim.tests import test_host_process_restart as fixture
from sim.tests.test_studio_imports import folder as packed
from sim.tests.test_studio_parity import EXTRA, server

ROWS = ["." * 30] * 18
ARENA = dict(mode="arena", seed=5, limit_s=60, rows=ROWS, victory="last_standing",
             seats=[dict(tactic="kite", formation="line"), dict(tactic="focus")],
             units=[dict(owner=1, kind="archer", pos=[9, y]) for y in (5, 7, 9, 11)]
             + [dict(owner=2, kind="knight", pos=[21, y]) for y in (6, 9)])
MATCH = dict(mode="match", seed=11, limit_s=240, spacing=30, terrain="open", stock=[500, 500, 300, 200],
             seats=[dict(strategy="rush", difficulty="extreme"), dict(strategy="boom", difficulty="hard")])
ISLANDS = dict(MATCH, terrain="islands", seats=[dict(age=3, difficulty="extreme"), dict(age=3, difficulty="extreme")])
# Ground shots of the elite skirmisher explode, so frames carry ``impacts``.
BLASTS = dict(ARENA, victory="sandbox",
              units=[dict(owner=1, kind="elite_skirmisher", pos=[9, y]) for y in (5, 7, 9, 11)]
              + [dict(owner=2, kind="knight", pos=[14, y]) for y in (6, 9)])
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
    def test_restore_rejects_a_different_placement_memory_for_one_seat(self):
        class CautiousSeat(LocalAI):
            def bind(self, cfg, owner, difficulty, rules, **settings):
                if owner == 2:
                    book = settings["book"]
                    siting = dict(book.get("siting", {}), remember_structures=remember,
                                  mobile_memory_s=seconds)
                    settings["book"] = dict(book, siting=siting)
                return super().bind(cfg, owner, difficulty, rules, **settings)

        self.scripts["p"] = CautiousSeat(**vars(self.scripts["p"]))
        remember, seconds = True, 0
        saved = self.fresh(SCRIPTED)
        saved.advance(2)
        self.assertFalse(saved.error)
        point = freeze(saved)
        self.assertEqual(freeze(restore(point, self.fresh(SCRIPTED))), point)
        for remember, seconds in ((False, 0), (True, 10)):
            with self.subTest(buildings=remember, mobile=seconds):
                fresh = self.fresh(SCRIPTED)
                self.assertEqual(bindings(saved)["scripts"]["1"], bindings(fresh)["scripts"]["1"])
                self.assertNotEqual(bindings(saved)["scripts"]["2"], bindings(fresh)["scripts"]["2"])
                before = freeze(fresh)
                with self.assertRaisesRegex(ReplayError, "PER"):
                    restore(point, fresh)
                self.assertEqual(freeze(fresh), before)

    def test_script_worker_policies_are_per_seat_and_bound_before_installing_a_point(self):
        default = self.fresh(SCRIPTED)
        for ai in (default.s.controllers[1], default.s.controllers[2]):
            self.assertTrue(ai.support.book["script_board_after_arrival"])
            self.assertNotIn("script_building_repair", ai.support.book)
            self.assertNotIn("script_local_deposit", ai.support.book)
        self.scripts["p"] = LocalAI(**dict(vars(script()), script_building_repair=True,
                                           script_local_deposit=True))
        original = self.fresh(SCRIPTED)
        for option in ("script_board_after_arrival", "script_building_repair", "script_local_deposit"):
            self.assertNotIn(option, self.profiles["match"].options)
            for seat in (1, 2):
                self.assertIs(original.s.controllers[seat].support.book[option], True)
            for old in (False, True):
                with self.subTest(option=option, legacy=old):
                    saved, fresh = self.fresh(SCRIPTED), self.fresh(SCRIPTED)
                    (saved if old else fresh).s.controllers[2].support.book[option] = False
                    self.assertEqual(bindings(saved)["scripts"]["1"], bindings(fresh)["scripts"]["1"])
                    self.assertNotEqual(bindings(saved)["scripts"]["2"], bindings(fresh)["scripts"]["2"])
                    saved.advance(2)
                    self.assertFalse(saved.error)
                    before = freeze(fresh)
                    with self.assertRaisesRegex(ReplayError, "PER"):
                        restore(freeze(saved), fresh)
                    self.assertEqual(freeze(fresh), before)

    def test_explicit_worker_policies_leave_the_other_setting_and_shared_book_alone(self):
        choices = ("script_board_after_arrival", "script_building_repair", "script_local_deposit")
        shared = self.profiles["match"].options

        class LegacySeat(LocalAI):
            def bind(self, cfg, owner, difficulty, rules, **settings):
                if owner == 2:
                    settings["book"] = {**settings["book"], disabled: False}
                return super().bind(cfg, owner, difficulty, rules, **settings)

        self.scripts["p"] = LegacySeat(**dict(vars(script()), script_building_repair=True,
                                              script_local_deposit=True))
        for disabled in choices:
            with self.subTest(disabled=disabled):
                seats = self.fresh(SCRIPTED).s.controllers
                for option in choices:
                    self.assertIs(seats[1].support.book[option], True)
                    self.assertIs(seats[2].support.book[option], option != disabled)
                    self.assertNotIn(option, shared)

    def test_strict_and_unassisted_packages_do_not_opt_in_to_building_tasks(self):
        for approx, gather in ((False, False), (True, False), (False, True)):
            with self.subTest(approximate=approx, gather=gather):
                self.scripts["p"] = LocalAI(**dict(vars(script()), approximate=approx, gather=gather))
                ai = self.fresh(SCRIPTED).s.controllers[1]
                self.assertFalse(ai.support.book.get("script_building_repair", False))
                self.assertFalse(ai.support.book.get("script_local_deposit", False))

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

    def test_first_restored_frame_keeps_the_explosions_of_its_tick(self):
        original = self.fresh(BLASTS)
        for _ in range(60):
            original.advance(1)
            if any(hit.get("exploded") for hit in original.impacts):
                break
        hits = original.snapshot()["impacts"]
        exploded = [hit for hit in hits if hit.get("exploded")]
        self.assertTrue(exploded and all(hit["kind"] == "elite_skirmisher" and hit["source"] for hit in exploded))
        copy = restore(freeze(original), self.fresh(BLASTS))
        self.assertEqual(copy.snapshot(), original.snapshot())
        self.assertEqual(copy.snapshot()["impacts"], hits)
        self.assertNotIn("impacts", copy.snapshot(1))       # still a referee fact
        original.advance(1)
        copy.advance(1)
        self.assertEqual(signature(copy), signature(original))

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
                    Point(9, good.state, good.blob), Point(8, good.state, b""),
                    Point(8.0, good.state, good.blob), Point(8, good.state, good.blob + b"extra"),
                    Point(8, good.state, good.blob + good.blob)):
            target = self.fresh(ARENA)
            before = freeze(target)
            with self.assertRaisesRegex(ReplayError, "恢复点无法使用"):
                restore(bad, target)
            self.assertEqual(freeze(target), before)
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
    def test_seat_branch_metadata_is_independent_of_hidden_enemy_orders(self):
        def branch_from_match(quiet):
            room = self.new_room()
            self.send("load", room, config=MATCH)
            self.assertNotIn("meta", self.send("view", room, seat=1))
            original = room.battle
            self.assertEqual(original.world.observe(1).visible, ())
            # Keep the opening identical. Only the unseen opponent's orders change.
            with patch.dict(original.s.controllers, {2: lambda view: ()} if quiet else {}):
                original.advance(6, sampled=room.sample)
            self.assertFalse(original.error)
            self.assertEqual(original.orders[2] == 0, quiet)
            self.assertEqual(original.world.observe(1).visible, ())
            state = self.send("branch", room, tick=6)
            seat_run = state["meta"]["run"]
            self.assertEqual(seat_run, self.send("sync", room)["meta"]["run"])
            self.assertEqual(seat_run, room.message(meta=True)["meta"]["run"])  # reconnect
            full = self.send("view", room, seat=None)["meta"]["run"]
            self.assertEqual(full, room.battle.run)
            self.assertEqual(full["parent"]["checksum"], original.world.checksum())
            self.assertEqual(full["parent"]["state"], freeze(original).state)
            self.assertEqual(seat_run, self.send("view", room, seat=1)["meta"]["run"])
            self.assertEqual(seat_run, self.send("view", room, seat=2)["meta"]["run"])
            self.assertEqual(full, self.send("view", room, seat=None)["meta"]["run"])
            # Compare the entire seat response, except for independent request and run identities.
            wire = json.loads(json.dumps(state))
            del wire["ack"], wire["meta"]["run"]["id"]
            parent = wire["meta"]["run"]["parent"]
            self.assertEqual(parent.pop("run"), original.run["id"])
            self.assertEqual(parent.pop("replay"), full["parent"]["replay"])
            for key in ("state", "checksum"):
                self.assertEqual(parent[key], "席位视角已隐藏")
                self.assertNotIn(full["parent"][key], json.dumps(state))
            return wire, full["parent"]

        quiet, first = branch_from_match(True)
        busy, second = branch_from_match(False)
        self.assertNotEqual(first["state"], second["state"])
        self.assertNotEqual(first["checksum"], second["checksum"])
        self.assertEqual(quiet, busy)

    def test_branch_from_the_past_keeps_the_original_run_and_its_files(self):
        original = self.load(ARENA, 40)
        self.send("view", seat=2)
        self.send("speed", speed=4)
        self.assertEqual(self.room.points.ticks, [0, 32])
        reference = restore(self.room.points.at(32), self.fresh(ARENA))
        at_front = signature(original)
        state = self.send("branch", tick=32)
        seat_run = state["meta"]["run"]
        run = self.send("view", seat=None)["meta"]["run"]
        self.assertEqual((seat_run["id"], seat_run["parent"]["tick"]), (run["id"], 32))
        self.assertEqual(seat_run, self.send("view", seat=2)["meta"]["run"])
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

    def record(self, seed, ticks=12):
        """One saved public match. Two seeds give two real, valid pairs."""
        battle = self.load(dict(MATCH, seed=seed), ticks)
        name = self.send("save")["saved"]
        self.send("clear")
        return name, battle

    def unpaired(self, name, text="不配对", room=None):
        """Watching works, listing and branching give the reason, and no battle starts."""
        room = room or self.new_room()
        before = self.files()
        with self.assertRaisesRegex(ValueError, text), room.store.points(name):
            pass
        with self.assertRaisesRegex(ValueError, text):
            self.send("branch", room, replay=name, tick=12)
        self.assertIsNone(room.battle)
        self.assertEqual(self.files(), before)

    def test_points_belong_to_the_content_of_one_replay(self):
        (a, _), (b, second) = self.record(11), self.record(17)
        store = self.room.store
        first, other = ((store.root / n).read_bytes() for n in (a, b))
        with store.points(a) as (_, body):
            self.assertEqual(body["replay"], dict(name=a, sha256=sha256(first).hexdigest(), run=body["run"]))
            self.assertEqual(json.loads(store.read(a))["meta"]["run"]["id"], body["run"])
        # The complete, valid recording B under the name of A, beside the untouched points of A.
        (store.root / a).write_bytes(other)
        shown = json.loads(store.read(a))
        self.assertEqual((shown["meta"]["run"]["id"], shown["meta"]["config"]["seed"]), (second.run["id"], 17))
        self.unpaired(a)
        # The points of B do not become those of A by their name either.
        kept = store._points(a).read_bytes()
        store._points(a).write_bytes(store._points(b).read_bytes())
        self.unpaired(a, "不属于这份回放")
        store._points(a).write_bytes(kept)
        # The same recording in another gzip container, then one with a single changed value.
        for raw in (gzip.compress(gzip.decompress(first)),
                    gzip.compress(gzip.decompress(first).replace(b'"seed":11', b'"seed":12', 1))):
            (store.root / a).write_bytes(raw)
            self.assertTrue(store.read(a))
            self.unpaired(a)
        (store.root / a).write_bytes(first[:-9])
        self.unpaired(a)
        (store.root / a).unlink()
        self.unpaired(a, "找不到该回放")
        (store.root / a).write_bytes(first)
        for name, seed in ((a, 11), (b, 17)):
            state = self.send("branch", room := self.new_room(), replay=name, tick=12)
            self.assertEqual((state["meta"]["config"]["seed"], room.battle.world.tick), (seed, 12))

    def test_a_copied_pair_continues_exactly_from_another_folder(self):
        name, original = self.record(11)
        with TemporaryDirectory() as folder:
            target = Store(folder)
            target.root.mkdir(parents=True)
            for path in (self.room.store.root / name, self.room.store._points(name)):
                shutil.copyfile(path, target.root / path.name)
            room = Room(self.profiles, target, self.scripts)
            self.send("branch", room, replay=name, tick=12)
            for _ in range(6):
                self.assertEqual(signature(room.battle), signature(original))
                original.advance(1)
                room.battle.advance(1)

    def test_points_without_a_binding_are_refused_by_name(self):
        name, _ = self.record(11)
        path = self.room.store._points(name)
        head, blobs = path.read_bytes().split(b"\n", 1)

        def rewrite(**changes):
            body = dict(json.loads(head)["payload"], **changes)
            path.write_bytes(branch.codec.encode(dict(payload=body, sha256=branch.codec.digest(body))) + b"\n" + blobs)
        rewrite(schema=branch.UNBOUND, replay=name)
        self.unpaired(name, "旧版保存，没有绑定")
        bound = json.loads(head)["payload"]["replay"]
        for replay in (name, None, {}, dict(bound, run="0" * 32), dict(bound, name="other")):
            rewrite(replay=replay)
            self.unpaired(name, "已损坏，或不属于")
        rewrite(replay=dict(bound, sha256="0" * 64))
        self.unpaired(name)
        rewrite(schema="sim.studio.points.v3")
        self.unpaired(name, "已损坏")
        rewrite()
        self.assertEqual(self.send("branch", self.new_room(), replay=name, tick=12)["status"]["tick"], 12)

    def test_replay_from_before_points_can_be_watched_only(self):
        name, _ = self.record(11)
        path = self.room.store.root / name
        self.room.store._points(name).unlink()
        old = json.loads(self.room.store.read(name))
        del old["meta"]["run"]
        path.write_bytes(gzip.compress(json.dumps(old, separators=(",", ":")).encode()))
        self.assertEqual(json.loads(self.room.store.read(name)), old)
        self.unpaired(name, "没有精确恢复点")

    def test_failed_save_leaves_nothing_and_the_match_as_it_was(self):
        original = self.load(ARENA, 40)
        before = signature(original)
        real = _Hashed.write

        def full(on_byte):
            def write(stream, data):
                if stream.stream.tell() + len(data) > on_byte:
                    raise OSError("disk full")
                return real(stream, data)
            return patch.object(_Hashed, "write", write)
        for limit in (0, 400):
            with full(limit), self.assertRaisesRegex(OSError, "disk full"):
                self.send("save")
            self.assertEqual((self.files(), self.room.saved), ({}, None))
        with patch("sim.studio.archive.publish", side_effect=OSError("disk full")):
            state = self.send("save")
        self.assertIn("恢复点未能保存", state["saveError"])
        self.assertEqual(list(self.files()), [state["saved"]])
        self.unpaired(state["saved"], "没有精确恢复点")
        again = self.send("save")        # a retry completes the same pair
        self.assertEqual((again["saved"], again["saveError"]), (state["saved"], None))
        self.assertEqual(signature(original), before)
        self.assertEqual(self.send("branch", self.new_room(), replay=again["saved"], tick=40)["status"]["tick"], 40)

    def test_imported_ai_continues_exactly_and_is_never_replaced(self):
        base = self.folder / "imports"
        standin.write(base)
        library = Library(base, converted.load("match", base))

        def bring(source, replace=None):
            chosen = library.select(packed({"p.per": source}))
            roots = chosen["roots"][chosen["entry"]]
            report = library.check(dict(token=chosen["token"], entry=chosen["entry"], per_root=roots["per_root"],
                                        xs_root=roots["xs_root"], civ="", require_civ=False,
                                        approximate=False, gather=False))
            return library.commit(dict(token=chosen["token"], check=report["id"], label="公开导入", version="1",
                                       replace=replace, accept=False))
        source = (b"(defrule (true) => (set-goal 1 1) (enable-timer 1 4) (disable-self))\n"
                  b"(defrule (timer-triggered 1) => (disable-timer 1) (set-goal 2 1))\n")
        key = bring(source)
        self.scripts = library.scripts()
        self.room.scripts = self.scripts
        original = self.load(dict(MATCH, seats=[dict(ai=key), {}]), 30)
        name = self.send("save")["saved"]
        room = self.new_room()
        self.send("branch", room, replay=name, tick=30)
        original.advance(20)
        room.battle.advance(20)
        self.assertEqual(signature(room.battle), signature(original))
        self.assertEqual(room.battle.latest[1]["steps"], original.latest[1]["steps"])
        bring(source.replace(b"2 1", b"2 7"), replace=key)
        self.scripts = library.scripts()
        with self.assertRaisesRegex(ValueError, "脚本或开局与原对局不同"):
            self.send("branch", self.new_room(), replay=name, tick=30)
        library.remove(key)
        self.scripts = library.scripts()
        with self.assertRaisesRegex(ValueError, "控制器"):
            self.send("branch", self.new_room(), replay=name, tick=30)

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
                    seat = await send(ws, "view", seat=1)
                    redacted = dict(parent, state="席位视角已隐藏", checksum="席位视角已隐藏")
                    self.assertEqual(seat["meta"]["run"]["parent"], redacted)
                async with http.ws_connect(url + "/control", origin=url) as ws:
                    reconnect = await ws.receive_json()
                    self.assertEqual((reconnect["seat"], reconnect["meta"]["run"]["parent"]), (1, redacted))
                    referee = await send(ws, "view", seat=None)
                    self.assertEqual(referee["meta"]["run"], branch["meta"]["run"])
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
                # Another real match under this name: still a replay, no longer a place to branch from.
                async with http.ws_connect(url + "/control", origin=url) as ws:
                    await ws.receive_json()
                    await send(ws, "load", config=dict(MATCH, seed=17, seats=[dict(ai="p"), {}]))
                    for _ in range(12):
                        await send(ws, "tick")
                    second = await send(ws, "save")
                    await send(ws, "clear")
                    root = next(d.rglob(parent["replay"])).parent
                    (root / parent["replay"]).write_bytes((root / second["saved"]).read_bytes())
                    status, body = await get("/api/replays/" + parent["replay"])
                    self.assertEqual((status, json.loads(body)["meta"]["config"]["seed"]), (200, 17))
                    status, body = await get("/api/points/" + parent["replay"])
                    self.assertEqual((status, json.loads(body)["points"]), (200, []))
                    self.assertIn("不配对", json.loads(body)["reason"])
                    refused = await send(ws, "branch", replay=parent["replay"], tick=12)
                    self.assertEqual(refused["type"], "error")
                    self.assertIn("不配对", refused["message"])
                    right = await send(ws, "branch", replay=second["saved"], tick=12)
                    self.assertEqual((right["meta"]["config"]["seed"], right["status"]["tick"]), (17, 12))
                for name in ("other.json", parent["replay"].replace("Z-", "Z-0")[:-9] + ".json.gz"):
                    status, body = await get("/api/points/" + name)
                    self.assertEqual((status, json.loads(body)["points"]), (200, []))
                    self.assertTrue(json.loads(body)["reason"])


if __name__ == "__main__":
    unittest.main()
