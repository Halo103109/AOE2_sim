"""Targeted pure-Python regressions for worker activity stages and single-seat fog isolation.

Covers ROADMAP Phase 2 C02 / D03 / D06 using only public rules (``studio_standin``), without a
browser or ``aiohttp``. Every worker-stage assertion cross-checks the projected Studio row
(``Battle.snapshot`` / ``activity.rows`` / ``Film.news``) against the underlying engine state
and events. Single-seat visibility tests compare two branches that differ only in hidden enemy
activity (or private enemy orders/cargo) alongside referee-side positive controls.

Two existing production defects uncovered during this verification are retained as strict
``@unittest.expectedFailure`` tests with unweakened assertions and documented in
``docs/activity-visibility.md`` without modifying production code.
"""
from __future__ import annotations

import json
import unittest

from sim import Slot
from sim.studio import activity
from sim.studio.archive import Tape
from sim.studio.battle import Battle
from sim.studio.branch import Points
from sim.studio.film import Film, RECENT
from sim.studio.room import Room
from sim.tests import studio_standin as standin
from sim.tests.studio_roster import Stage
from sim.tests.test_studio_inspection import frozen

PUBLIC_CONTACT_KEYS = {"id", "owner", "kind", "pos", "hp", "size", "group", "finished"}
PRIVATE_ACTIVITY_KEYS = {
    "act", "face", "on", "struck", "aimIn", "why",
    "order", "queue", "carrying", "cargo", "crew",
    "maxHp", "sight", "range", "attack", "armor", "shield", "speed",
    "action", "destination", "aimPoint", "targetKind", "targetOwner",
    "cooldownTicks", "windupTicks", "aura",
}
REFEREE_ONLY_FRAME_KEYS = {"flights", "impacts", "arrivals", "auras"}


def _unit_row(frame: dict, uid: int) -> dict:
    return next(u for u in frame["units"] if u["id"] == f"u{uid}")


def _film_told(actions: dict, tick: int) -> dict[int, list]:
    out: dict[int, list] = {}
    for row in actions.get("base", []) + actions["acts"]:
        if row[0] <= tick:
            out[row[1]] = row + [None] * (12 - len(row))
    return out


def _film_latest(actions: dict, stream: str, uid: int, tick: int):
    return next((row for row in reversed(actions[stream]) if row[1] == uid and row[0] <= tick), None)


def _film_load(actions: dict, uid: int, tick: int) -> int:
    act_row = _film_told(actions, tick)[uid]
    load_row = _film_latest(actions, "loads", uid, tick)
    if load_row and load_row[0] >= act_row[0]:
        return load_row[3]
    return act_row[9] or 0


def _encode(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))


class _Pinned(unittest.TestCase):
    def setUp(self):
        self.enterContext(standin.pinned())


class WorkerLifecycleTests(_Pinned):
    """Verify all six worker stages against real engine state and events."""

    def test_six_stage_gather_cycle_with_harvest_prep_delivery_and_return_to_work(self):
        """Going to work -> harvest prep & yield -> full return -> delivery -> next approach."""
        stage = Stage(["." * 36] * 20)
        stage.put("tc", 1, "town_center", 6, 10)
        stage.node("oak", "wood", (16.5, 10.5), 400, source="forest")
        stage.put("worker", 1, "villager", 11.5, 10.5)
        stage.put("watch", 2, "house", 32, 16)
        stage.order(0, "worker", "gather", "oak")
        form, ids = stage.open()
        battle = Battle(form)
        log = Film(battle)
        w = battle.world
        wid, tc_id, node_id = ids["worker"], ids["tc"], ids["oak"]
        capacity = w.players[1].types["villager"].capacity

        walk_ticks: list[int] = []
        prep_ticks: list[int] = []
        yield_ticks: list[int] = []
        full_chop_tick: int | None = None
        return_ticks: list[int] = []
        delivery_tick: int | None = None
        post_delivery_walk: int | None = None

        for tick in range(1, 130):
            u = w.units[wid]
            node = w.nodes[node_id]
            entry = w.harvest._nodes[node_id]
            before_pos = u.pos
            before_work = u.work
            before_cargo = u.cargo
            before_node = node.amount
            before_prep = entry.prep_left
            before_wood = w.players[1].stock[1]

            battle.advance(1, sampled=log.note)
            self.assertEqual(battle.error, "")

            u = w.units[wid]
            snap = _unit_row(battle.snapshot(1), wid)
            tick_events = [e for e in w.events if e["tick"] == tick and e.get("actor") == wid]
            deliveries = [e for e in tick_events if e["event"] == "delivery"]
            act = snap["act"]

            if delivery_tick is None and not prep_ticks and act == "walk":
                # Stage 1 (正在去工作): gather order accepted, moving toward tree, zero work/cargo.
                self.assertEqual(u.order.verb, "gather")
                self.assertNotEqual(u.pos, before_pos)
                self.assertEqual((u.work, u.cargo, u.returning, u.blocked), (0, 0, False, 0))
                self.assertEqual(node.amount, before_node)
                self.assertEqual(deliveries, [])
                self.assertEqual((snap["order"], snap["on"], snap["carrying"], snap["cargo"]),
                                 ("gather", "wood", 0, ""))
                self.assertNotIn("why", snap)
                walk_ticks.append(tick)
            elif delivery_tick is None and act == "chop":
                # Stage 3 (实际采集): either preparing the tree (prep_left drops) or adding work/cargo.
                self.assertEqual(u.order.verb, "gather")
                self.assertFalse(u.returning)
                self.assertEqual((snap["order"], snap["on"], snap["carrying"]), ("gather", "wood", u.cargo))
                self.assertNotIn("why", snap)
                if entry.prep_left < before_prep:
                    self.assertEqual((u.work, u.cargo, node.amount), (0, 0, before_node))
                    prep_ticks.append(tick)
                else:
                    self.assertTrue(u.work > before_work or u.cargo > before_cargo)
                    self.assertEqual(before_node - node.amount, u.cargo - before_cargo)
                    yield_ticks.append(tick)
                    if u.cargo == capacity and before_cargo < capacity:
                        full_chop_tick = tick
            elif delivery_tick is None and act == "return":
                # Stage 4 (返程携带): full cargo, returning toward depot, stock not yet credited.
                self.assertEqual((u.order.verb, u.returning, u.cargo, u.cargo_kind),
                                 ("gather", True, capacity, "wood"))
                self.assertNotEqual(u.pos, before_pos)
                self.assertEqual(w.players[1].stock[1], before_wood)
                self.assertEqual(deliveries, [])
                self.assertEqual((snap["order"], snap["carrying"], snap["cargo"]),
                                 ("gather", capacity, "wood"))
                self.assertNotIn("on", snap)
                self.assertNotIn("why", snap)
                return_ticks.append(tick)
            elif act == "unload":
                # Stage 5 (交付清空): exact delivery event tick clears cargo and credits stock.
                self.assertEqual(len(deliveries), 1)
                self.assertEqual(
                    (deliveries[0]["target"], deliveries[0]["resource"], deliveries[0]["amount"]),
                    (tc_id, "wood", capacity),
                )
                self.assertEqual(w.players[1].stock[1], before_wood + capacity)
                self.assertEqual((u.cargo, u.cargo_kind, u.returning, u.order.verb), (0, "", False, "gather"))
                self.assertEqual((snap["on"], snap["carrying"], snap["cargo"], snap["order"]),
                                 ("town_center", 0, "", "gather"))
                self.assertNotIn("why", snap)
                delivery_tick = tick
            elif delivery_tick is not None and tick == delivery_tick + 1:
                # Immediately after delivery, ongoing gather resumes empty walk back to tree.
                self.assertEqual((u.order.verb, u.cargo, u.returning), ("gather", 0, False))
                self.assertNotEqual(u.pos, before_pos)
                self.assertEqual((snap["act"], snap["on"], snap["carrying"], snap["cargo"]),
                                 ("walk", "wood", 0, ""))
                post_delivery_walk = tick
                break

        self.assertEqual(battle.failed[1], 0)
        self.assertTrue(walk_ticks)
        self.assertTrue(prep_ticks)
        self.assertTrue(yield_ticks)
        self.assertIsNotNone(full_chop_tick)
        self.assertTrue(return_ticks)
        self.assertEqual(return_ticks[0], full_chop_tick + 1)
        self.assertIsNotNone(delivery_tick)
        self.assertEqual(post_delivery_walk, delivery_tick + 1)

        # Verify Film seat-1 stream matches every transition and cargo increment between acts rows.
        actions = log.news(1, whole=True)
        self.assertEqual(_film_latest(actions, "orders", wid, walk_ticks[0])[3], "gather")
        self.assertEqual(_film_told(actions, walk_ticks[0])[wid][3], "walk")
        self.assertEqual(_film_told(actions, prep_ticks[0])[wid][3], "chop")
        self.assertEqual(_film_told(actions, full_chop_tick)[wid][3], "chop")
        self.assertEqual(_film_load(actions, wid, full_chop_tick), capacity)
        self.assertEqual(_film_told(actions, return_ticks[0])[wid][3], "return")
        self.assertIsNone(_film_told(actions, return_ticks[0])[wid][5])
        self.assertEqual(_film_load(actions, wid, return_ticks[0]), capacity)
        unload_rows = [r for r in actions["acts"] if r[1] == wid and r[3] == "unload"]
        self.assertEqual(len(unload_rows), 1)
        self.assertEqual((unload_rows[0][0], unload_rows[0][5]), (delivery_tick, "town_center"))
        self.assertEqual(_film_load(actions, wid, delivery_tick), 0)
        self.assertEqual(_film_told(actions, post_delivery_walk)[wid][3], "walk")
        self.assertEqual(_film_told(actions, post_delivery_walk)[wid][5], "wood")

    def test_blocked_states_no_depot_recovery_and_rejected_drop(self):
        """Verify why='site', why='depot', why='no_depot', rejected drop, and recovery on camp finish."""
        rows = [list("." * 48) for _ in range(28)]
        # Enclosure 1 (x=20..26, y=2..8): walls around a tree for why="site".
        for x in range(20, 27):
            rows[2][x] = rows[8][x] = "#"
        for y in range(2, 9):
            rows[y][20] = rows[y][26] = "#"
        # Enclosure 2 (x=32..40, y=2..8): walls around both villager and tree for why="depot".
        for x in range(32, 41):
            rows[2][x] = rows[8][x] = "#"
        for y in range(2, 9):
            rows[y][32] = rows[y][40] = "#"

        # Case 1: Seat 1 has NO finished depot yet (only a foundation) -> why="no_depot",
        # rejected manual drops, then mason finishes camp -> return -> unload -> walk.
        stage = Stage(["".join(r) for r in rows])
        stage.node("oak1", "wood", (14.5, 14.5), 400, source="forest")
        stage.put("no_depot_w", 1, "villager", 13.5, 14.5)
        stage.put("empty_w", 1, "villager", 10.5, 18.5)
        stage.put("mason", 1, "villager", 6.5, 14.5)
        stage.put("camp", 1, "lumber_camp", 8, 14, foundation=True)
        stage.order(0, "no_depot_w", "gather", "oak1")
        # Attempt rejected drops: empty villager at tick 1, full villager with no finished depot at tick 75.
        stage.order(1, "empty_w", "drop")
        stage.order(75, "no_depot_w", "drop")
        # Finish the lumber camp starting at tick 80.
        stage.order(80, "mason", "finish", "camp")

        # Case 2: Seat 2 has a finished TC, one site-blocked worker, and one depot-blocked worker.
        stage.put("tc2", 2, "town_center", 24, 18)
        stage.node("walled_oak", "wood", (23.5, 5.5), 400, source="forest")
        stage.put("site_w", 2, "villager", 18.5, 5.5)
        stage.order(0, "site_w", "gather", "walled_oak")
        stage.node("trapped_oak", "wood", (37.5, 5.5), 400, source="forest")
        stage.put("depot_w", 2, "villager", 35.5, 5.5)
        stage.order(0, "depot_w", "gather", "trapped_oak")

        form, ids = stage.open()
        battle = Battle(form)
        log = Film(battle)
        w = battle.world
        nd_id, emp_id, camp_id = ids["no_depot_w"], ids["empty_w"], ids["camp"]
        site_id, depot_id = ids["site_w"], ids["depot_w"]
        oak1_id, trapped_id = ids["oak1"], ids["trapped_oak"]
        capacity = w.players[1].types["villager"].capacity

        # Advance 79 ticks: enough for empty_w rejection, site_w block, depot_w full block, and no_depot_w full wait + drop rejection.
        saw_no_depot = False
        saw_site = False
        saw_depot = False
        no_depot_node_amount = None
        depot_node_amount = None

        for tick in range(1, 80):
            battle.advance(1, sampled=log.note)
            self.assertEqual(battle.error, "")
            snap1 = battle.snapshot(1)
            snap2 = battle.snapshot(2)

            # Empty drop at tick 1 was rejected and never fabricated return/unload.
            if tick == 2:
                self.assertEqual(battle.failed[1], 1)
                erow = _unit_row(snap1, emp_id)
                self.assertEqual((erow["act"], erow["order"], erow["carrying"]), ("idle", "idle", 0))

            # Site-blocked villager on seat 2: order is gather, blocked > 0, zero work/cargo, why='site'.
            su = w.units[site_id]
            srow = _unit_row(snap2, site_id)
            if su.blocked > 0:
                self.assertEqual((su.order.verb, su.work, su.cargo, su.returning), ("gather", 0, 0, False))
                self.assertEqual((srow["act"], srow.get("why"), srow.get("on"), srow["order"]),
                                 ("wait", "site", "wood", "gather"))
                saw_site = True

            # Depot-blocked villager on seat 2: full cargo, returning=True, blocked > 0, node stops depleting.
            du = w.units[depot_id]
            drow = _unit_row(snap2, depot_id)
            if du.returning and du.blocked > 0:
                if depot_node_amount is None:
                    depot_node_amount = w.nodes[trapped_id].amount
                else:
                    self.assertEqual(w.nodes[trapped_id].amount, depot_node_amount)
                self.assertEqual((du.cargo, du.cargo_kind, du.order.verb), (capacity, "wood", "gather"))
                self.assertEqual((drow["act"], drow.get("why"), drow["carrying"], drow["cargo"]),
                                 ("wait", "depot", capacity, "wood"))
                self.assertNotIn("on", drow)
                saw_depot = True

            # No-depot villager on seat 1: full cargo, returning=True, blocked=0, camp still unfinished.
            nu = w.units[nd_id]
            nrow = _unit_row(snap1, nd_id)
            if nu.returning:
                self.assertGreater(w.units[camp_id].builders_needed, 0)
                self.assertEqual((nu.cargo, nu.cargo_kind, nu.blocked), (capacity, "wood", 0))
                if no_depot_node_amount is None:
                    no_depot_node_amount = w.nodes[oak1_id].amount
                else:
                    self.assertEqual(w.nodes[oak1_id].amount, no_depot_node_amount)
                self.assertEqual((nrow["act"], nrow.get("why"), nrow["carrying"], nrow["cargo"]),
                                 ("wait", "no_depot", capacity, "wood"))
                self.assertNotIn("on", nrow)
                saw_no_depot = True

        self.assertTrue(saw_site)
        self.assertTrue(saw_depot)
        self.assertTrue(saw_no_depot)
        # Tick-75 manual drop with no finished depot was also rejected.
        self.assertEqual(battle.failed[1], 2)

        # Now let mason complete the lumber camp and verify automatic recovery:
        # no_depot wait -> camp constructed -> return (no why) -> unload (delivery event) -> walk.
        wood_before = w.players[1].stock[1]
        constructed_tick = None
        resumed_return_tick = None
        recovered_unload_tick = None
        resumed_walk_tick = None

        for tick in range(80, 190):
            battle.advance(1, sampled=log.note)
            self.assertEqual(battle.error, "")
            snap1 = battle.snapshot(1)
            nrow = _unit_row(snap1, nd_id)
            nu = w.units[nd_id]
            if constructed_tick is None and w.units[camp_id].builders_needed == 0:
                self.assertTrue(any(e["event"] == "constructed" and e["actor"] == camp_id for e in w.events))
                constructed_tick = tick
            if constructed_tick is not None:
                if resumed_return_tick is None and nrow["act"] == "return":
                    self.assertNotIn("why", nrow)
                    self.assertNotIn("on", nrow)
                    self.assertEqual((nu.cargo, nu.returning), (capacity, True))
                    resumed_return_tick = tick
                elif resumed_return_tick is not None and recovered_unload_tick is None and nrow["act"] == "unload":
                    deliv = [e for e in w.events if e["tick"] == tick and e["event"] == "delivery" and e["actor"] == nd_id]
                    self.assertEqual(len(deliv), 1)
                    self.assertEqual((deliv[0]["target"], deliv[0]["amount"]), (camp_id, capacity))
                    self.assertEqual(w.players[1].stock[1], wood_before + capacity)
                    self.assertEqual((nrow["on"], nrow["carrying"], nu.cargo), ("lumber_camp", 0, 0))
                    recovered_unload_tick = tick
                elif recovered_unload_tick is not None and tick == recovered_unload_tick + 1:
                    self.assertEqual((nrow["act"], nrow.get("on"), nrow["carrying"]), ("walk", "wood", 0))
                    resumed_walk_tick = tick
                    break

        self.assertIsNotNone(constructed_tick)
        self.assertIsNotNone(resumed_return_tick)
        self.assertIsNotNone(recovered_unload_tick)
        self.assertEqual(resumed_walk_tick, recovered_unload_tick + 1)

        # Film seat-1 and seat-2 streams agree on the blocked reasons and recovery.
        film1 = log.news(1, whole=True)
        film2 = log.news(2, whole=True)
        self.assertEqual(_film_told(film1, 78)[nd_id][3], "wait")
        self.assertEqual(_film_told(film1, 78)[nd_id][11], "no_depot")
        self.assertEqual(_film_told(film1, resumed_return_tick)[nd_id][3], "return")
        self.assertIsNone(_film_told(film1, resumed_return_tick)[nd_id][11])
        self.assertEqual(_film_told(film1, recovered_unload_tick)[nd_id][3], "unload")
        self.assertEqual(_film_told(film2, 78)[site_id][11], "site")
        self.assertEqual(_film_told(film2, 78)[depot_id][11], "depot")

    def test_revoke_orders_clears_active_waiting_and_returning_states_without_residue(self):
        """Revoking orders during walk, wait (site/depot), chop, and return clears stale acts/why/on."""
        rows = [list("." * 48) for _ in range(28)]
        # Enclosure for site-blocked tree (x=28..34, y=2..8)
        for x in range(28, 35):
            rows[2][x] = rows[8][x] = "#"
        for y in range(2, 9):
            rows[y][28] = rows[y][34] = "#"
        # Enclosure for depot-blocked worker+tree (x=36..44, y=2..8)
        for x in range(36, 45):
            rows[2][x] = rows[8][x] = "#"
        for y in range(2, 9):
            rows[y][36] = rows[y][44] = "#"

        stage = Stage(["".join(r) for r in rows])
        stage.put("tc", 1, "town_center", 6, 16)
        stage.put("watch", 2, "house", 44, 24)

        # 1. Walker cancelled while going to work (within villager sight, still walking at tick 4).
        stage.node("far_oak", "wood", (12.0, 22.5), 400, source="forest")
        stage.put("walker", 1, "villager", 8.5, 22.5)
        stage.order(0, "walker", "gather", "far_oak")
        stage.order(4, "walker", "idle")

        # 2. Chopper cancelled with partial cargo -> moved while carrying -> manual drop -> unload -> idle.
        stage.node("near_oak", "wood", (14.5, 16.5), 400, source="forest")
        stage.put("chopper", 1, "villager", 11.5, 16.5)
        stage.order(0, "chopper", "gather", "near_oak")
        stage.order(30, "chopper", "idle")
        stage.order(33, "chopper", "move", point=(11.5, 20.5))
        stage.order(40, "chopper", "drop")

        # 3. Site-blocked worker cancelled while wait(why='site').
        stage.node("walled_oak", "wood", (31.5, 5.5), 400, source="forest")
        stage.put("site_w", 1, "villager", 27.5, 5.5)
        stage.order(0, "site_w", "gather", "walled_oak")
        stage.order(6, "site_w", "idle")

        # 4. Depot-blocked worker cancelled while wait(why='depot').
        stage.node("trapped_oak", "wood", (41.5, 5.5), 400, source="forest")
        stage.put("depot_w", 1, "villager", 39.5, 5.5)
        stage.order(0, "depot_w", "gather", "trapped_oak")
        stage.order(75, "depot_w", "idle")

        # 5. Returning full worker cancelled mid-return -> moved with full cargo (walk, not return!).
        stage.node("ret_oak", "wood", (16.5, 12.5), 400, source="forest")
        stage.put("returner", 1, "villager", 15.5, 12.5)
        stage.order(0, "returner", "gather", "ret_oak")

        form, ids = stage.open()
        battle = Battle(form)
        log = Film(battle)
        w = battle.world
        walker_id, chopper_id = ids["walker"], ids["chopper"]
        site_id, depot_id, ret_id = ids["site_w"], ids["depot_w"], ids["returner"]
        tc_id = ids["tc"]

        partial_cargo = None
        chop_face = None
        wood_before_drop = None
        drop_unload_tick = None
        ret_cancel_tick = None
        ret_move_tick = None
        saw_site_wait = False
        saw_depot_wait = False

        for tick in range(1, 95):
            battle.advance(1, sampled=log.note)
            self.assertEqual(battle.error, "")
            snap1 = battle.snapshot(1)

            # 1. Walker: walking on tick 4, immediately idle with no 'on' on tick 5.
            wrow = _unit_row(snap1, walker_id)
            if tick == 4:
                self.assertEqual((wrow["act"], wrow.get("on"), wrow["order"]), ("walk", "wood", "gather"))
            elif tick == 5:
                wu = w.units[walker_id]
                self.assertEqual((wu.order.verb, wu.cargo, wu.work), ("idle", 0, 0))
                self.assertEqual((wrow["act"], wrow["order"]), ("idle", "idle"))
                self.assertNotIn("on", wrow)
                self.assertNotIn("why", wrow)

            # 2. Chopper: chopping at tick 30 -> idle at tick 31 (cargo kept, work frozen)
            # -> move at tick 34 (act='walk', NOT 'return'!) -> drop at tick 41 ('return') -> unload -> idle.
            crow = _unit_row(snap1, chopper_id)
            cu = w.units[chopper_id]
            if tick == 30:
                self.assertEqual((crow["act"], crow.get("on"), crow["order"]), ("chop", "wood", "gather"))
                self.assertGreater(cu.cargo, 0)
                partial_cargo = cu.cargo
                chop_face = crow["face"]
            elif tick == 31:
                self.assertEqual((cu.order.verb, cu.cargo, cu.returning), ("idle", partial_cargo, False))
                self.assertEqual((crow["act"], crow["order"], crow["carrying"], crow["cargo"], crow["face"]),
                                 ("idle", "idle", partial_cargo, "wood", chop_face))
                self.assertNotIn("on", crow)
                self.assertNotIn("why", crow)
            elif tick == 34:
                # Moving while carrying cargo without drop/returning must project 'walk', never 'return'.
                self.assertEqual((cu.order.verb, cu.cargo, cu.returning), ("move", partial_cargo, False))
                self.assertEqual((crow["act"], crow["order"], crow["carrying"], crow["cargo"]),
                                 ("walk", "move", partial_cargo, "wood"))
                self.assertNotIn("on", crow)
            elif tick == 41:
                self.assertEqual((cu.order.verb, cu.cargo, cu.returning), ("drop", partial_cargo, True))
                self.assertEqual((crow["act"], crow["order"], crow["carrying"], crow["cargo"]),
                                 ("return", "drop", partial_cargo, "wood"))
                self.assertNotIn("on", crow)
                wood_before_drop = w.players[1].stock[1]
            elif tick > 41 and drop_unload_tick is None and crow["act"] == "unload":
                deliv = [e for e in w.events if e["tick"] == tick and e["event"] == "delivery" and e["actor"] == chopper_id]
                self.assertEqual(len(deliv), 1)
                self.assertEqual((deliv[0]["target"], deliv[0]["amount"]), (tc_id, partial_cargo))
                self.assertEqual(w.players[1].stock[1], wood_before_drop + partial_cargo)
                self.assertEqual((cu.cargo, cu.cargo_kind, cu.order.verb), (0, "", "idle"))
                self.assertEqual((crow["on"], crow["carrying"], crow["cargo"], crow["order"]),
                                 ("town_center", 0, "", "idle"))
                drop_unload_tick = tick
            elif drop_unload_tick is not None and tick == drop_unload_tick + 1:
                self.assertEqual((crow["act"], crow["order"], crow["carrying"]), ("idle", "idle", 0))
                self.assertNotIn("on", crow)

            # 3. Site-blocked worker: wait(why='site') before tick 7, then clean idle on tick 7.
            srow = _unit_row(snap1, site_id)
            if tick == 6 and srow["act"] == "wait":
                self.assertEqual(srow.get("why"), "site")
                saw_site_wait = True
            elif tick == 7:
                su = w.units[site_id]
                self.assertEqual((su.order.verb, su.blocked), ("idle", 0))
                self.assertEqual((srow["act"], srow["order"]), ("idle", "idle"))
                self.assertNotIn("why", srow)
                self.assertNotIn("on", srow)

            # 4. Depot-blocked worker: wait(why='depot') at tick 75, then clean idle on tick 76 keeping cargo.
            drow = _unit_row(snap1, depot_id)
            if tick == 75:
                self.assertEqual((drow["act"], drow.get("why"), drow["carrying"]), ("wait", "depot", 10))
                saw_depot_wait = True
            elif tick == 76:
                du = w.units[depot_id]
                self.assertEqual((du.order.verb, du.blocked, du.returning, du.cargo), ("idle", 0, False, 10))
                self.assertEqual((drow["act"], drow["order"], drow["carrying"], drow["cargo"]),
                                 ("idle", "idle", 10, "wood"))
                self.assertNotIn("why", drow)
                self.assertNotIn("on", drow)

            # 5. Returning full worker: once act=='return', inject idle next tick, then move two ticks later.
            rrow = _unit_row(snap1, ret_id)
            ru = w.units[ret_id]
            if ret_cancel_tick is None and rrow["act"] == "return":
                self.assertEqual((ru.cargo, ru.returning), (10, True))
                form.controllers[1].rows.append((tick, ret_id, "idle", {}))
                form.controllers[1].rows.append((tick + 2, ret_id, "move", {"point": (15.5, 16.5)}))
                ret_cancel_tick = tick + 1
                ret_move_tick = tick + 3
            elif ret_cancel_tick is not None and tick == ret_cancel_tick:
                self.assertEqual((ru.order.verb, ru.returning, ru.cargo), ("idle", False, 10))
                self.assertEqual((rrow["act"], rrow["order"], rrow["carrying"], rrow["cargo"]),
                                 ("idle", "idle", 10, "wood"))
                self.assertNotIn("on", rrow)
                self.assertNotIn("why", rrow)
            elif ret_move_tick is not None and tick == ret_move_tick:
                self.assertEqual((ru.order.verb, ru.returning, ru.cargo), ("move", False, 10))
                self.assertEqual((rrow["act"], rrow["order"], rrow["carrying"], rrow["cargo"]),
                                 ("walk", "move", 10, "wood"))
                self.assertNotIn("on", rrow)

        self.assertEqual(battle.failed[1], 0)
        self.assertTrue(saw_site_wait)
        self.assertTrue(saw_depot_wait)
        self.assertIsNotNone(drop_unload_tick)
        self.assertIsNotNone(ret_cancel_tick)
        self.assertIsNotNone(ret_move_tick)

        # Verify Film records immediate cancellation with no stale deed/why/order residue.
        actions = log.news(1, whole=True)
        self.assertEqual((_film_told(actions, 5)[walker_id][3], _film_latest(actions, "orders", walker_id, 5)[3]),
                         ("idle", "idle"))
        self.assertEqual((_film_told(actions, 7)[site_id][3], _film_told(actions, 7)[site_id][11]),
                         ("idle", None))
        self.assertEqual((_film_told(actions, 76)[depot_id][3], _film_told(actions, 76)[depot_id][11]),
                         ("idle", None))
        self.assertEqual(_film_told(actions, 31)[chopper_id][3], "idle")
        self.assertEqual(_film_told(actions, 34)[chopper_id][3], "walk")
        self.assertEqual(_film_told(actions, 41)[chopper_id][3], "return")
        self.assertEqual(_film_told(actions, drop_unload_tick)[chopper_id][3], "unload")
        self.assertEqual(_film_told(actions, drop_unload_tick + 1)[chopper_id][3], "idle")
        self.assertEqual(_film_told(actions, ret_cancel_tick)[ret_id][3], "idle")
        self.assertEqual(_film_told(actions, ret_move_tick)[ret_id][3], "walk")

    def test_switch_resource_while_carrying_and_depleted_node_delivery(self):
        """Switching resource kind returns old cargo first; depleting a small node delivers then idles."""
        stage = Stage(["." * 36] * 24)
        stage.put("tc", 1, "town_center", 8, 12)
        stage.node("oak", "wood", (13.5, 12.5), 400, source="forest")
        stage.node("tiny_gold", "gold", (13.5, 8.5), 3, source="gold_vein")
        stage.put("worker", 1, "villager", 12.5, 12.5)
        stage.put("watch", 2, "house", 32, 20)
        stage.order(0, "worker", "gather", "oak")
        # Switch to gold after gathering partial wood.
        stage.order(25, "worker", "gather", "tiny_gold")

        form, ids = stage.open()
        battle = Battle(form)
        log = Film(battle)
        w = battle.world
        wid = ids["worker"]
        gold_before = w.players[1].stock[2]

        phases: list[tuple] = []
        for tick in range(1, 120):
            battle.advance(1, sampled=log.note)
            self.assertEqual(battle.error, "")
            u = w.units[wid]
            row = _unit_row(battle.snapshot(1), wid)
            tag = (row["act"], row.get("on"), row["cargo"], row["order"])
            if not phases or phases[-1][1] != tag:
                phases.append((tick, tag))
            # While returning old wood after switching order to gold, must NOT claim 'on': 'gold'.
            if tick >= 26 and row["act"] == "return" and row["cargo"] == "wood":
                self.assertNotIn("on", row)
                self.assertTrue(u.returning)
            if phases[-1][1] == ("idle", None, "", "idle") and tick > 40:
                break

        seen_tags = [tag for _, tag in phases]
        # Must include: chop wood -> return wood (on=None) -> unload wood -> walk gold -> mine gold
        # -> return gold (on=None) -> unload gold (depleted -> order='idle') -> idle.
        expected_subseq = [
            ("chop", "wood", "wood", "gather"),
            ("return", None, "wood", "gather"),
            ("unload", "town_center", "", "gather"),
            ("walk", "gold", "", "gather"),
            ("mine", "gold", "gold", "gather"),
            ("return", None, "gold", "gather"),
            ("unload", "town_center", "", "idle"),
            ("idle", None, "", "idle"),
        ]
        pos = 0
        for tag in seen_tags:
            if pos < len(expected_subseq) and tag == expected_subseq[pos]:
                pos += 1
        self.assertEqual(battle.failed[1], 0)
        self.assertEqual(pos, len(expected_subseq), f"Missing phase from {seen_tags}")
        self.assertEqual(w.players[1].stock[2], gold_before + 3)
        self.assertTrue(any(e["event"] == "depleted" and e["actor"] == wid for e in w.events))
        self.assertEqual(_film_load(log.news(1, whole=True), wid, w.tick), 0)


class SingleSeatFogVisibilityTests(_Pinned):
    """Differential two-branch fog-of-war checks with referee positive controls."""

    @staticmethod
    def _three_seat_branch(active: bool) -> tuple[Battle, Film, dict[str, int]]:
        rows = [list("." * 64) for _ in range(36)]
        # Cliff around a tree beside a visible stationary enemy villager (v2_vis).
        for x in range(19, 24):
            rows[12][x] = rows[16][x] = "#"
        for y in range(12, 17):
            rows[y][19] = rows[y][23] = "#"
        stage = Stage(["".join(r) for r in rows], slots=[Slot(k, stock=(500,) * 4, age=4) for k in (1, 2, 3)])

        # Seat 1 (west): identical across both branches.
        stage.put("tc1", 1, "town_center", 6, 14)
        stage.put("v1", 1, "villager", 9.5, 14.5)
        stage.node("wood1", "wood", (11.5, 14.5), 400, source="forest")
        stage.order(0, "v1", "gather", "wood1")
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

        form, ids = stage.open()
        battle = Battle(form)
        return battle, Film(battle), ids

    def test_unseen_enemy_economy_combat_missiles_deaths_and_production_leave_seat_view_identical(self):
        quiet_b, quiet_f, q_ids = self._three_seat_branch(False)
        active_b, active_f, a_ids = self._three_seat_branch(True)

        # Compare tick 0 and every stepped tick for seat 1.
        self.assertEqual(quiet_b.snapshot(1), active_b.snapshot(1))
        self.assertEqual(quiet_f.news(1), active_f.news(1))

        ref_saw_fallen = False
        ref_saw_flights = False
        ref_saw_impacts = False
        ref_saw_hidden_chop = False

        for _ in range(28):
            quiet_b.advance(1, sampled=quiet_f.note)
            active_b.advance(1, sampled=active_f.note)
            self.assertEqual((quiet_b.error, active_b.error), ("", ""))

            q_snap = quiet_b.snapshot(1)
            a_snap = active_b.snapshot(1)
            self.assertEqual(q_snap, a_snap)
            self.assertEqual(_encode(q_snap), _encode(a_snap))
            self.assertEqual(
                activity.rows(quiet_b.world, quiet_b.tracks, 1),
                activity.rows(active_b.world, active_b.tracks, 1),
            )
            self.assertEqual(activity.fallen(quiet_b.tracks, (1,)), [])
            self.assertEqual(activity.fallen(active_b.tracks, (1,)), [])
            self.assertEqual(quiet_f.news(1), active_f.news(1))

            # Single-seat payload contract: no referee overlays, only seat 1 stats, clean visible contacts.
            self.assertFalse(REFEREE_ONLY_FRAME_KEYS & a_snap.keys())
            self.assertNotIn("fallen", a_snap)
            self.assertEqual([s["owner"] for s in a_snap["stats"]], ["1"])
            enemy_contacts = [u for u in a_snap["units"] if u["owner"] != "1"]
            self.assertEqual(sorted((u["owner"], u["kind"]) for u in enemy_contacts),
                             [("2", "town_center"), ("2", "villager")])
            for contact in enemy_contacts:
                self.assertEqual(set(contact), PUBLIC_CONTACT_KEYS)
                self.assertFalse(PRIVATE_ACTIVITY_KEYS & contact.keys())

            # Collect referee-side positive-control observations.
            a_ref = active_b.snapshot()
            ref_saw_fallen |= any(f["owner"] == "3" for f in a_ref.get("fallen", ()))
            ref_saw_flights |= bool(a_ref.get("flights"))
            ref_saw_impacts |= bool(a_ref.get("impacts"))
            ref_saw_hidden_chop |= _unit_row(a_ref, a_ids["v2_hid"])["act"] == "chop"

        # Full Film single-seat pull is also identical and free of foreign/referee streams.
        q_whole = quiet_f.news(1, whole=True)
        a_whole = active_f.news(1, whole=True)
        self.assertEqual(q_whole, a_whole)
        self.assertFalse({"aims", "shots", "hits"} & a_whole.keys())
        for stream in ("acts", "base", "loads", "orders"):
            self.assertTrue(all(row[2] == 1 for row in a_whole[stream]))
            self.assertFalse(any(row[3] == "fell" for row in a_whole[stream] if stream in ("acts", "base")))

        # Referee positive controls: prove the two branches genuinely diverged in engine, snapshot, and Film.
        self.assertNotEqual(quiet_b.world.checksum(), active_b.world.checksum())
        q_ref_end = quiet_b.snapshot()
        a_ref_end = active_b.snapshot()
        self.assertNotEqual(q_ref_end, a_ref_end)
        self.assertEqual(_unit_row(q_ref_end, q_ids["tc2_vis"])["act"], "idle")
        self.assertEqual(_unit_row(a_ref_end, a_ids["tc2_vis"])["act"], "produce")
        self.assertEqual(_unit_row(a_ref_end, a_ids["tc2_vis"])["queue"], ["wheelbarrow"])
        self.assertEqual(_unit_row(q_ref_end, q_ids["v2_vis"])["act"], "idle")
        self.assertEqual(
            (_unit_row(a_ref_end, a_ids["v2_vis"])["act"], _unit_row(a_ref_end, a_ids["v2_vis"]).get("why")),
            ("wait", "site"),
        )
        self.assertTrue(ref_saw_fallen)
        self.assertTrue(ref_saw_flights)
        self.assertTrue(ref_saw_impacts)
        self.assertTrue(ref_saw_hidden_chop)

        q_ref_film = quiet_f.news(None, whole=True)
        a_ref_film = active_f.news(None, whole=True)
        self.assertNotEqual(q_ref_film, a_ref_film)
        self.assertEqual((q_ref_film["shots"], q_ref_film["hits"]), ([], []))
        self.assertTrue(a_ref_film["shots"])
        self.assertTrue(a_ref_film["hits"])
        self.assertTrue(any(r[3] == "fell" and r[2] == 3 for r in a_ref_film["acts"]))

    def test_hidden_cargo_and_transport_passengers_never_leak_when_enemy_enters_sight(self):
        """Enemy villager carrying wood and transport carrying a knight look identical to empty ones on entry."""
        def make_branch(loaded: bool):
            rows = ["." * 48] * 18 + ["~" * 48] * 10
            stage = Stage(rows)
            # Seat 1 watches the west coast.
            stage.put("tc1", 1, "town_center", 6, 12)
            stage.put("scout1", 1, "scout", 14.5, 14.5)
            # Seat 2 starts out of seat 1's sight on the east coast.
            stage.put("v2", 2, "villager", 30.5, 14.5)
            stage.node("fog_oak", "wood", (31.5, 14.5), 400, source="forest")
            stage.put("tr2", 2, "transport", 30.5, 18.6)
            if loaded:
                # In fog: villager gathers wood (stays at same spot!) and knight boards transport.
                stage.put("k2", 2, "knight", 30.5, 17.5)
                stage.order(0, "v2", "gather", "fog_oak")
                stage.order(0, "k2", "board", "tr2")
            # At tick 30, both branches walk v2 and sail tr2 into seat 1's direct sight along identical paths.
            stage.order(30, "v2", "move", point=(16.5, 14.5))
            stage.order(30, "tr2", "move", point=(16.5, 18.6))
            form, ids = stage.open()
            battle = Battle(form)
            return battle, Film(battle), ids

        empty_b, empty_f, e_ids = make_branch(False)
        loaded_b, loaded_f, l_ids = make_branch(True)

        saw_both_contacts = False
        for _ in range(60):
            empty_b.advance(1, sampled=empty_f.note)
            loaded_b.advance(1, sampled=loaded_f.note)
            self.assertEqual((empty_b.error, loaded_b.error), ("", ""))

            e_snap = empty_b.snapshot(1)
            l_snap = loaded_b.snapshot(1)
            self.assertEqual(e_snap, l_snap)
            self.assertEqual(empty_f.news(1), loaded_f.news(1))

            contacts = {u["kind"]: u for u in l_snap["units"] if u["owner"] == "2"}
            if {"villager", "transport"} <= contacts.keys():
                saw_both_contacts = True
                for kind in ("villager", "transport"):
                    self.assertEqual(set(contacts[kind]), PUBLIC_CONTACT_KEYS)
                    self.assertFalse({"carrying", "cargo", "crew", "act", "face", "order"} & contacts[kind].keys())

        self.assertTrue(saw_both_contacts)
        self.assertEqual(empty_f.news(1, whole=True), loaded_f.news(1, whole=True))

        # Referee positive control: loaded branch really carries wood and a garrisoned knight.
        e_ref = empty_b.snapshot()
        l_ref = loaded_b.snapshot()
        self.assertEqual((_unit_row(e_ref, e_ids["v2"])["carrying"], _unit_row(e_ref, e_ids["tr2"])["crew"]), (0, 0))
        self.assertGreater(_unit_row(l_ref, l_ids["v2"])["carrying"], 0)
        self.assertEqual(_unit_row(l_ref, l_ids["v2"])["cargo"], "wood")
        self.assertEqual(_unit_row(l_ref, l_ids["tr2"])["crew"], 1)
        self.assertNotEqual(empty_f.news(None, whole=True), loaded_f.news(None, whole=True))

    def test_room_single_seat_messages_stay_identical_and_switch_cleanly_to_referee(self):
        """Pure-Python Room.message() in seat=1 view stays identical, then diverges on referee switch."""
        quiet_b, _, _ = self._three_seat_branch(False)
        active_b, _, _ = self._three_seat_branch(True)

        rooms = []
        for battle in (quiet_b, active_b):
            room = Room(standin.profiles(), None)
            room.adopt(battle, Tape(battle), Points(battle), seat=1)
            rooms.append(room)

        q_room, a_room = rooms
        self.assertEqual(q_room.message(), a_room.message())

        for _ in range(20):
            q_room.battle.advance(1, sampled=q_room.sample)
            a_room.battle.advance(1, sampled=a_room.sample)
            self.assertEqual(q_room.message(), a_room.message())

        # Positive control: switching to referee view immediately reveals the unseen differences.
        q_ref_msg = q_room.command(dict(id=1, op="view", seat=None))
        a_ref_msg = a_room.command(dict(id=1, op="view", seat=None))
        self.assertNotEqual(q_ref_msg["frame"], a_ref_msg["frame"])
        self.assertNotEqual(q_ref_msg["actions"], a_ref_msg["actions"])
        self.assertTrue(a_ref_msg["actions"]["shots"])
        self.assertEqual(q_ref_msg["actions"]["shots"], [])


class KnownDefectReproTests(_Pinned):
    """Strict, unweakened assertions for existing defects discovered without changing production code.

    See ``docs/activity-visibility.md`` for minimal reproductions, exact evidence, and root causes.
    """

    @unittest.expectedFailure
    def test_film_recent_eviction_must_not_leak_unseen_fog_activity_to_single_seat(self):
        """Unmodified RECENT=8000 shared ring buffer in sim/studio/film.py leaks unseen fog volume."""
        def make_branch(busy: bool):
            stage = Stage(["." * 64] * 40, slots=[Slot(k, stock=(500,) * 4, age=4) for k in (1, 2, 3)])
            stage.put("tc1", 1, "town_center", 6, 10)
            stage.put("v1", 1, "villager", 9.5, 10.5)
            stage.node("wood1", "wood", (11.5, 10.5), 400, source="forest")
            stage.order(0, "v1", "gather", "wood1")
            stage.put("castle3", 3, "castle", 58, 20)
            if busy:
                for i in range(64):
                    role = f"a{i}"
                    stage.put(role, 2, "archer", 52 + (i % 8) * 0.5, 6 + (i // 8) * 3.5)
                    stage.order(1, role, "attack", "castle3")
            form, _ = stage.open()
            battle = Battle(form)
            return battle, Film(battle)

        quiet_b, quiet_f = make_branch(False)
        busy_b, busy_f = make_branch(True)

        # Initial seat-1 poll before advancing, simulating a live single-seat client.
        self.assertEqual(quiet_f.news(1), busy_f.news(1))
        quiet_b.advance(135, sampled=quiet_f.note)
        busy_b.advance(135, sampled=busy_f.note)

        # Positive controls: snapshot(1) stays isolated, while busy branch overflowed RECENT=8000 in fog.
        self.assertEqual(quiet_b.snapshot(1), busy_b.snapshot(1))
        self.assertNotEqual(quiet_b.snapshot(), busy_b.snapshot())
        self.assertEqual(RECENT, 8000)
        self.assertGreater(busy_f.lost, 0)
        self.assertEqual(quiet_f.lost, 0)

        # Strict isolation invariant (currently fails: busy_f.news(1) switches to whole=True with from>0).
        self.assertEqual(quiet_f.news(1), busy_f.news(1))
        self.assertEqual(quiet_f.news(1, whole=True), busy_f.news(1, whole=True))

    @unittest.expectedFailure
    def test_activity_rows_must_not_mutate_world_aura_cache_when_gatherer_is_held_up(self):
        """activity.rows -> sim.reach.held_up calls world.spec(), lazily filling world._aura_specs."""
        stage = Stage(["." * 30] * 20, extra={"auras": {"effects": [
            {"name": "haste", "source": "town_center", "targets": ["villager"], "radius": 8, "speed": 1.2},
        ]}})
        stage.put("v1", 1, "villager", 5.5, 5.5)
        stage.node("wood", "wood", (6.5, 5.5), 400, source="forest")
        stage.order(0, "v1", "gather", "wood")
        form, ids = stage.open()
        battle = Battle(form)
        for _ in range(120):
            battle.advance(1)
            if battle.world.units[ids["v1"]].returning:
                break
        self.assertTrue(battle.world.units[ids["v1"]].returning)

        battle.world._aura_specs = None
        before = frozen(battle.world)
        row = activity.rows(battle.world, battle.tracks, 1)[ids["v1"]]
        self.assertEqual((row["act"], row.get("why")), ("wait", "no_depot"))
        # Strict read-only invariant (currently fails: _aura_specs is populated by held_up).
        self.assertEqual(frozen(battle.world), before)


if __name__ == "__main__":
    unittest.main()
