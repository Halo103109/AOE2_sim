"""Cross-module verification of cross-island cargo transport, reassignment, losses and replay.

Runs real Order + World.step flows across World, economy, harvest, accounting, crossings,
and Session without mutating cargo, stock, or unit HP directly.
"""
from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from sim import Grid, Order, Rules, Slot, World, coastal
from sim.accounting import summarize as accounting_summarize
from sim.crossings import summarize as crossings_summarize
from sim.economy import audit
from sim.rules import RESOURCES
from sim.session import Session

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
RULES = Rules.load()

# Two islands separated by an 8-tile channel: west x=0..11, sea x=12..19, east x=20..31,
# open sea along south y=12..15.
TWO_ISLAND_ROWS = tuple(["." * 12 + "~" * 8 + "." * 12] * 12 + ["~" * 32] * 4)


def _issue_ok(tc: unittest.TestCase, w: World, intents: dict[int, list[Order]]) -> None:
    replies = w.issue(intents)
    tc.assertFalse([r for r in replies if r[2]], replies)


def _step_until(tc: unittest.TestCase, w: World, pred, max_ticks: int = 500) -> None:
    for _ in range(max_ticks):
        if pred():
            return
        w.step()
    tc.fail(f"condition not reached within {max_ticks} ticks (tick={w.tick})")


def _reconcile(tc: unittest.TestCase, w: World) -> tuple[dict, dict]:
    """Run economy.audit, accounting.summarize, crossings.summarize and cross-check ledgers."""
    audit(w)
    acct = accounting_summarize(w)
    cross = crossings_summarize(w)
    tc.assertEqual(json.loads(json.dumps(acct, allow_nan=False)), acct)
    tc.assertEqual(json.loads(json.dumps(cross, allow_nan=False)), cross)
    tc.assertTrue(acct["reconciliation"]["ok"], acct["reconciliation"]["errors"])
    tc.assertEqual(acct["reconciliation"]["errors"], [])
    tc.assertEqual(cross["status"], "ok")
    tc.assertTrue(cross["balanced"], cross["carriers"])

    # Cross-check per-seat collected/delivered/carrying/lost/stock/pop against World state & events.
    del_by_seat: dict[tuple[int, str], int] = {}
    for ev in w.events:
        if ev["event"] == "delivery":
            key = (ev["actor"] >> 32, ev["resource"])
            del_by_seat[key] = del_by_seat.get(key, 0) + ev["amount"]

    for seat, player in w.players.items():
        row = acct["players"][str(seat)]
        econ = row["economy"]
        tc.assertTrue(econ["balanced"])
        tc.assertEqual(row["population"]["current"], player.pop)
        tc.assertEqual(row["population"]["reserved"], player.reserved)
        tc.assertEqual(row["population"]["housing"], player.housing)
        for idx, res in enumerate(RESOURCES):
            held = sum(u.cargo for u in w.units.values() if u.owner == seat and u.cargo_kind == res)
            tc.assertEqual(econ["carrying"][res], held)
            tc.assertEqual(econ["delivered"][res], del_by_seat.get((seat, res), 0))
            tc.assertEqual(econ["stock"][res], player.stock[idx])
            tc.assertEqual(
                econ["collected"][res],
                econ["delivered"][res] + econ["carrying"][res] + econ["cargo_lost"][res],
            )
    return acct, cross


def _deliveries(w: World, actor: int) -> list[tuple[str, int]]:
    return [
        (ev["resource"], ev["amount"])
        for ev in w.events
        if ev["event"] == "delivery" and ev["actor"] == actor
    ]


class CargoPassageSnapshotTests(unittest.TestCase):
    """Same-snapshot counterfactuals for a villager carrying cargo across islands."""

    def _build_mid_voyage_snapshot(self):
        slots = [
            Slot(3, team=1, age=3, stock=(100, 120, 0, 0)),
            Slot(9, team=1, age=3, stock=(50, 50, 0, 0)),
            Slot(7, team=2, age=3),
        ]
        w = World(
            Grid(TWO_ISLAND_ROWS),
            slots,
            rules=RULES,
            seed=11,
            hz=4,
            limit_s=400,
            trace=True,
            systems={"harvest": {"farm_sources": {"farm": "farm"}}},
        )
        # Seat 3 west-island farm & mill, east-island town center & fresh nodes.
        w.spawn(3, "mill", (3, 4))
        farm = w.spawn(3, "farm", (8, 5))
        farm_node = w.units[farm].resource_id
        east_tc = w.spawn(3, "town_center", (24, 5))
        e_berry = w.resource("food", (21.5, 4.5), 40, source="berry")
        e_gold = w.resource("gold", (21.5, 6.5), 40, source="gold_vein")
        ship = w.spawn(3, "transport", (12.5, 5.5))
        worker = w.spawn(3, "villager", (9.5, 5.5))

        # Same-team ally seat 9 operates independently on west island south.
        w.spawn(9, "town_center", (3, 9))
        ally_worker = w.spawn(9, "villager", (6.5, 9.5))
        ally_wood = w.resource("wood", (7.5, 9.5), 60, source="forest")

        # Enemy seat 7: siege ram near west farm, two galleys in south channel.
        ram = w.spawn(7, "ram", (5.5, 5.5))
        galley_a = w.spawn(7, "galley", (16.5, 11.5))
        galley_b = w.spawn(7, "galley", (17.5, 11.5))

        # 1) Gather partial cargo (4 food < capacity 10) + 1 tick fractional work.
        _issue_ok(
            self,
            w,
            {
                3: [Order(worker, "gather", w.resource_handle(3, farm_node))],
                9: [Order(ally_worker, "gather", w.resource_handle(9, ally_wood))],
            },
        )
        _step_until(self, w, lambda: w.units[worker].cargo == 4)
        w.step()
        self.assertEqual(w.units[worker].cargo, 4)
        self.assertEqual(w.units[worker].cargo_kind, "food")
        self.assertGreater(w.units[worker].work, 0)

        # 2) Board transport ship while holding partial cargo, then sail mid-channel.
        _issue_ok(self, w, {3: [Order(worker, "board", ship)]})
        _step_until(self, w, lambda: w.units[worker].inside == ship)
        _issue_ok(self, w, {3: [Order(ship, "move", point=(16.5, 5.5))]})
        _step_until(self, w, lambda: w.units[ship].order.verb == "idle")

        acct, cross = _reconcile(self, w)
        p3 = acct["players"]["3"]
        self.assertEqual(p3["economy"]["collected"]["food"], 4)
        self.assertEqual(p3["economy"]["carrying"]["food"], 4)
        self.assertEqual(p3["economy"]["delivered"]["food"], 0)
        self.assertEqual(p3["economy"]["cargo_lost"]["food"], 0)
        self.assertEqual(p3["carriers"]["currently_inside"], 1)
        self.assertEqual(cross["seats"]["3"]["aboard_at_end"], 1)

        ids = dict(
            farm=farm,
            farm_node=farm_node,
            east_tc=east_tc,
            e_berry=e_berry,
            e_gold=e_gold,
            ship=ship,
            worker=worker,
            ally_worker=ally_worker,
            ram=ram,
            galleys=(galley_a, galley_b),
        )
        return w.snapshot(), ids

    def _land_on_east_shore(self, w: World, ship: int, worker: int) -> None:
        _issue_ok(self, w, {3: [Order(ship, "move", point=(19.5, 5.5))]})
        _step_until(self, w, lambda: w.units[ship].order.verb == "idle")
        _issue_ok(self, w, {3: [Order(ship, "unload", point=(20.5, 5.5))]})
        w.step()
        self.assertEqual(w.units[worker].inside, 0)
        self.assertGreaterEqual(w.units[worker].x, 20.0)
        self.assertEqual(w.units[worker].cargo, 4)
        self.assertEqual(w.units[worker].cargo_kind, "food")

    def test_snapshot_counterfactuals_and_teammate_isolation(self):
        snap, ids = self._build_mid_voyage_snapshot()
        snap_checksum = snap.checksum()
        ship, worker = ids["ship"], ids["worker"]
        farm, farm_node = ids["farm"], ids["farm_node"]
        e_berry, e_gold = ids["e_berry"], ids["e_gold"]
        ram, (galley_a, galley_b) = ids["ram"], ids["galleys"]

        # Teammate isolation: seat 9 cannot see seat 3's private own units/cargo or command them.
        v9_snap = snap.observe(9)
        self.assertEqual({u.owner for u in snap.units.values() if u.id in {o.id for o in v9_snap.own}}, {9})
        self.assertFalse(any(o.id in (ship, worker) for o in v9_snap.own))

        # --- Branch 0 (Baseline): Cross, land, reassign same-kind resource (berry) and deliver ---
        w_main = snap.fork()
        self._land_on_east_shore(w_main, ship, worker)
        # Fractional farm work survives transit until retargeting clears it on new node.
        self.assertGreater(w_main.units[worker].work, 0)
        _issue_ok(self, w_main, {3: [Order(worker, "gather", w_main.resource_handle(3, e_berry))]})
        self.assertEqual(w_main.units[worker].work, 0)
        _step_until(self, w_main, lambda: w_main.players[3].totals.get("delivered", [0] * 4)[0] >= 10)
        acct_main, cross_main = _reconcile(self, w_main)
        p3_main = acct_main["players"]["3"]
        self.assertEqual(_deliveries(w_main, worker), [("food", 10)])
        self.assertEqual(p3_main["economy"]["collected"]["food"], 10)
        self.assertEqual(p3_main["economy"]["delivered"]["food"], 10)
        self.assertEqual(p3_main["economy"]["carrying"]["food"], 0)
        self.assertEqual(p3_main["economy"]["cargo_lost"]["food"], 0)
        self.assertEqual(p3_main["economy"]["stock"]["food"], 110)
        self.assertEqual(p3_main["carriers"]["boarded"], 1)
        self.assertEqual(p3_main["carriers"]["unloaded"], 1)
        self.assertEqual(p3_main["carriers"]["currently_inside"], 0)
        self.assertEqual(p3_main["carriers"]["carrier_lost_deaths"], 0)
        self.assertEqual(cross_main["seats"]["3"]["cross_island"], 1)
        h_nodes = w_main.harvest.state()["nodes"]
        self.assertEqual(h_nodes[str(farm_node)]["collected"], 4)
        self.assertEqual(h_nodes[str(e_berry)]["collected"], 6)
        # Team ledger aggregates seat 3 + seat 9 accurately.
        self.assertEqual(
            acct_main["teams"]["team:1"]["economy"]["delivered"]["total"],
            p3_main["economy"]["delivered"]["total"] + acct_main["players"]["9"]["economy"]["delivered"]["total"],
        )

        # --- Branch 1 (Counterfactual): Ship sunk at sea -> passenger dies, cargo lost, pop drops ---
        w_sunk = snap.fork()
        pop_before = w_sunk.players[3].pop
        w_sunk.observe(7)
        _issue_ok(
            self,
            w_sunk,
            {
                7: [
                    Order(galley_a, "attack", w_sunk.contact_id(7, ship)),
                    Order(galley_b, "attack", w_sunk.contact_id(7, ship)),
                ]
            },
        )
        _step_until(self, w_sunk, lambda: ship not in w_sunk.units)
        self.assertNotIn(worker, w_sunk.units)
        acct_sunk, cross_sunk = _reconcile(self, w_sunk)
        p3_sunk = acct_sunk["players"]["3"]
        self.assertEqual(p3_sunk["population"]["current"], pop_before - 2)
        self.assertEqual(p3_sunk["economy"]["collected"]["food"], 4)
        self.assertEqual(p3_sunk["economy"]["delivered"]["food"], 0)
        self.assertEqual(p3_sunk["economy"]["carrying"]["food"], 0)
        self.assertEqual(p3_sunk["economy"]["cargo_lost"]["food"], 4)
        self.assertEqual(p3_sunk["economy"]["stock"]["food"], 100)
        self.assertEqual(p3_sunk["carriers"]["carrier_lost_deaths"], 1)
        self.assertEqual(p3_sunk["carriers"]["destroyed_carriers"][0]["id"], ship)
        self.assertEqual(p3_sunk["carriers"]["destroyed_carriers"][0]["passenger_kinds"], {"villager": 1})
        self.assertEqual(acct_sunk["players"]["7"]["combat"]["kills"]["by_reason"]["carrier_lost"], 1)
        self.assertEqual(cross_sunk["seats"]["3"]["lost_at_sea"], 1)
        self.assertIsNotNone(cross_sunk["carriers"][str(ship)]["sunk"])

        # --- Branch 2 (Counterfactual): Never lands -> open-water unload rejected, cargo stays aboard ---
        w_aboard = snap.fork()
        rej_unload = w_aboard.issue({3: [Order(ship, "unload", point=(16.5, 5.5))]})
        rej_inside = w_aboard.issue({3: [Order(worker, "move", point=(20.5, 5.5))]})
        rej_ally_cmd = w_aboard.issue({9: [Order(ship, "move", point=(15.5, 5.5))]})
        self.assertEqual(rej_unload[0][2], "no_landing")
        self.assertEqual(rej_inside[0][2], "unavailable")
        self.assertEqual(rej_ally_cmd[0][2], "unavailable")
        # Advance to the exact same tick as w_sunk for direct teammate isolation comparison.
        while w_aboard.tick < w_sunk.tick:
            w_aboard.step()
        acct_aboard, cross_aboard = _reconcile(self, w_aboard)
        p3_aboard = acct_aboard["players"]["3"]
        self.assertEqual(w_aboard.units[worker].inside, ship)
        self.assertEqual(p3_aboard["population"]["current"], pop_before)
        self.assertEqual(p3_aboard["economy"]["collected"]["food"], 4)
        self.assertEqual(p3_aboard["economy"]["delivered"]["food"], 0)
        self.assertEqual(p3_aboard["economy"]["carrying"]["food"], 4)
        self.assertEqual(p3_aboard["economy"]["cargo_lost"]["food"], 0)
        self.assertEqual(p3_aboard["economy"]["stock"]["food"], 100)
        self.assertEqual(p3_aboard["carriers"]["currently_inside"], 1)
        self.assertEqual(cross_aboard["seats"]["3"]["aboard_at_end"], 1)
        self.assertEqual(cross_aboard["seats"]["3"]["cross_island"], 0)
        # Same-team seat 9 is bit-for-bit isolated between ship-sunk and unlanded branches at same tick.
        for key in ("economy", "population", "carriers"):
            self.assertEqual(acct_sunk["players"]["9"][key], acct_aboard["players"]["9"][key])
        self.assertEqual(cross_sunk["seats"]["9"], cross_aboard["seats"]["9"])

        # --- Branch 3 (Counterfactual): Temporary order detour (move -> idle -> build house -> gather) ---
        w_temp = snap.fork()
        self._land_on_east_shore(w_temp, ship, worker)
        _issue_ok(self, w_temp, {3: [Order(worker, "move", point=(21.5, 8.5))]})
        _step_until(self, w_temp, lambda: w_temp.units[worker].order.verb == "idle")
        self.assertEqual(w_temp.units[worker].cargo, 4)
        _issue_ok(self, w_temp, {3: [Order(worker, "idle")]})
        for _ in range(4):
            w_temp.step()
        self.assertEqual(w_temp.units[worker].cargo, 4)
        _issue_ok(self, w_temp, {3: [Order(worker, "build", point=(24, 9), item="house")]})
        house = max(uid for uid, u in w_temp.units.items() if u.owner == 3 and u.kind == "house")
        _step_until(self, w_temp, lambda: w_temp.units[house].builders_needed == 0)
        self.assertEqual(w_temp.units[worker].cargo, 4)
        self.assertEqual(w_temp.players[3].stock[1], 95)  # 120 - 25 wood for house
        _issue_ok(self, w_temp, {3: [Order(worker, "gather", w_temp.resource_handle(3, e_berry))]})
        _step_until(self, w_temp, lambda: w_temp.players[3].totals.get("delivered", [0] * 4)[0] >= 10)
        acct_temp, cross_temp = _reconcile(self, w_temp)
        self.assertEqual(_deliveries(w_temp, worker), [("food", 10)])
        self.assertEqual(acct_temp["players"]["3"]["economy"]["stock"]["food"], 110)
        self.assertEqual(acct_temp["players"]["3"]["economy"]["spent_by_category"]["build"]["wood"], 25)
        self.assertEqual(acct_temp["players"]["3"]["population"]["housing"], 10)  # east_tc(5) + house(5)
        self.assertEqual(cross_temp["seats"]["3"]["cross_island"], 1)

        # --- Branch 4 (Counterfactual): Previous gather site (west farm) destroyed while in transit ---
        w_dest = snap.fork()
        w_dest.observe(7)
        _issue_ok(
            self,
            w_dest,
            {
                7: [Order(ram, "attack", w_dest.contact_id(7, farm))],
                3: [Order(ship, "move", point=(19.5, 5.5))],
            },
        )
        _step_until(self, w_dest, lambda: farm not in w_dest.units and w_dest.units[ship].order.verb == "idle")
        self.assertEqual(w_dest.nodes[farm_node].amount, 0)
        self.assertEqual(w_dest.harvest.state()["nodes"][str(farm_node)]["destroyed"], 171)
        _issue_ok(self, w_dest, {3: [Order(ship, "unload", point=(20.5, 5.5))]})
        w_dest.step()
        self.assertEqual(w_dest.units[worker].cargo, 4)
        # Re-ordering the destroyed farm is cleanly rejected without losing carried food.
        self.assertEqual(
            w_dest.issue({3: [Order(worker, "gather", w_dest.resource_handle(3, farm_node))]})[0][2],
            "spent_site",
        )
        self.assertEqual(w_dest.units[worker].cargo, 4)
        _issue_ok(self, w_dest, {3: [Order(worker, "gather", w_dest.resource_handle(3, e_berry))]})
        _step_until(self, w_dest, lambda: w_dest.players[3].totals.get("delivered", [0] * 4)[0] >= 10)
        acct_dest, cross_dest = _reconcile(self, w_dest)
        self.assertEqual(_deliveries(w_dest, worker), [("food", 10)])
        self.assertEqual(acct_dest["players"]["3"]["economy"]["delivered"]["food"], 10)
        self.assertEqual(acct_dest["players"]["3"]["economy"]["cargo_lost"]["food"], 0)
        self.assertEqual(cross_dest["seats"]["3"]["cross_island"], 1)

        # --- Branch 5 (Counterfactual): Carrying food, switch to gold -> delivers food first, then gold ---
        w_switch = snap.fork()
        self._land_on_east_shore(w_switch, ship, worker)
        _issue_ok(self, w_switch, {3: [Order(worker, "gather", w_switch.resource_handle(3, e_gold))]})
        _step_until(self, w_switch, lambda: w_switch.players[3].totals.get("delivered", [0] * 4)[0] == 4)
        # Gold node is untouched until carried food is deposited.
        self.assertEqual(w_switch.nodes[e_gold].amount, 40)
        _step_until(self, w_switch, lambda: w_switch.players[3].totals.get("delivered", [0] * 4)[2] >= 10)
        acct_sw, cross_sw = _reconcile(self, w_switch)
        p3_sw = acct_sw["players"]["3"]
        self.assertEqual(_deliveries(w_switch, worker), [("food", 4), ("gold", 10)])
        self.assertEqual(p3_sw["economy"]["stock"]["food"], 104)
        self.assertEqual(p3_sw["economy"]["stock"]["gold"], 10)
        self.assertEqual(p3_sw["economy"]["carrying"]["total"], 0)
        self.assertEqual(p3_sw["economy"]["cargo_lost"]["total"], 0)
        self.assertEqual(cross_sw["seats"]["3"]["cross_island"], 1)

        # Snapshot immutability & deterministic fork replay parity.
        self.assertEqual(snap.checksum(), snap_checksum)
        w_replay = snap.fork()
        self._land_on_east_shore(w_replay, ship, worker)
        _issue_ok(self, w_replay, {3: [Order(worker, "gather", w_replay.resource_handle(3, e_berry))]})
        _step_until(self, w_replay, lambda: w_replay.tick == w_main.tick)
        self.assertEqual(w_replay.checksum(), w_main.checksum())

    def test_cross_shore_stranded_without_matching_depot_then_build_camp_and_deliver(self):
        w = World(
            Grid(TWO_ISLAND_ROWS),
            [Slot(1, age=3, stock=(0, 150, 0, 0))],
            rules=RULES,
            seed=17,
            hz=4,
            limit_s=300,
            trace=True,
        )
        ship = w.spawn(1, "transport", (12.5, 5.5))
        worker = w.spawn(1, "villager", (9.5, 5.5))
        w_tree = w.resource("wood", (9.5, 4.5), 30)
        # East island has only a mining_camp (gold/stone), no wood drop-off anywhere.
        w.spawn(1, "mining_camp", (25, 5))
        e_gold = w.resource("gold", (22.5, 5.5), 30)

        _issue_ok(self, w, {1: [Order(worker, "gather", w.resource_handle(1, w_tree))]})
        _step_until(self, w, lambda: w.units[worker].cargo == 4)
        _issue_ok(self, w, {1: [Order(worker, "board", ship)]})
        _step_until(self, w, lambda: w.units[worker].inside == ship)
        _issue_ok(self, w, {1: [Order(ship, "move", point=(19.5, 5.5))]})
        _step_until(self, w, lambda: w.units[ship].order.verb == "idle")
        _issue_ok(self, w, {1: [Order(ship, "unload", point=(20.5, 5.5))]})
        w.step()

        # Switching to gold with no wood depot leaves the worker stranded with cargo preserved.
        _issue_ok(self, w, {1: [Order(worker, "gather", w.resource_handle(1, e_gold))]})
        for _ in range(8):
            w.step()
        acct_stranded, _ = _reconcile(self, w)
        self.assertEqual(acct_stranded["players"]["1"]["idle_and_stuck"]["end_stranded_gatherers"], 1)
        self.assertEqual(acct_stranded["players"]["1"]["economy"]["carrying"]["wood"], 4)
        self.assertEqual(w.nodes[e_gold].amount, 30)

        # Building a lumber_camp on east island preserves wood cargo, then allows full delivery + mining.
        _issue_ok(self, w, {1: [Order(worker, "build", point=(22, 7), item="lumber_camp")]})
        camp = max(uid for uid, u in w.units.items() if u.kind == "lumber_camp")
        _step_until(self, w, lambda: w.units[camp].builders_needed == 0)
        self.assertEqual(w.units[worker].cargo, 4)
        _issue_ok(self, w, {1: [Order(worker, "gather", w.resource_handle(1, e_gold))]})
        _step_until(self, w, lambda: w.players[1].totals.get("delivered", [0] * 4)[2] >= 10)
        acct_done, cross_done = _reconcile(self, w)
        self.assertEqual(_deliveries(w, worker), [("wood", 4), ("gold", 10)])
        self.assertEqual(acct_done["players"]["1"]["economy"]["stock"]["wood"], 54)  # 150 - 100 + 4
        self.assertEqual(acct_done["players"]["1"]["economy"]["stock"]["gold"], 10)
        self.assertEqual(acct_done["players"]["1"]["idle_and_stuck"]["end_stranded_gatherers"], 0)
        self.assertEqual(cross_done["seats"]["1"]["cross_island"], 1)


class CargoPassageSessionAndPublicScenarioTests(unittest.TestCase):
    """Session fork/save/load replay and public two-shore scenario verification."""

    def test_session_fork_save_load_and_mid_voyage_resume(self):
        scenario = {
            "schema": "sim.scenario.v1",
            "map": list(TWO_ISLAND_ROWS),
            "slots": [
                {"id": 3, "team": 1, "age": 3, "stock": [100, 100, 0, 0]},
                {"id": 9, "team": 1, "age": 3, "stock": [50, 50, 0, 0]},
                {"id": 7, "team": 2, "age": 3},
            ],
            "seed": 29,
            "hz": 4,
            "limit_s": 300,
            "units": [
                {"label": "east_tc", "owner": 3, "kind": "town_center", "pos": [24, 5]},
                {"label": "ship", "owner": 3, "kind": "transport", "pos": [12.5, 5.5]},
                {"label": "worker", "owner": 3, "kind": "villager", "pos": [9.5, 5.5]},
                {"label": "ally_tc", "owner": 9, "kind": "town_center", "pos": [3, 9]},
                {"label": "ally_v", "owner": 9, "kind": "villager", "pos": [6.5, 9.5]},
                {"label": "g1", "owner": 7, "kind": "galley", "pos": [16.5, 11.5]},
                {"label": "g2", "owner": 7, "kind": "galley", "pos": [17.5, 11.5]},
            ],
            "nodes": [
                {"label": "w_wood", "kind": "wood", "pos": [9.5, 4.5], "amount": 40},
                {"label": "e_gold", "kind": "gold", "pos": [21.5, 5.5], "amount": 40},
                {"label": "a_wood", "kind": "wood", "pos": [7.5, 9.5], "amount": 40},
            ],
            "orders": [
                {"owner": 3, "actor": "worker", "verb": "gather", "target": "w_wood"},
                {"owner": 9, "actor": "ally_v", "verb": "gather", "target": "a_wood"},
            ],
        }
        sess = Session.scenario(scenario, manual=[3, 9, 7])
        v3 = sess.observe(3)
        ship = next(u.id for u in v3.own if u.kind == "transport")
        worker = next(u.id for u in v3.own if u.kind == "villager")
        e_gold_h = next(r[0] for r in v3.resources if r[1] == "gold")

        # Gather partial wood (4), board transport, and sail to mid-channel via Session.step.
        while next(u for u in sess.observe(3).own if u.id == worker).cargo < 4:
            sess.step({3: [], 9: [], 7: []}, ticks=1)
        sess.step({3: [Order(worker, "board", ship)], 9: [], 7: []}, ticks=12)
        self.assertEqual(next(u for u in sess.observe(3).own if u.id == worker).inside, ship)
        sess.step({3: [Order(ship, "move", point=(16.5, 5.5))], 9: [], 7: []}, ticks=16)
        mid_frame = sess.turn.index
        mid_checksum = sess.checksum

        # Fork mid-voyage Session into delivery branch and sunk branch.
        s_deliv = sess.fork()
        s_sunk = sess.fork()

        # Delivery branch: cross, unload, switch from wood to gold, deliver both.
        s_deliv.step({3: [Order(ship, "move", point=(19.5, 5.5))], 9: [], 7: []}, ticks=12)
        s_deliv.step({3: [Order(ship, "unload", point=(20.5, 5.5))], 9: [], 7: []}, ticks=2)
        s_deliv.step({3: [Order(worker, "gather", e_gold_h)], 9: [], 7: []}, ticks=200)
        acct_d, cross_d = _reconcile(self, s_deliv._world)
        self.assertEqual(_deliveries(s_deliv._world, worker), [("wood", 4), ("gold", 10)])
        self.assertEqual(cross_d["seats"]["3"]["cross_island"], 1)

        # Sunk branch: enemy galleys sink ship carrying loaded villager.
        v7 = s_sunk.observe(7)
        ship_contact = next(c.id for c in v7.visible if c.kind == "transport")
        galleys = [u.id for u in v7.own if u.kind == "galley"]
        s_sunk.step({3: [], 9: [], 7: [Order(g, "attack", ship_contact) for g in galleys]}, ticks=100)
        acct_s, cross_s = _reconcile(self, s_sunk._world)
        self.assertEqual(acct_s["players"]["3"]["economy"]["cargo_lost"]["wood"], 4)
        self.assertEqual(acct_s["players"]["3"]["carriers"]["carrier_lost_deaths"], 1)
        self.assertEqual(cross_s["seats"]["3"]["lost_at_sea"], 1)

        # Save/load round-trip (dumps/loads + file save/load at mid_frame) reproduces exact state.
        reloaded_sunk = Session.loads(s_sunk.dumps(), expected=s_sunk.checksum)
        self.assertEqual(reloaded_sunk.checksum, s_sunk.checksum)
        self.assertEqual(accounting_summarize(reloaded_sunk._world), acct_s)
        self.assertEqual(crossings_summarize(reloaded_sunk._world), cross_s)

        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "cargo_delivery.json"
            saved_digest = s_deliv.save(path)
            self.assertEqual(saved_digest, s_deliv.checksum)
            loaded_full = Session.load(path, expected=saved_digest)
            self.assertEqual(loaded_full.checksum, s_deliv.checksum)
            self.assertEqual(accounting_summarize(loaded_full._world), acct_d)
            self.assertEqual(crossings_summarize(loaded_full._world), cross_d)

            # Truncated resume at mid_frame matches pre-fork checksum and replays identically.
            resumed = Session.load(path, at=mid_frame)
            self.assertEqual(resumed.checksum, mid_checksum)
            resumed.control(manual=(3, 9, 7))
            resumed.step({3: [Order(ship, "move", point=(19.5, 5.5))], 9: [], 7: []}, ticks=12)
            resumed.step({3: [Order(ship, "unload", point=(20.5, 5.5))], 9: [], 7: []}, ticks=2)
            resumed.step({3: [Order(worker, "gather", e_gold_h)], 9: [], 7: []}, ticks=200)
            self.assertEqual(resumed.checksum, s_deliv.checksum)

    def test_public_coastal_landing_scenario_and_two_shore_cargo_flow(self):
        # 1) Run the public runnable two-shore scenario sim/examples/coastal_landing.json as-is.
        public_path = EXAMPLES / "coastal_landing.json"
        public_data = json.loads(public_path.read_text(encoding="utf8"))
        game = Session.scenario(public_path, policies=coastal.controllers(coastal.preset("landing")))
        coastal.advance(game, steps=40)
        acct_pub, cross_pub = _reconcile(self, game._world)
        self.assertEqual(cross_pub["seats"]["2"]["cross_island"], 3)
        reloaded_pub = Session.loads(game.dumps(), expected=game.checksum)
        self.assertEqual(accounting_summarize(reloaded_pub._world), acct_pub)
        self.assertEqual(crossings_summarize(reloaded_pub._world), cross_pub)

        # 2) Run a cross-shore worker cargo passage directly on coastal_landing.json's two-shore map
        # (south island y=25..30 -> channel y=16..24 -> north mainland y=0..15).
        cargo_cfg = {
            "schema": "sim.scenario.v1",
            "map": public_data["map"],
            "slots": [
                {"id": 2, "team": 1, "age": 3, "stock": [100, 100, 0, 0]},
                {"id": 5, "team": 1, "age": 3, "stock": [80, 80, 0, 0]},
                {"id": 7, "team": 2, "age": 3},
            ],
            "seed": 67,
            "hz": 4,
            "limit_s": 200,
            "units": [
                {"label": "north_tc", "owner": 2, "kind": "town_center", "pos": [12, 12]},
                {"label": "ferry", "owner": 2, "kind": "transport", "pos": [7.5, 24.5]},
                {"label": "porter", "owner": 2, "kind": "villager", "pos": [7.5, 25.5]},
                {"label": "ally_tc", "owner": 5, "kind": "town_center", "pos": [40, 8]},
                {"label": "ally_v", "owner": 5, "kind": "villager", "pos": [43.5, 8.5]},
                {"label": "watch", "owner": 7, "kind": "house", "pos": [30, 13]},
            ],
            "nodes": [
                {"label": "island_tree", "kind": "wood", "pos": [6.5, 25.5], "amount": 30},
                {"label": "mainland_gold", "kind": "gold", "pos": [10.5, 14.5], "amount": 30},
                {"label": "ally_berry", "kind": "food", "pos": [44.5, 8.5], "amount": 30},
            ],
            "orders": [
                {"owner": 2, "actor": "porter", "verb": "gather", "target": "island_tree"},
                {"owner": 5, "actor": "ally_v", "verb": "gather", "target": "ally_berry"},
            ],
        }
        s = Session.scenario(cargo_cfg, manual=[2, 5, 7])
        v2 = s.observe(2)
        ferry = next(u.id for u in v2.own if u.kind == "transport")
        porter = next(u.id for u in v2.own if u.kind == "villager")
        gold_h = next(r[0] for r in v2.resources if r[1] == "gold")

        while next(u for u in s.observe(2).own if u.id == porter).cargo < 4:
            s.step({2: [], 5: [], 7: []}, ticks=1)
        s.step({2: [Order(porter, "board", ferry)], 5: [], 7: []}, ticks=12)
        self.assertEqual(next(u for u in s.observe(2).own if u.id == porter).inside, ferry)
        s.step({2: [Order(ferry, "move", point=(7.5, 16.5))], 5: [], 7: []}, ticks=32)
        s.step({2: [Order(ferry, "unload", point=(7.5, 15.5))], 5: [], 7: []}, ticks=2)
        self.assertEqual(next(u for u in s.observe(2).own if u.id == porter).inside, 0)
        s.step({2: [Order(porter, "gather", gold_h)], 5: [], 7: []}, ticks=220)

        acct, cross = _reconcile(self, s._world)
        self.assertEqual(_deliveries(s._world, porter), [("wood", 4), ("gold", 10)])
        self.assertEqual(acct["players"]["2"]["economy"]["stock"]["wood"], 104)
        self.assertEqual(acct["players"]["2"]["economy"]["stock"]["gold"], 10)
        self.assertEqual(acct["players"]["5"]["economy"]["delivered"]["wood"], 0)
        self.assertEqual(acct["players"]["5"]["economy"]["delivered"]["gold"], 0)
        self.assertGreater(acct["players"]["5"]["economy"]["delivered"]["food"], 0)
        self.assertEqual(cross["seats"]["2"]["cross_island"], 1)
        self.assertEqual(cross["seats"]["5"]["cross_island"], 0)
        self.assertEqual(Session.loads(s.dumps(), expected=s.checksum).checksum, s.checksum)


if __name__ == "__main__":
    unittest.main()
