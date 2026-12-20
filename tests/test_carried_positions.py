"""Verify carried/garrisoned unit coordinates across observation, movement, death, unload, and replay."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.accounting import summarize as accounting_summarize
from sim.crossings import summarize as crossings_summarize
from sim.economy import audit
from sim.session import Session

RULES = Rules.load()
# West island x=0..11, channel x=12..19, east island x=20..31, open sea y=12..15.
ROWS = tuple(["." * 12 + "~" * 8 + "." * 12] * 12 + ["~" * 32] * 4)


def _issue_ok(tc: unittest.TestCase, w: World, intents: dict[int, list[Order]]) -> None:
    replies = w.issue(intents)
    tc.assertFalse([r for r in replies if r[2]], replies)


def _step_until(tc: unittest.TestCase, w: World, pred, max_ticks: int = 400) -> None:
    for _ in range(max_ticks):
        if pred():
            return
        w.step()
    tc.fail(f"condition not reached within {max_ticks} ticks (tick={w.tick})")


def _own(view, uid: int):
    return next(u for u in view.own if u.id == uid)


def _death(w: World, uid: int) -> dict:
    matches = [e for e in w.events if e["event"] == "death" and e["actor"] == uid]
    assert len(matches) == 1, matches
    return matches[0]


def _check_ledgers(tc: unittest.TestCase, w: World) -> tuple[dict, dict]:
    audit(w)
    acct = accounting_summarize(w)
    cross = crossings_summarize(w)
    tc.assertTrue(acct["reconciliation"]["ok"], acct["reconciliation"]["errors"])
    tc.assertEqual(cross["status"], "ok")
    tc.assertTrue(cross["balanced"], cross["carriers"])
    return acct, cross


class CarriedPositionTests(unittest.TestCase):
    def test_voyage_visibility_isolation_no_land_presence_death_and_unload(self):
        # Compare a loaded transport against an empty twin to verify zero fog leakage.
        slots = [Slot(3, team=1, age=3, stock=(100, 120, 0, 0)), Slot(7, team=2, age=3)]
        w = World(Grid(ROWS), slots, rules=RULES, seed=11, hz=4, limit_s=300, trace=True)
        w.spawn(3, "town_center", (24, 5))
        ship = w.spawn(3, "transport", (12.5, 5.5))
        worker = w.spawn(3, "villager", (9.5, 5.5))
        bystander = w.spawn(3, "villager", (8.5, 5.5))
        berry = w.resource("food", (9.5, 4.5), 30)
        e_berry = w.resource("food", (21.5, 5.5), 30)
        # Enemy scout sits outside east TC/ship sight once ship crosses, and near boarding spot.
        scout = w.spawn(7, "scout", (7.5, 2.5))
        galley_a = w.spawn(7, "galley", (18.5, 11.5))
        galley_b = w.spawn(7, "galley", (19.5, 11.5))

        # Gather partial cargo (4 food) before boarding so cargo ledger is also exercised.
        _issue_ok(self, w, {3: [Order(worker, "gather", w.resource_handle(3, berry))]})
        _step_until(self, w, lambda: w.units[worker].cargo == 4)

        _issue_ok(self, w, {3: [Order(worker, "board", ship)]})
        _step_until(self, w, lambda: w.units[worker].inside == ship)
        board_pos = w.units[worker].pos
        self.assertLess(board_pos[0], 12.0)
        # Immediately after boarding (even before the ship moves), own view reports ship.pos.
        self.assertEqual(_own(w.observe(3), worker).pos, w.units[ship].pos)

        # Stationary sink counterfactual: sinking before any ship movement still records ship.pos.
        w_still = w.fork()
        still_pos = w_still.units[ship].pos
        w_still.kill(w_still.units[ship], galley_a)
        self.assertEqual(_death(w_still, worker)["pos"], still_pos)
        self.assertEqual(_death(w_still, worker)["reason"], "carrier_lost")
        _check_ledgers(self, w_still)

        # Sail ship away from west coast so carried villager's old boarding cell is outside ship sight.
        _issue_ok(self, w, {3: [Order(ship, "move", point=(18.5, 5.5))]})
        _step_until(self, w, lambda: w.units[ship].order.verb == "idle")
        mid_pos = w.units[ship].pos
        self.assertEqual(mid_pos, (18.5, 5.5))
        self.assertEqual(w.units[worker].pos, mid_pos)
        self.assertEqual(_own(w.observe(3), worker).pos, mid_pos)

        # Carried passenger grants no land vision (scout at (7.5, 2.5) is unseen once bystander walks west).
        _issue_ok(self, w, {3: [Order(bystander, "move", point=(1.5, 10.5))]})
        _step_until(self, w, lambda: w.units[bystander].order.verb == "idle")
        v3_mid = w.observe(3)
        self.assertFalse(any(c.kind == "scout" for c in v3_mid.visible))

        # Carried passenger causes no land footprint/collision at old boarding cell.
        w_foot = w.fork()
        w_foot.spawn(3, "house", (11, 5))
        _issue_ok(self, w_foot, {3: [Order(bystander, "move", point=(11.5, 6.5))]})
        _step_until(self, w_foot, lambda: w_foot.units[bystander].order.verb == "idle")
        audit(w_foot)

        # Enemy view cannot see the passenger inside the transport (fog isolation).
        v7_mid = w.observe(7)
        self.assertTrue(any(c.kind == "transport" for c in v7_mid.visible))
        self.assertFalse(any(c.kind == "villager" for c in (*v7_mid.visible, *v7_mid.memory)))

        snap = w.snapshot()
        snap_chk = snap.checksum()

        # Branch A: ship sunk at mid-sea -> ship & passenger death events share exact wreck coords.
        w_sunk = snap.fork()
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
        d_ship = _death(w_sunk, ship)
        d_worker = _death(w_sunk, worker)
        self.assertEqual(d_ship["pos"], mid_pos)
        self.assertEqual(d_worker["pos"], mid_pos)
        self.assertNotEqual(d_worker["pos"], board_pos)
        self.assertEqual(d_worker["reason"], "carrier_lost")
        acct_s, cross_s = _check_ledgers(self, w_sunk)
        self.assertEqual(acct_s["players"]["3"]["economy"]["cargo_lost"]["food"], 4)
        self.assertEqual(acct_s["players"]["3"]["carriers"]["carrier_lost_deaths"], 1)
        self.assertEqual(cross_s["seats"]["3"]["lost_at_sea"], 1)
        self.assertEqual(cross_s["trips"][0]["origin"], [0, 0])
        self.assertEqual(cross_s["trips"][0]["evidence"][0], "spawn@0")

        # Branch B: disembark on east island -> coordinates recover to legal east-shore land cell.
        w_land = snap.fork()
        _issue_ok(self, w_land, {3: [Order(ship, "move", point=(19.5, 5.5))]})
        _step_until(self, w_land, lambda: w_land.units[ship].order.verb == "idle")
        _issue_ok(self, w_land, {3: [Order(ship, "unload", point=(20.5, 5.5))]})
        w_land.step()
        landed = w_land.units[worker]
        self.assertEqual(landed.inside, 0)
        self.assertGreaterEqual(landed.x, 20.0)
        self.assertTrue(w_land.grid.allows(landed.pos, "land"))
        self.assertEqual(_own(w_land.observe(3), worker).pos, landed.pos)
        self.assertEqual(landed.cargo, 4)
        _issue_ok(self, w_land, {3: [Order(worker, "gather", w_land.resource_handle(3, e_berry))]})
        _step_until(self, w_land, lambda: w_land.players[3].totals.get("delivered", [0] * 4)[0] >= 10)
        acct_l, cross_l = _check_ledgers(self, w_land)
        self.assertEqual(acct_l["players"]["3"]["economy"]["delivered"]["food"], 10)
        self.assertEqual(cross_l["seats"]["3"]["cross_island"], 1)
        self.assertEqual(cross_l["trips"][0]["origin"], [0, 0])
        self.assertEqual(cross_l["trips"][0]["evidence"], ["spawn@0", "different_component"])
        self.assertEqual(snap.checksum(), snap_chk)

    def test_empty_vs_loaded_transport_fog_parity(self):
        # Enemy observation of a passing ship must not differ whether or not it holds passengers.
        slots = [Slot(1, age=3), Slot(2, age=3)]
        base = World(Grid(ROWS), slots, rules=RULES, seed=19, hz=4, trace=True)
        ship = base.spawn(1, "transport", (12.5, 5.5))
        base.spawn(2, "galley", (16.5, 9.5))
        loaded = base.fork()
        rider = loaded.spawn(1, "knight", (11.5, 5.5))
        _issue_ok(self, loaded, {1: [Order(rider, "board", ship)]})
        _step_until(self, loaded, lambda: loaded.units[rider].inside == ship)
        while base.tick < loaded.tick:
            base.step()
        for w in (base, loaded):
            _issue_ok(self, w, {1: [Order(ship, "move", point=(16.5, 5.5))]})
        for _ in range(20):
            base.step()
            loaded.step()
            self.assertEqual(base.observe(2), loaded.observe(2))
        self.assertEqual(_own(loaded.observe(1), rider).pos, loaded.units[ship].pos)

    def test_shallows_origin_preserved_and_wreck_coords_synced(self):
        shallow_rows = list(ROWS)
        shallow_rows[4] = "." * 11 + "=" + shallow_rows[4][12:]
        w = World(Grid(shallow_rows), [Slot(1, age=3), Slot(2, age=3)], rules=RULES, seed=23, hz=4, trace=True)
        ship = w.spawn(1, "transport", (12.5, 5.0))
        wader = w.spawn(1, "knight", (11.5, 4.5))
        rider = w.spawn(1, "knight", (11.5, 5.5))
        _issue_ok(self, w, {1: [Order(wader, "board", ship), Order(rider, "board", ship)]})
        _step_until(self, w, lambda: w.units[wader].inside == ship and w.units[rider].inside == ship)
        _issue_ok(self, w, {1: [Order(ship, "move", point=(16.5, 5.0))]})
        _step_until(self, w, lambda: w.units[ship].order.verb == "idle")
        for uid in (wader, rider):
            self.assertEqual(_own(w.observe(1), uid).pos, (16.5, 5.0))

        # Sunk branch: both record sea wreck coords.
        w_sunk = w.fork()
        w_sunk.kill(w_sunk.units[ship], 0)
        for uid in (wader, rider):
            self.assertEqual(_death(w_sunk, uid)["pos"], (16.5, 5.0))
        _check_ledgers(self, w_sunk)

        # Landing branch: shallows-born wader stays unknown/no_origin while dry-land rider crosses.
        _issue_ok(self, w, {1: [Order(ship, "move", point=(19.5, 5.0))]})
        _step_until(self, w, lambda: w.units[ship].order.verb == "idle")
        _issue_ok(self, w, {1: [Order(ship, "unload", point=(20.5, 5.0))]})
        w.step()
        _, cross = _check_ledgers(self, w)
        why = {t["passenger"]: (t["outcome"], t["evidence"][-1]) for t in cross["trips"]}
        self.assertEqual(why[wader], ("unknown", "no_origin"))
        self.assertEqual(why[rider], ("cross_island", "different_component"))

    def test_nested_carriers_dock_and_custom_mobile_garrison(self):
        # 1) Standard API nesting: villager inside transport inside dock.
        w = World(Grid(ROWS), [Slot(1, age=3), Slot(2, age=3)], rules=RULES, seed=31, hz=4, trace=True)
        dock = w.spawn(1, "dock", (14.5, 13.5))
        ship = w.spawn(1, "transport", (12.5, 5.5))
        worker = w.spawn(1, "villager", (11.5, 5.5))
        _issue_ok(self, w, {1: [Order(worker, "board", ship)]})
        _step_until(self, w, lambda: w.units[worker].inside == ship)
        _issue_ok(self, w, {1: [Order(ship, "board", dock)]})
        _step_until(self, w, lambda: w.units[ship].inside == dock)

        dock_pos = w.units[dock].pos
        v1 = w.observe(1)
        self.assertEqual(_own(v1, ship).pos, dock_pos)
        self.assertEqual(_own(v1, worker).pos, dock_pos)

        # Fork A: dock unloads ship -> worker view immediately follows unloaded ship's new pos.
        w_exit = w.fork()
        _issue_ok(self, w_exit, {1: [Order(dock, "unload")]})
        ship_exit_pos = w_exit.units[ship].pos
        self.assertEqual(w_exit.units[ship].inside, 0)
        self.assertEqual(_own(w_exit.observe(1), worker).pos, ship_exit_pos)
        w_exit.kill(w_exit.units[ship], 0)
        self.assertEqual(_death(w_exit, worker)["pos"], ship_exit_pos)
        _check_ledgers(self, w_exit)

        # Fork B: dock destroyed -> freed dock tiles unload ship, worker follows ship, sinking logs ship.pos.
        w_destroy = w.fork()
        w_destroy.kill(w_destroy.units[dock], 0)
        self.assertEqual(w_destroy.units[ship].inside, 0)
        self.assertEqual(w_destroy.units[worker].inside, ship)
        self.assertEqual(_own(w_destroy.observe(1), worker).pos, w_destroy.units[ship].pos)
        wreck_pos = w_destroy.units[ship].pos
        w_destroy.kill(w_destroy.units[ship], 0)
        self.assertEqual(_death(w_destroy, worker)["pos"], wreck_pos)
        self.assertEqual(_death(w_destroy, worker)["reason"], "carrier_lost")
        _check_ledgers(self, w_destroy)

        # Fork C: direct kill while nested (e.g., resign-kill) resolves outermost dock.pos.
        w_nested_kill = w.fork()
        w_nested_kill.kill(w_nested_kill.units[worker], 0, "resigned")
        self.assertEqual(_death(w_nested_kill, worker)["pos"], dock_pos)

        # 2) Custom-rules mobile land garrison (ram with garrison=4) inside transport.
        raw = deepcopy(RULES.export())
        raw["types"]["ram"]["garrison"] = 4
        custom_rules = Rules.from_dict(raw)
        wc = World(Grid(ROWS), [Slot(1, age=3), Slot(2, age=3)], rules=custom_rules, seed=37, hz=4, trace=True)
        tr = wc.spawn(1, "transport", (12.5, 5.5))
        ram = wc.spawn(1, "ram", (11.5, 5.5))
        inf = wc.spawn(1, "militia", (10.5, 5.5))
        _issue_ok(self, wc, {1: [Order(inf, "board", ram)]})
        _step_until(self, wc, lambda: wc.units[inf].inside == ram)
        _issue_ok(self, wc, {1: [Order(ram, "board", tr)]})
        _step_until(self, wc, lambda: wc.units[ram].inside == tr)
        _issue_ok(self, wc, {1: [Order(tr, "move", point=(16.5, 5.5))]})
        _step_until(self, wc, lambda: wc.units[tr].order.verb == "idle")
        for uid in (tr, ram, inf):
            self.assertEqual(wc.units[uid].pos, (16.5, 5.5))
            self.assertEqual(_own(wc.observe(1), uid).pos, (16.5, 5.5))
        wc.kill(wc.units[tr], 0)
        for uid in (tr, ram, inf):
            self.assertEqual(_death(wc, uid)["pos"], (16.5, 5.5))
        audit(wc)

    def test_session_save_load_mid_voyage_resume_and_replay(self):
        scenario = {
            "schema": "sim.scenario.v1",
            "map": list(ROWS),
            "slots": [
                {"id": 3, "team": 1, "age": 3, "stock": [100, 100, 0, 0]},
                {"id": 7, "team": 2, "age": 3},
            ],
            "seed": 41,
            "hz": 4,
            "limit_s": 240,
            "units": [
                {"label": "east_tc", "owner": 3, "kind": "town_center", "pos": [24, 5]},
                {"label": "ship", "owner": 3, "kind": "transport", "pos": [12.5, 5.5]},
                {"label": "worker", "owner": 3, "kind": "villager", "pos": [9.5, 5.5]},
                {"label": "g1", "owner": 7, "kind": "galley", "pos": [16.5, 11.5]},
                {"label": "g2", "owner": 7, "kind": "galley", "pos": [17.5, 11.5]},
            ],
            "nodes": [
                {"label": "w_wood", "kind": "wood", "pos": [9.5, 4.5], "amount": 30},
                {"label": "e_gold", "kind": "gold", "pos": [21.5, 5.5], "amount": 30},
            ],
            "orders": [{"owner": 3, "actor": "worker", "verb": "gather", "target": "w_wood"}],
        }
        sess = Session.scenario(scenario, manual=[3, 7])
        v3 = sess.observe(3)
        ship = next(u.id for u in v3.own if u.kind == "transport")
        worker = next(u.id for u in v3.own if u.kind == "villager")
        gold_h = next(r[0] for r in v3.resources if r[1] == "gold")

        while _own(sess.observe(3), worker).cargo < 4:
            sess.step({3: [], 7: []}, ticks=1)
        sess.step({3: [Order(worker, "board", ship)], 7: []}, ticks=12)
        sess.step({3: [Order(ship, "move", point=(16.5, 5.5))], 7: []}, ticks=16)

        mid_frame = sess.turn.index
        mid_chk = sess.checksum
        self.assertEqual(_own(sess.observe(3), worker).pos, (16.5, 5.5))
        self.assertFalse(any(c.kind == "villager" for c in sess.observe(7).visible))

        s_sunk = sess.fork()
        galleys = [u.id for u in s_sunk.observe(7).own if u.kind == "galley"]
        ship_c = next(c.id for c in s_sunk.observe(7).visible if c.kind == "transport")
        s_sunk.step({3: [], 7: [Order(g, "attack", ship_c) for g in galleys]}, ticks=100)
        self.assertEqual(_death(s_sunk._world, worker)["pos"], (16.5, 5.5))
        acct_s, cross_s = _check_ledgers(self, s_sunk._world)

        s_land = sess.fork()
        s_land.step({3: [Order(ship, "move", point=(19.5, 5.5))], 7: []}, ticks=12)
        s_land.step({3: [Order(ship, "unload", point=(20.5, 5.5))], 7: []}, ticks=2)
        self.assertGreaterEqual(_own(s_land.observe(3), worker).pos[0], 20.0)
        s_land.step({3: [Order(worker, "gather", gold_h)], 7: []}, ticks=180)
        _check_ledgers(self, s_land._world)

        with TemporaryDirectory() as tmp:
            p_sunk = Path(tmp) / "sunk.json"
            p_land = Path(tmp) / "land.json"
            s_sunk.save(p_sunk)
            s_land.save(p_land)

            loaded_sunk = Session.load(p_sunk, expected=s_sunk.checksum)
            self.assertEqual(_death(loaded_sunk._world, worker)["pos"], (16.5, 5.5))
            self.assertEqual(accounting_summarize(loaded_sunk._world), acct_s)
            self.assertEqual(crossings_summarize(loaded_sunk._world), cross_s)

            resumed = Session.load(p_land, at=mid_frame)
            self.assertEqual(resumed.checksum, mid_chk)
            self.assertEqual(_own(resumed.observe(3), worker).pos, (16.5, 5.5))
            resumed.control(manual=(3, 7))
            resumed.step({3: [Order(ship, "move", point=(19.5, 5.5))], 7: []}, ticks=12)
            resumed.step({3: [Order(ship, "unload", point=(20.5, 5.5))], 7: []}, ticks=2)
            resumed.step({3: [Order(worker, "gather", gold_h)], 7: []}, ticks=180)
            self.assertEqual(resumed.checksum, s_land.checksum)


if __name__ == "__main__":
    unittest.main()
