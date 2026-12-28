"""Executed work, private orders and action streams. No browser or game installation."""
from __future__ import annotations

from io import BytesIO
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from sim import Slot, converted
from sim.studio import activity, branch
from sim.studio.archive import Tape
from sim.studio.battle import Battle
from sim.studio.branch import Points
from sim.studio.film import Film, RECENT
from sim.studio.room import Room
from sim.studio.scenes import build
from sim.tests import studio_standin as standin
from sim.tests.studio_roster import Stage
from sim.tests.test_studio_inspection import frozen

CONTACT = {"id", "owner", "kind", "pos", "hp", "size", "group", "finished"}


def unit(frame, uid):
    return next(u for u in frame["units"] if u["id"] == f"u{uid}")


def run(stage):
    form, ids = stage.open()
    battle = Battle(form)
    return battle, Film(battle), ids


def orchard(width, height, *walls):
    rows = [["."] * width for _ in range(height)]
    for left, right, top, bottom in walls:
        for x in range(left, right + 1):
            rows[top][x] = rows[bottom][x] = "#"
        for y in range(top, bottom + 1):
            rows[y][left] = rows[y][right] = "#"
    return ["".join(row) for row in rows]


def wood(stage, role, x, y, tree_x, seat=1):
    tree = role + "_tree"
    stage.node(tree, "wood", (tree_x, y), 400, source="forest")
    stage.put(role, seat, "villager", x, y)
    stage.order(0, role, "gather", tree)


class Public(unittest.TestCase):
    def setUp(self):
        self.enterContext(standin.pinned())


class WorkerLifecycleTests(Public):
    """At each checkpoint compare engine, snapshot and the page's sparse row stream."""

    def start(self, stage):
        self.battle, self.log, self.ids = run(stage)
        self.w = self.battle.world
        return self.w.players[1].types["villager"].capacity

    def step(self):
        self.battle.advance(1, sampled=self.log.note)
        self.assertEqual(self.battle.error, "")
        return self.w.tick

    def worker(self, role):
        uid = self.ids[role]
        u = self.w.units[uid]
        view = unit(self.battle.snapshot(u.owner), uid)
        actions = self.log.news(u.owner, whole=True)

        def latest(stream):
            return next((r for r in reversed(actions[stream]) if r[1] == uid), None)

        act, load = latest("acts"), latest("loads")
        row = act + [None] * (12 - len(act))
        amount = load[3] if load and load[0] >= row[0] else row[9] or 0
        self.assertEqual((row[3], row[4], row[5], row[11]),
                         (view["act"], view.get("face"), view.get("on"), view.get("why")))
        self.assertEqual((latest("orders")[3], amount, row[8] or ""),
                         (view["order"], view["carrying"], view["cargo"]))
        self.assertEqual((view["order"], view["carrying"], view["cargo"]),
                         (u.order.verb, u.cargo, u.cargo_kind))
        if view["act"] == "unload":
            self.assertEqual(row[0], self.w.tick)
        return u, view

    def check(self, row, act, order="gather", on=None, why=None):
        self.assertEqual((row["act"], row["order"]), (act, order))
        for key, expected in (("on", on), ("why", why)):
            if expected is None:
                self.assertNotIn(key, row)
            else:
                self.assertEqual(row[key], expected)

    def deliveries(self, role):
        return [(e["target"], e["resource"], e["amount"]) for e in self.w.events
                if e["tick"] == self.w.tick and e["actor"] == self.ids[role] and e["event"] == "delivery"]

    def test_harvest_prep_yield_delivery_and_return_to_work(self):
        stage = Stage(["." * 36] * 20)
        stage.put("tc", 1, "town_center", 6, 10)
        wood(stage, "worker", 11.5, 10.5, 16.5)
        stage.put("watch", 2, "house", 32, 16)
        capacity = self.start(stage)
        w, uid = self.w, self.ids["worker"]
        u, tree = w.units[uid], w.nodes[self.ids["worker_tree"]]
        entry, seen = w.harvest._nodes[tree.id], {}
        for _ in range(129):
            pos, work, cargo, amount = u.pos, u.work, u.cargo, tree.amount
            prep, stock = entry.prep_left, w.players[1].stock[1]
            tick = self.step()
            u, row = self.worker("worker")
            act = row["act"]
            if act != "unload":
                self.assertEqual(self.deliveries("worker"), [])
                self.assertEqual(w.players[1].stock[1], stock)
            if act == "walk":
                self.check(row, act, on="wood")
                self.assertNotEqual(u.pos, pos)
                self.assertEqual((u.work, u.cargo, u.returning, u.blocked, tree.amount), (work, 0, False, 0, amount))
                if "unload" in seen:
                    self.assertEqual(tick, seen["unload"] + 1)
                    break
                self.assertEqual(u.work, 0)
            elif act == "chop":
                self.check(row, act, on="wood")
                self.assertFalse(u.returning)
                if entry.prep_left < prep:
                    self.assertEqual((u.work, u.cargo, tree.amount), (0, 0, amount))
                    act = "prep"
                else:
                    self.assertTrue(u.work > work or u.cargo > cargo)
                    self.assertEqual(amount - tree.amount, u.cargo - cargo)
                    if u.cargo == capacity and cargo < capacity:
                        act = "full"
            elif act == "return":
                self.check(row, act)
                self.assertEqual((u.returning, u.cargo, u.cargo_kind), (True, capacity, "wood"))
                self.assertNotEqual(u.pos, pos)
            else:
                self.check(row, "unload", on="town_center")
                self.assertEqual(self.deliveries("worker"), [(self.ids["tc"], "wood", capacity)])
                self.assertEqual(w.players[1].stock[1], stock + capacity)
                self.assertEqual((u.cargo, u.cargo_kind, u.returning), (0, "", False))
            seen.setdefault(act, tick)
        else:
            self.fail("worker did not resume gathering after delivery")
        self.assertEqual(list(seen), ["walk", "prep", "chop", "full", "return", "unload"])
        self.assertEqual(seen["return"], seen["full"] + 1)
        rows = self.log.news(1, whole=True)["acts"]
        self.assertEqual([r[0] for r in rows if r[1] == uid and r[3] == "unload"], [seen["unload"]])
        self.assertEqual(self.battle.failed[1], 0)

    def test_blocked_states_rejected_drop_and_recovery(self):
        stage = Stage(orchard(48, 28, (20, 26, 2, 8), (32, 40, 2, 8)))
        wood(stage, "no_depot", 13.5, 14.5, 14.5)
        stage.put("empty", 1, "villager", 10.5, 18.5)
        stage.put("mason", 1, "villager", 6.5, 14.5)
        stage.put("camp", 1, "lumber_camp", 8, 14, foundation=True)
        stage.order(1, "empty", "drop")
        stage.order(75, "no_depot", "drop")
        stage.order(80, "mason", "finish", "camp")
        stage.put("tc", 2, "town_center", 24, 18)
        wood(stage, "site", 18.5, 5.5, 23.5, seat=2)
        wood(stage, "depot", 35.5, 5.5, 37.5, seat=2)
        capacity = self.start(stage)
        w, camp = self.w, self.ids["camp"]
        amounts = {}
        for _ in range(79):
            tick = self.step()
            if tick == 2:
                self.assertEqual(self.battle.failed[1], 1)
                empty, row = self.worker("empty")
                self.check(row, "idle", "idle")
                self.assertEqual(empty.cargo, 0)
            for reason in ("site", "depot", "no_depot"):
                u, row = self.worker(reason)
                if tick == 78:
                    self.assertEqual(row["why"], reason)
                if reason == "site":
                    if u.blocked:
                        self.check(row, "wait", on="wood", why=reason)
                        self.assertEqual((u.work, u.cargo, u.returning), (0, 0, False))
                    continue
                if not u.returning or (reason == "depot" and not u.blocked):
                    continue
                self.check(row, "wait", why=reason)
                self.assertEqual((u.cargo, u.cargo_kind), (capacity, "wood"))
                amount = w.nodes[self.ids[reason + "_tree"]].amount
                self.assertEqual(amount, amounts.setdefault(reason, amount))
                if reason == "no_depot":
                    self.assertGreater(w.units[camp].builders_needed, 0)
                    self.assertEqual(u.blocked, 0)
        self.assertEqual(set(amounts), {"depot", "no_depot"})
        self.assertEqual(self.battle.failed[1], 2)
        stock = w.players[1].stock[1]
        built = resumed = delivered = False
        for _ in range(110):
            self.step()
            u, row = self.worker("no_depot")
            if w.units[camp].builders_needed:
                continue
            if not built:
                self.assertTrue(any(e["event"] == "constructed" and e["actor"] == camp for e in w.events))
                built = True
            if delivered:
                self.check(row, "walk", on="wood")
                self.assertEqual(u.cargo, 0)
                break
            if row["act"] == "return":
                self.check(row, "return")
                self.assertEqual((u.cargo, u.returning), (capacity, True))
                resumed = True
            if row["act"] == "unload":
                self.assertTrue(resumed)
                self.check(row, "unload", on="lumber_camp")
                self.assertEqual(self.deliveries("no_depot"), [(camp, "wood", capacity)])
                self.assertEqual((w.players[1].stock[1], u.cargo), (stock + capacity, 0))
                delivered = True
        else:
            self.fail("the completed camp did not restore delivery and gathering")

    def test_revoking_walk_wait_chop_and_return_clears_deed_but_keeps_cargo(self):
        stage = Stage(orchard(48, 28, (28, 34, 2, 8), (36, 44, 2, 8)))
        stage.put("tc", 1, "town_center", 6, 16)
        stage.put("watch", 2, "house", 44, 24)
        for role, x, y, tree, tick in (("walker", 8.5, 22.5, 12, 4), ("chopper", 11.5, 16.5, 14.5, 30),
                                       ("site", 27.5, 5.5, 31.5, 6), ("depot", 39.5, 5.5, 41.5, 75)):
            wood(stage, role, x, y, tree)
            stage.order(tick, role, "idle")
        stage.order(33, "chopper", "move", point=(11.5, 20.5))
        stage.order(40, "chopper", "drop")
        wood(stage, "returner", 15.5, 12.5, 16.5)
        capacity = self.start(stage)
        idle = {5: [("walker", 0)], 7: [("site", 0)], 76: [("depot", capacity)]}
        delivered = cancel = None
        for _ in range(94):
            tick = self.step()
            for role, amount in idle.get(tick, ()):
                u, row = self.worker(role)
                self.check(row, "idle", "idle")
                self.assertEqual((u.blocked, u.returning, u.cargo), (0, False, amount))
                if role == "walker":
                    self.assertEqual(u.work, 0)
                elif role == "chopper" and amount:
                    self.assertEqual(row["face"], prior_face)
                if amount:
                    self.assertEqual(u.cargo_kind, "wood")
            if tick == 4:
                self.check(self.worker("walker")[1], "walk", on="wood")
            if tick == 6:
                self.check(self.worker("site")[1], "wait", on="wood", why="site")
            if tick == 75:
                u, row = self.worker("depot")
                self.check(row, "wait", why="depot")
                self.assertEqual(u.cargo, capacity)
            u, row = self.worker("chopper")
            if tick == 30:
                self.check(row, "chop", on="wood")
                partial, prior_face = u.cargo, row["face"]
                self.assertTrue(0 < partial < capacity)
                idle.setdefault(31, []).append(("chopper", partial))
            if tick in (34, 41):
                dropping = tick == 41
                self.check(row, "return" if dropping else "walk", "drop" if dropping else "move")
                self.assertEqual((u.cargo, u.cargo_kind, u.returning), (partial, "wood", dropping))
                stock = self.w.players[1].stock[1]
            if tick > 41 and row["act"] == "unload":
                self.check(row, "unload", "idle", "town_center")
                self.assertEqual(self.deliveries("chopper"), [(self.ids["tc"], "wood", partial)])
                self.assertEqual((self.w.players[1].stock[1], u.cargo, u.cargo_kind), (stock + partial, 0, ""))
                delivered = tick
                idle.setdefault(tick + 1, []).append(("chopper", 0))
            u, row = self.worker("returner")
            if cancel is None and row["act"] == "return":
                self.assertEqual((u.cargo, u.returning), (capacity, True))
                self.battle.s.controllers[1].rows.extend([
                    (tick, u.id, "idle", {}), (tick + 2, u.id, "move", {"point": (15.5, 16.5)})])
                cancel = tick + 1
                idle.setdefault(cancel, []).append(("returner", capacity))
            elif cancel and tick == cancel + 2:
                self.check(row, "walk", "move")
                self.assertEqual((u.returning, u.cargo, u.cargo_kind), (False, capacity, "wood"))
        self.assertLess(delivered or 94, 94)
        self.assertLessEqual((cancel or 94) + 2, 94)
        self.assertEqual(self.battle.failed[1], 0)

    def test_switch_resource_returns_old_cargo_then_delivers_depleted_gold(self):
        stage = Stage(["." * 36] * 24)
        stage.put("tc", 1, "town_center", 8, 12)
        wood(stage, "worker", 12.5, 12.5, 13.5)
        stage.put("watch", 2, "house", 32, 20)
        stage.node("gold", "gold", (13.5, 8.5), 3, source="gold_vein")
        stage.order(25, "worker", "gather", "gold")
        self.start(stage)
        gold = self.w.players[1].stock[2]
        expected = [
            ("chop", "wood", "wood", "gather"), ("return", None, "wood", "gather"),
            ("unload", "town_center", "", "gather"), ("walk", "gold", "", "gather"),
            ("mine", "gold", "gold", "gather"), ("return", None, "gold", "gather"),
            ("unload", "town_center", "", "idle"), ("idle", None, "", "idle"),
        ]
        for _ in range(119):
            tick = self.step()
            u, row = self.worker("worker")
            if tick >= 26 and row["act"] == "return" and u.cargo_kind == "wood":
                self.assertNotIn("on", row)
                self.assertTrue(u.returning)
            if (row["act"], row.get("on"), row["cargo"], row["order"]) == expected[0]:
                expected.pop(0)
                if not expected:
                    self.assertEqual(u.cargo, 0)
                    break
        self.assertEqual(expected, [])
        self.assertEqual(self.battle.failed[1], 0)
        self.assertEqual(self.w.players[1].stock[2], gold + 3)
        self.assertTrue(any(e["event"] == "depleted" and e["actor"] == u.id for e in self.w.events))


def three_seats():
    return [Slot(k, stock=(500,) * 4, age=4) for k in (1, 2, 3)]


def hidden(active):
    stage = Stage(orchard(64, 36, (19, 23, 12, 16)), slots=three_seats())
    stage.put("tc1", 1, "town_center", 6, 14)
    wood(stage, "v1", 9.5, 14.5, 11.5)
    stage.put("scout1", 1, "scout", 13.5, 14.5)

    # Stationary seat-2 units directly inside scout1's sight (same positions in both branches).
    stage.put("tc2_vis", 2, "town_center", 16, 14)
    stage.put("v2_vis", 2, "villager", 18.5, 14.5)
    stage.node("walled_tree", "wood", (21.5, 14.5), 400, source="forest")

    # Far east (x >= 46): completely outside seat 1's sight.
    stage.put("tc2_hid", 2, "town_center", 52, 8)
    stage.put("v2_hid", 2, "villager", 49.5, 8.5)
    stage.node("wood2_hid", "wood", (47.5, 8.5), 400, source="forest")
    stage.put("arch2_hid", 2, "archer", 48, 24)
    stage.put("mang2_hid", 2, "mangonel", 48, 28)
    stage.put("victim3_hid", 3, "villager", 52, 24, hp=5)
    stage.put("house3_hid", 3, "house", 53, 28)

    if active:
        # Extra hidden entities to ensure internal IDs/counts do not shift seat 1's view.
        stage.put("extra2_hid", 2, "knight", 56, 14)
        stage.node("extra_gold", "gold", (58.5, 14.5), 300, source="gold_vein")
        # Private orders on visible stationary contacts (must not leak to seat 1).
        stage.order(0, "tc2_vis", "research", item="wheelbarrow")
        stage.order(0, "v2_vis", "gather", "walled_tree")
        # Hidden fog-of-war production, gathering, archery kill, and area-weapon splash.
        stage.order(0, "tc2_hid", "train", item="villager")
        stage.order(0, "v2_hid", "gather", "wood2_hid")
        stage.order(1, "arch2_hid", "attack", "victim3_hid")
        stage.order(1, "mang2_hid", "attack", "house3_hid")
    return run(stage)


class SingleSeatFogVisibilityTests(Public):
    def test_old_studio_points_are_refused_even_when_the_engine_matches(self):
        battle = Battle(build(dict(mode="match", seats=[{}, {}]), standin.profiles()["match"], scripts={}))
        saved = branch.Saved("sample.gz", "0" * 64, battle.run["id"])
        points = Points(battle)
        self.assertEqual(points.ticks, [0])
        data = branch.pack(battle, points, saved)
        self.assertEqual(branch.header(BytesIO(data), saved.name)["version"], branch.version())
        with patch.object(branch, "STUDIO", "changed"), patch.object(branch, "_studio", return_value="changed"):
            with self.assertRaisesRegex(ValueError, "另一版本"):
                branch.header(BytesIO(data), saved.name)

    def same_view(self, left, right):
        a, b = left[0], right[0]
        self.assertEqual((a.error, b.error), ("", ""))
        quiet, active = a.snapshot(1), b.snapshot(1)
        self.assertEqual(quiet, active)
        self.assertEqual(json.dumps(quiet, allow_nan=False), json.dumps(active, allow_nan=False))
        self.assertEqual(left[1].news(1), right[1].news(1))
        return active

    def test_hidden_combat_production_and_visible_contact_orders(self):
        left, right = hidden(False), hidden(True)
        quiet, log, old = left
        active, film, ids = right
        seen = set()
        for tick in range(29):
            if tick:
                for battle, stream, _ in (left, right):
                    battle.advance(1, sampled=stream.note)
            own = self.same_view(left, right)
            self.assertEqual(activity.rows(quiet.world, quiet.tracks, 1), activity.rows(active.world, active.tracks, 1))
            for battle in (quiet, active):
                self.assertEqual(activity.fallen(battle.tracks, (1,)), [])
            self.assertFalse({"flights", "impacts", "arrivals", "auras", "fallen"} & own.keys())
            self.assertEqual([s["owner"] for s in own["stats"]], ["1"])
            contacts = [u for u in own["units"] if u["owner"] != "1"]
            self.assertEqual(sorted((u["owner"], u["kind"]) for u in contacts),
                             [("2", "town_center"), ("2", "villager")])
            for contact in contacts:
                self.assertEqual(set(contact), CONTACT)
            ref = active.snapshot()
            seen.update(k for k in ("flights", "impacts") if ref.get(k))
            if any(f["owner"] == "3" for f in ref.get("fallen", ())):
                seen.add("fallen")
            if unit(ref, ids["v2_hid"])["act"] == "chop":
                seen.add("chop")
        self.assertEqual(seen, {"flights", "impacts", "fallen", "chop"})
        whole = film.news(1, whole=True)
        self.assertEqual(log.news(1, whole=True), whole)
        self.assertEqual(set(whole), {"from", "to", "base", "acts", "loads", "orders"})
        for key in ("acts", "base", "loads", "orders"):
            self.assertTrue(all(row[2] == 1 and row[3] != "fell" for row in whole[key]))

        self.assertNotEqual(quiet.world.checksum(), active.world.checksum())
        self.assertNotEqual(quiet.snapshot(), ref)
        for role in ("tc2_vis", "v2_vis"):
            self.assertEqual(unit(quiet.snapshot(), old[role])["act"], "idle")
        tc, worker = unit(ref, ids["tc2_vis"]), unit(ref, ids["v2_vis"])
        self.assertEqual((tc["act"], tc["queue"]), ("produce", ["wheelbarrow"]))
        self.assertEqual((worker["act"], worker["why"]), ("wait", "site"))
        before, after = log.news(whole=True), film.news(whole=True)
        self.assertNotEqual(before, after)
        self.assertEqual((before["shots"], before["hits"]), ([], []))
        self.assertTrue(after["shots"] and after["hits"])
        self.assertTrue(any(r[3] == "fell" and r[2] == 3 for r in after["acts"]))

    def test_hidden_cargo_and_passengers_on_return_to_sight(self):
        def coast(loaded):
            stage = Stage(["." * 48] * 18 + ["~" * 48] * 10)
            stage.put("tc1", 1, "town_center", 6, 12)
            stage.put("scout1", 1, "scout", 14.5, 14.5)
            stage.put("v2", 2, "villager", 30.5, 14.5)
            stage.node("oak", "wood", (31.5, 14.5), 400, source="forest")
            stage.put("tr2", 2, "transport", 30.5, 18.6)
            if loaded:
                stage.put("k2", 2, "knight", 30.5, 17.5)
                stage.order(0, "v2", "gather", "oak")
                stage.order(0, "k2", "board", "tr2")
            stage.order(30, "v2", "move", point=(16.5, 14.5))
            stage.order(30, "tr2", "move", point=(16.5, 18.6))
            return run(stage)

        empty, loaded = coast(False), coast(True)
        both = False
        for _ in range(60):
            for battle, stream, _ in (empty, loaded):
                battle.advance(1, sampled=stream.note)
            contacts = [u for u in self.same_view(empty, loaded)["units"] if u["owner"] == "2"]
            both |= {"villager", "transport"} <= {u["kind"] for u in contacts}
            for contact in contacts:
                self.assertEqual(set(contact), CONTACT)
        self.assertTrue(both)
        self.assertEqual(empty[1].news(1, whole=True), loaded[1].news(1, whole=True))
        self.assertNotEqual(empty[1].news(whole=True), loaded[1].news(whole=True))
        for (battle, _, ids), occupied in ((empty, False), (loaded, True)):
            ref = battle.snapshot()
            worker = unit(ref, ids["v2"])
            self.assertEqual(unit(ref, ids["tr2"])["crew"], int(occupied))
            self.assertEqual(worker["cargo"], "wood" if occupied else "")
            if occupied:
                self.assertGreater(worker["carrying"], 0)
            else:
                self.assertEqual(worker["carrying"], 0)

    def test_room_switch_to_referee(self):
        rooms = []
        for active in (False, True):
            battle = hidden(active)[0]
            room = Room(standin.profiles(), None)
            room.adopt(battle, Tape(battle), Points(battle), seat=1)
            rooms.append(room)
        for tick in range(21):
            for room in rooms:
                if tick:
                    room.battle.advance(1, sampled=room.sample)
            self.assertEqual(rooms[0].message(), rooms[1].message())
        a, b = (room.command(dict(id=1, op="view", seat=None)) for room in rooms)
        self.assertNotEqual(a["frame"], b["frame"])
        self.assertNotEqual(a["actions"], b["actions"])
        self.assertTrue(b["actions"]["shots"])
        self.assertEqual(a["actions"]["shots"], [])

    def test_each_view_consumes_only_its_own_delivery_cursor(self):
        battle, log, _ = hidden(True)
        for ticks in (0, 8):
            if ticks:
                battle.advance(ticks, sampled=log.note)
            first = log.news(1)
            referee = log.news()
            second = log.news(2)
            self.assertTrue(first["acts"] and second["acts"])
            for seat, own in ((1, first), (2, second)):
                for name in ("acts", "loads", "orders"):
                    self.assertEqual(own[name], [r for r in referee[name] if r[2] == seat])
                self.assertEqual(log.news(seat)["acts"], [])
            self.assertEqual(log.news()["acts"], [])


class ProjectionChecks:
    """Shared checks use the normal row limit and the specified profile's systems."""

    def test_film_recent_eviction_must_not_leak_unseen_fog_activity_to_single_seat(self):
        def make_branch(busy):
            stage = Stage(["." * 64] * 40, slots=three_seats())
            stage.put("tc1", 1, "town_center", 6, 10)
            wood(stage, "v1", 9.5, 10.5, 11.5)
            stage.put("castle3", 3, "castle", 58, 20)
            if busy:
                for i in range(64):
                    stage.put(i, 2, "archer", 52 + (i % 8) * 0.5, 6 + (i // 8) * 3.5)
                    stage.order(1, i, "attack", "castle3")
            return run(stage)

        quiet, left, _ = make_branch(False)
        busy, right, _ = make_branch(True)
        self.assertEqual(left.news(1), right.news(1))
        quiet.advance(135, sampled=left.note)
        busy.advance(135, sampled=right.note)
        self.assertEqual((quiet.error, busy.error, quiet.world.tick, busy.world.tick), ("", "", 135, 135))
        self.assertEqual(quiet.snapshot(1), busy.snapshot(1))
        self.assertNotEqual(quiet.snapshot(), busy.snapshot())
        self.assertEqual(RECENT, 8000)
        self.assertGreater(right.lost, 0)
        self.assertEqual(left.lost, 0)
        delta = left.news(1)
        self.assertTrue(delta["acts"])
        self.assertNotIn("from", delta)
        self.assertEqual(delta, right.news(1))
        full = left.news(1, whole=True)
        self.assertEqual(full["from"], 0)
        self.assertEqual(full, right.news(1, whole=True))
        self.assertGreater(right.news(whole=True)["from"], 0)

    def test_activity_rows_must_not_mutate_world_aura_cache_when_gatherer_is_held_up(self):
        # Explicit synthetic aura in both profiles. No depot and no aura source.
        stage = Stage(["." * 30] * 20, extra={"auras": {"effects": [
            {"name": "haste", "source": "town_center", "targets": ["villager"], "radius": 8, "speed": 1.2},
        ]}})
        wood(stage, "v1", 5.5, 5.5, 6.5)
        battle, log, ids = run(stage)
        w, uid = battle.world, ids["v1"]
        for _ in range(120):
            battle.advance(1)
            if w.units[uid].returning:
                break
        self.assertTrue(w.units[uid].returning)
        self.assertEqual(battle.error, "")
        w._aura_specs = None
        before = frozen(w)
        row = activity.rows(w, battle.tracks, 1)[uid]
        self.assertEqual((row["act"], row.get("why")), ("wait", "no_depot"))
        self.assertEqual(frozen(w), before)
        log.note(battle)
        self.assertEqual(log.news(1)["acts"][-1][11], "no_depot")
        self.assertEqual(frozen(w), before)


class PublicProjectionTests(ProjectionChecks, Public):
    pass


@unittest.skipUnless(os.environ.get("AOE2_TEST_PROFILES"), "set AOE2_TEST_PROFILES to local live-v1 parent")
class LiveProjectionTests(ProjectionChecks, unittest.TestCase):
    def setUp(self):
        # Only replace Stage's profile provider. All production digests remain pinned.
        profile = converted.load("match", Path(os.environ["AOE2_TEST_PROFILES"]))
        self.assertEqual(profile.rules.fingerprint, converted.LIVE)
        self.enterContext(patch.object(standin, "profiles", return_value={"match": profile}))


if __name__ == "__main__":
    unittest.main()
