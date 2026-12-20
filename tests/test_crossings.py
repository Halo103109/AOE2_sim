"""Ship manifest and island crossings, replayed from real traced Worlds."""
from copy import deepcopy
import json
from types import SimpleNamespace
import unittest

from sim import Order, Rules, Slot, World
from sim.crossings import OUTCOMES, summarize
from sim.islands import component
from sim.map import Grid

# West island x 0-9, east island x 20-29, open sea below both (y >= 8).
ROWS = ["." * 10 + "~" * 10 + "." * 10] * 8 + ["~" * 30] * 6
RULES = Rules.load()


def world(rows=ROWS, slots=(Slot(1, age=3), Slot(2, age=3)), **kw):
    return World(Grid(rows), list(slots), rules=RULES, seed=5, limit_s=600, **kw)


def label(w, point):
    land = component(w.grid, point)
    return list(min(land, key=lambda c: (c[1], c[0])))


class CrossingTests(unittest.TestCase):
    def go(self, w, ticks, **orders):
        intents = {int(k[1:]): v for k, v in orders.items()}
        if intents:
            replies = w.issue(intents)
            self.assertFalse([r for r in replies if r[2]], replies)
        for _ in range(ticks):
            if w.outcome is not None:
                break
            w.step()

    def check(self, report, w=None):
        self.assertEqual(json.loads(json.dumps(report)), report)
        self.assertEqual(report["status"], "ok")
        self.assertTrue(report["balanced"], report["carriers"])
        # Manifest conservation: every transport boarding ends in exactly one outcome.
        boarded = sum(m["boarded"] for m in report["carriers"].values())
        self.assertEqual(len(report["trips"]), boarded)
        self.assertEqual(sum(s[o] for s in report["seats"].values() for o in OUTCOMES), boarded)
        for m in report["carriers"].values():
            self.assertEqual(
                m["boarded"],
                m["unloaded"] + m["lost"] + m["removed"] + m["unknown"] + m["aboard"],
            )
        if w is not None:
            before = w.checksum()
            again = summarize(w)
            self.assertEqual(again, report)
            self.assertEqual(w.checksum(), before)
        return report

    def test_crossing_traced_to_landing_and_return_voyage(self):
        w = world()
        ship = w.spawn(1, "transport", (10.5, 4.5))
        rider = w.spawn(1, "knight", (9.5, 4.5))
        self.go(w, 6, s1=[Order(rider, "board", ship)])
        self.go(w, 40, s1=[Order(ship, "move", point=(19.5, 4.5))])
        self.go(w, 2, s1=[Order(ship, "unload", point=(20.5, 4.5))])
        self.assertGreaterEqual(w.units[rider].x, 20)
        self.go(w, 12, s1=[Order(rider, "move", point=(20.5, 4.5))])
        self.go(w, 6, s1=[Order(rider, "board", ship)])
        self.go(w, 40, s1=[Order(ship, "move", point=(10.5, 4.5))])
        self.go(w, 2, s1=[Order(ship, "unload", point=(9.5, 4.5))])
        r = self.check(summarize(w), w)
        west, east = label(w, (0.5, 0.5)), label(w, (29.5, 0.5))
        out, back = r["trips"]
        self.assertEqual((out["outcome"], out["origin"], out["landing"]), ("cross_island", west, east))
        self.assertEqual(out["evidence"], ["spawn@0", "different_component"])
        self.assertGreaterEqual(out["landing_pos"][0], 20)
        self.assertEqual((back["outcome"], back["origin"], back["landing"]), ("cross_island", east, west))
        self.assertTrue(back["evidence"][0].startswith("unload@"))
        self.assertTrue(out["boarded"] < out["ended"] < back["boarded"] < back["ended"])
        self.assertEqual(r["seats"]["1"]["cross_island"], 2)
        self.assertEqual(r["seats"]["1"]["passengers"], [rider])
        self.assertEqual(r["carriers"][str(ship)]["kind"], "transport")
        self.assertEqual(r["carriers"][str(ship)]["removed"], 0)

    def test_coastal_landing_on_same_land_is_not_a_crossing(self):
        w = world()
        ship = w.spawn(1, "transport", (4.5, 8.5))
        rider = w.spawn(1, "knight", (4.5, 7.5))
        self.go(w, 6, s1=[Order(rider, "board", ship)])
        self.go(w, 12, s1=[Order(ship, "move", point=(8.5, 8.5))])
        self.go(w, 2, s1=[Order(ship, "unload", point=(8.5, 7.5))])
        self.assertIsNone(w.units[rider].inside or None)
        r = self.check(summarize(w), w)
        self.assertEqual([t["outcome"] for t in r["trips"]], ["same_island"])
        self.assertEqual(r["seats"]["1"]["cross_island"], 0)

    def test_sunk_ship_loses_passengers_and_survivor_stays_aboard(self):
        w = world()
        safe = w.spawn(1, "transport", (4.5, 8.5))
        doomed = w.spawn(1, "transport", (10.5, 6.5), hp=20)
        rider = w.spawn(1, "knight", (4.5, 7.5))
        a, b = w.spawn(1, "knight", (9.5, 6.5)), w.spawn(1, "knight", (9.5, 5.5))
        self.go(w, 8, s1=[Order(rider, "board", safe), Order(a, "board", doomed),
                          Order(b, "board", doomed)])
        self.assertEqual(w.units[doomed].capacity_used, 2)
        g1, g2 = w.spawn(2, "galley", (12.5, 12.5)), w.spawn(2, "galley", (13.5, 12.5))
        self.go(w, 60, s1=[Order(doomed, "move", point=(14.5, 10.5))],
                s2=[Order(g1, "attack", doomed), Order(g2, "attack", doomed)])
        self.assertNotIn(doomed, w.units)
        r = self.check(summarize(w), w)
        seat = r["seats"]["1"]
        self.assertEqual((seat["lost_at_sea"], seat["removed"], seat["aboard_at_end"]), (2, 0, 1))
        self.assertIsNotNone(r["carriers"][str(doomed)]["sunk"])
        self.assertIsNone(r["carriers"][str(doomed)]["removed_at"])
        self.assertEqual(r["carriers"][str(doomed)]["lost"], 2)
        self.assertEqual(r["carriers"][str(safe)]["capacity_used"], 1)
        lost = [t for t in r["trips"] if t["outcome"] == "lost_at_sea"]
        self.assertTrue(all("death:carrier_lost" in t["evidence"][-1] for t in lost))

    def test_garrison_is_excluded(self):
        w = world()
        hall = w.spawn(1, "town_center", (4, 4))
        worker = w.spawn(1, "villager", (6.5, 3.5))
        self.go(w, 10, s1=[Order(worker, "board", hall)])
        self.assertEqual(w.units[worker].inside, hall)
        self.go(w, 2, s1=[Order(hall, "unload")])
        r = self.check(summarize(w), w)
        self.assertEqual(r["trips"], [])
        self.assertEqual(r["excluded"], {"garrison_boarded": 1, "garrison_unloaded": 1})
        self.assertEqual(r["carriers"], {})

    def test_sparse_seats_ids_and_two_versus_one(self):
        slots = (Slot(3, team=1, age=3), Slot(42, team=1, age=3), Slot(7, age=3))
        w = world(slots=slots)
        w.spawn(3, "villager", (1.5, 1.5))
        ship = w.spawn(3, "transport", (10.5, 4.5))
        w.spawn(3, "villager", (2.5, 1.5))
        riders = [w.spawn(3, "knight", (9.5, 4.5)), w.spawn(3, "knight", (9.5, 3.5))]
        boat = w.spawn(42, "transport", (4.5, 8.5))
        ally = w.spawn(42, "knight", (4.5, 7.5))
        w.spawn(7, "knight", (25.5, 2.5))
        self.go(w, 6, s3=[Order(u, "board", ship) for u in riders],
                s42=[Order(ally, "board", boat)])
        self.go(w, 40, s3=[Order(ship, "move", point=(19.5, 4.5))],
                s42=[Order(boat, "move", point=(8.5, 8.5))])
        self.go(w, 2, s3=[Order(ship, "unload", point=(20.5, 4.5))],
                s42=[Order(boat, "unload", point=(8.5, 7.5))])
        r = self.check(summarize(w), w)
        self.assertEqual(list(r["seats"]), ["3", "7", "42"])
        self.assertEqual(r["seats"]["3"]["cross_island"], 2)
        self.assertEqual(sorted(r["seats"]["3"]["passengers"]), sorted(riders))
        self.assertEqual(r["seats"]["42"]["same_island"], 1)
        self.assertEqual(sum(r["seats"]["7"][o] for o in OUTCOMES), 0)
        self.assertEqual({t["carrier"] for t in r["trips"] if t["seat"] == 3}, {ship})

    def test_missing_evidence_is_unknown_not_a_crossing(self):
        # Local shallow patch on west coast does not connect the two islands:
        # wader born on '=' has no dry-land origin, while rider on '.' proves cross_island.
        local_rows = list(ROWS)
        local_rows[3] = "." * 9 + "=" + local_rows[3][10:]
        w = world(rows=local_rows)
        ship = w.spawn(1, "transport", (10.5, 4.0))
        wader = w.spawn(1, "knight", (9.5, 3.5))   # born on shallows: no land component
        rider = w.spawn(1, "knight", (9.5, 4.5))
        self.go(w, 6, s1=[Order(wader, "board", ship), Order(rider, "board", ship)])
        self.go(w, 40, s1=[Order(ship, "move", point=(19.5, 4.0))])
        self.go(w, 2, s1=[Order(ship, "unload", point=(20.5, 4.0))])
        r = self.check(summarize(w), w)
        why = {t["passenger"]: (t["outcome"], t["evidence"][-1]) for t in r["trips"]}
        self.assertEqual(why[wader], ("unknown", "no_origin"))
        self.assertEqual(why[rider], ("cross_island", "different_component"))

        # Actual shallow ford connecting west and east islands: overland path exists,
        # so changing '.' component cannot prove a crossing and stays unknown.
        ford_rows = list(ROWS)
        ford_rows[3] = "." * 9 + "=" * 11 + "." * 10
        wf = world(rows=ford_rows)
        self.assertTrue(wf.grid.route((9.5, 4.5), (20.5, 4.5), "land", 0))
        ship_f = wf.spawn(1, "transport", (10.5, 5.5))
        wader_f = wf.spawn(1, "knight", (9.5, 3.5))
        rider_f = wf.spawn(1, "knight", (9.5, 5.5))
        self.go(wf, 10, s1=[Order(wader_f, "board", ship_f), Order(rider_f, "board", ship_f)])
        self.go(wf, 40, s1=[Order(ship_f, "move", point=(19.5, 5.5))])
        self.go(wf, 2, s1=[Order(ship_f, "unload", point=(20.5, 5.5))])
        rf = self.check(summarize(wf), wf)
        why_f = {t["passenger"]: (t["outcome"], t["evidence"][-1]) for t in rf["trips"]}
        self.assertEqual(why_f[wader_f], ("unknown", "no_origin"))
        self.assertEqual(why_f[rider_f], ("unknown", "connected_by_shallows"))

    def test_refuses_without_complete_events(self):
        untraced = world(trace=False)
        self.assertEqual(summarize(untraced)["reason"], "trace_disabled")
        w = world()
        ship = w.spawn(1, "transport", (10.5, 4.5))
        rider = w.spawn(1, "knight", (9.5, 4.5))
        self.go(w, 6, s1=[Order(rider, "board", ship)])
        w.events[:] = [e for e in w.events if e["event"] != "boarded"]
        r = summarize(w)
        self.assertEqual((r["status"], r["reason"]), ("unverifiable", "incomplete_events"))
        self.assertEqual(r["traced_vs_counted"], {"boarded": [0, 1]})
        self.assertEqual(summarize(object())["reason"], "not_a_world")
        json.dumps(r)

    def test_real_lifecycle_sink_resign_remove_unload_garrison_and_aboard(self):
        """Reproduce sink, resign-remove, cross/coastal unload, garrison, and aboard together."""
        slots = (Slot(1, team=1, age=3), Slot(2, team=1, age=3), Slot(3, team=2, age=3))
        w = world(
            slots=slots,
            victory="conquest",
            systems={"endgame": {"resign": {"mode": "remove"}}},
        )
        # Seat 1: TC garrison + ship1 (cross, coastal, then sunk) + ship2 (resign-removed).
        tc = w.spawn(1, "town_center", (5, 5))
        vill = w.spawn(1, "villager", (7.5, 4.5))
        ship1 = w.spawn(1, "transport", (10.5, 4.5), hp=20)
        ship2 = w.spawn(1, "transport", (4.5, 8.5))
        k_cross = w.spawn(1, "knight", (9.5, 4.5))
        k_coast = w.spawn(1, "knight", (4.5, 7.5))
        k_sink = w.spawn(1, "knight", (9.5, 5.5))
        k_resign = w.spawn(1, "knight", (5.5, 7.5))
        # Seat 2 (ally keeps match alive after Seat 1 resigns): stays aboard at end.
        w.spawn(2, "barracks", (1.5, 1.5))
        ally_ship = w.spawn(2, "transport", (1.5, 8.5))
        ally_rider = w.spawn(2, "knight", (1.5, 7.5))
        # Seat 3 (enemy): base on east island + galleys to sink ship1.
        w.spawn(3, "barracks", (25.5, 2.5))
        g1 = w.spawn(3, "galley", (13.5, 12.5))
        g2 = w.spawn(3, "galley", (14.5, 12.5))

        # 1) Garrison villager in TC, board k_cross on ship1, k_coast on ship2, ally on ally_ship.
        g_stay = w.spawn(1, "villager", (7.5, 5.5))
        self.go(
            w, 10,
            s1=[Order(vill, "board", tc), Order(g_stay, "board", tc),
                Order(k_cross, "board", ship1), Order(k_coast, "board", ship2)],
            s2=[Order(ally_rider, "board", ally_ship)],
        )
        self.assertEqual(w.units[vill].inside, tc)
        self.assertEqual(w.units[g_stay].inside, tc)
        self.assertEqual(w.units[ally_rider].inside, ally_ship)

        # 2) Unload TC garrison; sail ship1 across to east; coastal-move ship2 on west shore.
        self.go(
            w, 40,
            s1=[Order(tc, "unload"), Order(ship1, "move", point=(19.5, 4.5)),
                Order(ship2, "move", point=(7.5, 8.5))],
        )
        # Re-garrison g_stay in TC so a garrisoned unit is also present when Seat 1 resigns.
        self.go(
            w, 10,
            s1=[Order(g_stay, "board", tc),
                Order(ship1, "unload", point=(20.5, 4.5)),
                Order(ship2, "unload", point=(7.5, 7.5))],
        )
        self.assertEqual(w.units[g_stay].inside, tc)
        self.assertGreaterEqual(w.units[k_cross].x, 20)
        self.assertLess(w.units[k_coast].x, 10)

        # 3) Return ship1 to west, load k_sink onto ship1 and k_resign onto ship2.
        self.go(
            w, 40,
            s1=[Order(ship1, "move", point=(10.5, 5.5)),
                Order(ship2, "move", point=(5.5, 8.5))],
        )
        self.go(w, 8, s1=[Order(k_sink, "board", ship1), Order(k_resign, "board", ship2)])
        self.assertEqual(w.units[k_sink].inside, ship1)
        self.assertEqual(w.units[k_resign].inside, ship2)

        # 4) Enemy galleys sink ship1 in combat -> k_sink is lost_at_sea.
        self.go(
            w, 60,
            s1=[Order(ship1, "move", point=(14.5, 10.5))],
            s3=[Order(g1, "attack", ship1), Order(g2, "attack", ship1)],
        )
        self.assertNotIn(ship1, w.units)
        self.assertNotIn(k_sink, w.units)

        # 5) Seat 1 resigns via real Order -> k_resign, g_stay & ship2 leave via 'removed' events.
        self.go(w, 2, s1=[Order(ship2, "resign")])
        self.assertNotIn(ship2, w.units)
        self.assertNotIn(k_resign, w.units)
        self.assertNotIn(g_stay, w.units)
        self.assertGreater(w.counts["removed"], 0)
        self.assertIn(ally_ship, w.units)
        self.assertEqual(w.units[ally_rider].inside, ally_ship)

        r = self.check(summarize(w), w)
        s1 = r["seats"]["1"]
        self.assertEqual(
            (s1["cross_island"], s1["same_island"], s1["lost_at_sea"],
             s1["removed"], s1["aboard_at_end"], s1["unknown"]),
            (1, 1, 1, 1, 0, 0),
        )
        self.assertEqual(r["seats"]["2"]["aboard_at_end"], 1)
        self.assertEqual(r["excluded"], {"garrison_boarded": 3, "garrison_unloaded": 2})

        c1 = r["carriers"][str(ship1)]
        self.assertEqual((c1["boarded"], c1["unloaded"], c1["lost"], c1["removed"], c1["aboard"]),
                         (2, 1, 1, 0, 0))
        self.assertIsNotNone(c1["sunk"])
        self.assertIsNone(c1["removed_at"])

        c2 = r["carriers"][str(ship2)]
        self.assertEqual((c2["boarded"], c2["unloaded"], c2["lost"], c2["removed"], c2["aboard"]),
                         (2, 1, 0, 1, 0))
        self.assertIsNone(c2["sunk"])
        self.assertIsNotNone(c2["removed_at"])

        c_ally = r["carriers"][str(ally_ship)]
        self.assertEqual((c_ally["boarded"], c_ally["aboard"], c_ally["capacity_used"]), (1, 1, 1))

        by_pax = {t["passenger"]: t for t in r["trips"]}
        self.assertEqual(by_pax[k_sink]["outcome"], "lost_at_sea")
        self.assertIn("death:carrier_lost@", by_pax[k_sink]["evidence"][-1])
        self.assertEqual(by_pax[k_resign]["outcome"], "removed")
        self.assertIn("removed:resigned@", by_pax[k_resign]["evidence"][-1])

    def test_resign_kill_mode_and_elimination_remove_are_not_sea_losses(self):
        # Mode 1: resign with mode="kill" emits death(reason="resigned"), not sea loss.
        w = world(
            victory="conquest",
            systems={"endgame": {"resign": {"mode": "kill"}}},
        )
        ship = w.spawn(1, "transport", (10.5, 4.5))
        rider = w.spawn(1, "knight", (9.5, 4.5))
        w.spawn(2, "barracks", (25.5, 2.5))
        self.go(w, 6, s1=[Order(rider, "board", ship)])
        self.go(w, 2, s1=[Order(ship, "resign")])
        self.assertNotIn(ship, w.units)
        r = self.check(summarize(w), w)
        self.assertEqual((r["seats"]["1"]["lost_at_sea"], r["seats"]["1"]["removed"]), (0, 1))
        self.assertEqual(r["trips"][0]["outcome"], "removed")
        self.assertTrue(r["trips"][0]["evidence"][-1].startswith("death:resigned@"))
        c = r["carriers"][str(ship)]
        self.assertEqual((c["lost"], c["removed"], c["sunk"]), (0, 1, None))
        self.assertIsNotNone(c["removed_at"])

        # Mode 2: elimination with eliminated="remove" removes loaded transport at sea.
        we = world(
            victory="conquest",
            systems={
                "endgame": {
                    "eliminated": "remove",
                    "alive": {"units": [], "producers": False, "buildings": ["barracks"]},
                }
            },
        )
        b1 = we.spawn(1, "barracks", (4.5, 4.5), hp=1)
        ship_e = we.spawn(1, "transport", (10.5, 4.5))
        rider_e = we.spawn(1, "knight", (9.5, 4.5))
        w2_b = we.spawn(2, "barracks", (25.5, 2.5))
        raider = we.spawn(2, "knight", (6.5, 4.5))
        self.go(we, 6, s1=[Order(rider_e, "board", ship_e)])
        self.assertEqual(we.units[rider_e].inside, ship_e)
        self.go(we, 10, s2=[Order(raider, "attack", b1)])
        self.assertNotIn(b1, we.units)
        self.assertNotIn(ship_e, we.units)
        self.assertIn(w2_b, we.units)
        self.assertGreater(we.counts["removed"], 0)
        re = self.check(summarize(we), we)
        self.assertEqual((re["seats"]["1"]["lost_at_sea"], re["seats"]["1"]["removed"]), (0, 1))
        self.assertEqual(re["trips"][0]["outcome"], "removed")
        self.assertTrue(re["trips"][0]["evidence"][-1].startswith("removed:"))
        ce = re["carriers"][str(ship_e)]
        self.assertEqual((ce["lost"], ce["removed"], ce["sunk"]), (0, 1, None))
        self.assertIsNotNone(ce["removed_at"])

    def test_shallows_diagonal_pinch_three_islands_and_shallow_landing(self):
        # 1) Diagonal-only '=' pinch cannot be walked across in Grid: proves cross_island.
        pinch_rows = list(ROWS)
        pinch_rows[2] = "." * 10 + "=" * 5 + "~" * 5 + "." * 10
        pinch_rows[3] = "." * 10 + "~" * 5 + "=" * 5 + "." * 10
        wp = world(rows=pinch_rows)
        self.assertEqual(wp.grid.route((9.5, 4.5), (20.5, 4.5), "land", 0), [])
        ship = wp.spawn(1, "transport", (10.5, 5.5))
        rider = wp.spawn(1, "knight", (9.5, 5.5))
        self.go(wp, 6, s1=[Order(rider, "board", ship)])
        self.go(wp, 40, s1=[Order(ship, "move", point=(19.5, 5.5))])
        self.go(wp, 2, s1=[Order(ship, "unload", point=(20.5, 5.5))])
        rp = self.check(summarize(wp), wp)
        self.assertEqual(rp["trips"][0]["outcome"], "cross_island")
        self.assertEqual(rp["trips"][0]["evidence"][-1], "different_component")

        # 2) Three landmasses: West (0..5) + Middle (10..15) joined by '=' ford,
        #    Far (22..27) separated by deep water '~'.
        tri_rows = ["." * 6 + "~" * 4 + "." * 6 + "~" * 6 + "." * 6] * 6 + ["~" * 28] * 4
        tri_rows[1] = "." * 6 + "=" * 4 + "." * 6 + "~" * 6 + "." * 6
        wt = world(rows=tri_rows)
        self.assertTrue(wt.grid.route((4.5, 4.5), (11.5, 4.5), "land", 0))
        self.assertEqual(wt.grid.route((4.5, 4.5), (23.5, 4.5), "land", 0), [])
        s_mid = wt.spawn(1, "transport", (6.5, 4.5))
        r_mid = wt.spawn(1, "knight", (5.5, 4.5))
        s_far = wt.spawn(1, "transport", (2.5, 6.5))
        r_far = wt.spawn(1, "knight", (2.5, 5.5))
        self.go(wt, 6, s1=[Order(r_mid, "board", s_mid), Order(r_far, "board", s_far)])
        self.go(wt, 30, s1=[Order(s_mid, "move", point=(9.5, 4.5)),
                            Order(s_far, "move", point=(23.5, 6.5))])
        self.go(wt, 45, s1=[Order(s_mid, "unload", point=(10.5, 4.5)),
                            Order(s_far, "move", point=(23.5, 6.5))])
        self.go(wt, 2, s1=[Order(s_far, "unload", point=(23.5, 5.5))])
        rt = self.check(summarize(wt), wt)
        by_pax = {t["passenger"]: (t["outcome"], t["evidence"][-1]) for t in rt["trips"]}
        self.assertEqual(by_pax[r_mid], ("unknown", "connected_by_shallows"))
        self.assertEqual(by_pax[r_far], ("cross_island", "different_component"))

        # 3) Unloading onto a shallow tile '=' leaves landing unknown and clears anchor.
        shallow_land_rows = list(ROWS)
        shallow_land_rows[4] = "." * 10 + "~" * 10 + "=" + "." * 9
        ws = world(rows=shallow_land_rows)
        s_sh = ws.spawn(1, "transport", (10.5, 4.5))
        r_sh = ws.spawn(1, "knight", (9.5, 4.5))
        self.go(ws, 6, s1=[Order(r_sh, "board", s_sh)])
        self.go(ws, 40, s1=[Order(s_sh, "move", point=(19.5, 4.5))])
        self.go(ws, 2, s1=[Order(s_sh, "unload", point=(20.5, 4.5))])
        self.assertEqual((int(ws.units[r_sh].x), int(ws.units[r_sh].y)), (20, 4))
        # Re-board from shallow tile and unload on west land: origin must be no_origin.
        self.go(ws, 6, s1=[Order(r_sh, "board", s_sh)])
        self.go(ws, 40, s1=[Order(s_sh, "move", point=(10.5, 4.5))])
        self.go(ws, 2, s1=[Order(s_sh, "unload", point=(9.5, 4.5))])
        rs = self.check(summarize(ws), ws)
        first, second = rs["trips"]
        self.assertEqual((first["outcome"], first["evidence"][-1]), ("unknown", "landing_not_on_land"))
        self.assertEqual((second["outcome"], second["evidence"][-1]), ("unknown", "no_origin"))

    def test_legacy_missing_data_returns_unknown_and_preserves_summary(self):
        # Build from a real traced voyage, then strip optional/legacy fields.
        w = world()
        ship = w.spawn(1, "transport", (10.5, 4.5))
        rider = w.spawn(1, "knight", (9.5, 4.5))
        self.go(w, 6, s1=[Order(rider, "board", ship)])
        self.go(w, 40, s1=[Order(ship, "move", point=(19.5, 4.5))])
        self.go(w, 2, s1=[Order(ship, "unload", point=(20.5, 4.5))])

        # 1) Legacy world: plain dict counts without 'removed', no rules/hz attr, missing pos/garrison.
        events = deepcopy(w.events)
        for e in events:
            if e["event"] == "spawn" and e["actor"] == rider:
                e.pop("pos", None)
                e.pop("garrison", None)
            if e["event"] == "unloaded":
                e.pop("pos", None)
        legacy = SimpleNamespace(
            grid=w.grid,
            events=events,
            counts={k: w.counts[k] for k in ("spawn", "boarded", "unloaded", "death")},
            units=w.units,
            players=w.players,
            tick=w.tick,
            trace=True,
        )
        rl = self.check(summarize(legacy))
        self.assertIsNone(rl["hz"])
        self.assertEqual(rl["trips"][0]["outcome"], "unknown")
        self.assertEqual(rl["trips"][0]["origin"], None)
        self.assertEqual(rl["trips"][0]["landing"], None)
        self.assertEqual(rl["trips"][0]["landing_pos"], None)

        # 2) Legacy death event without 'reason' or unrecognized reason -> unknown (not sea loss).
        wd = world()
        doomed = wd.spawn(1, "transport", (10.5, 6.5), hp=20)
        pax = wd.spawn(1, "knight", (9.5, 6.5))
        self.go(wd, 6, s1=[Order(pax, "board", doomed)])
        g1, g2 = wd.spawn(2, "galley", (12.5, 12.5)), wd.spawn(2, "galley", (13.5, 12.5))
        self.go(wd, 60, s1=[Order(doomed, "move", point=(14.5, 10.5))],
                s2=[Order(g1, "attack", doomed), Order(g2, "attack", doomed)])
        self.assertNotIn(doomed, wd.units)
        wd_custom = deepcopy(wd)
        for e in wd.events:
            if e["event"] == "death":
                e.pop("reason", None)
        rd = self.check(summarize(wd))
        self.assertEqual(rd["trips"][0]["outcome"], "unknown")
        self.assertTrue(rd["trips"][0]["evidence"][-1].startswith("death_reason_unknown@"))
        cd = rd["carriers"][str(doomed)]
        self.assertEqual((cd["lost"], cd["removed"], cd["unknown"], cd["sunk"]), (0, 0, 1, None))

        for e in wd_custom.events:
            if e["event"] == "death":
                e["reason"] = "custom_cause"
        rc = self.check(summarize(wd_custom))
        self.assertEqual(rc["trips"][0]["outcome"], "unknown")
        self.assertTrue(rc["trips"][0]["evidence"][-1].startswith("death:custom_cause@"))
        self.assertEqual(rc["seats"]["1"]["lost_at_sea"], 0)

        # 3) Legacy removed event without 'reason' still counts as removed, never sea loss.
        wr = world(victory="conquest", systems={"endgame": {"resign": {"mode": "remove"}}})
        sr = wr.spawn(1, "transport", (10.5, 4.5))
        kr = wr.spawn(1, "knight", (9.5, 4.5))
        wr.spawn(2, "barracks", (25.5, 2.5))
        self.go(wr, 6, s1=[Order(kr, "board", sr)])
        self.go(wr, 2, s1=[Order(sr, "resign")])
        for e in wr.events:
            if e["event"] == "removed":
                e.pop("reason", None)
        rr = self.check(summarize(wr))
        self.assertEqual((rr["seats"]["1"]["lost_at_sea"], rr["seats"]["1"]["removed"]), (0, 1))
        self.assertTrue(rr["trips"][0]["evidence"][-1].startswith("removed@"))

        # 4) Legacy unknown carrier kind (spawn missing kind_name & carrier dead) -> unknown, unbalanced.
        wu = world()
        ghost = wu.spawn(1, "transport", (10.5, 6.5), hp=20)
        p_u = wu.spawn(1, "knight", (9.5, 6.5))
        self.go(wu, 6, s1=[Order(p_u, "board", ghost)])
        g1, g2 = wu.spawn(2, "galley", (12.5, 12.5)), wu.spawn(2, "galley", (13.5, 12.5))
        self.go(wu, 60, s1=[Order(ghost, "move", point=(14.5, 10.5))],
                s2=[Order(g1, "attack", ghost), Order(g2, "attack", ghost)])
        for e in wu.events:
            if e["event"] == "spawn" and e["actor"] == ghost:
                e.pop("kind_name", None)
        ru = summarize(wu)
        self.assertEqual(ru["status"], "ok")
        self.assertFalse(ru["balanced"])
        self.assertEqual(ru["trips"][0]["outcome"], "unknown")
        self.assertIn("carrier_kind_unknown", ru["trips"][0]["evidence"])

    def test_truncation_and_diagnostic_boundaries(self):
        # 1) Truncated 'removed' events caught by _verify.
        w = world(victory="conquest", systems={"endgame": {"resign": {"mode": "remove"}}})
        ship = w.spawn(1, "transport", (10.5, 4.5))
        rider = w.spawn(1, "knight", (9.5, 4.5))
        w.spawn(2, "barracks", (25.5, 2.5))
        self.go(w, 6, s1=[Order(rider, "board", ship)])
        self.go(w, 2, s1=[Order(ship, "resign")])
        rem_total = w.counts["removed"]
        self.assertGreaterEqual(rem_total, 2)
        w_trunc = deepcopy(w)
        w_trunc.events[:] = [e for e in w_trunc.events if e["event"] != "removed"]
        r = summarize(w_trunc)
        self.assertEqual((r["status"], r["reason"]), ("unverifiable", "incomplete_events"))
        self.assertEqual(r["traced_vs_counted"], {"removed": [0, rem_total]})

        # 2) Unordered ticks, negative tick & tick beyond world.tick.
        w_ord = deepcopy(w)
        w_ord.events[-1]["tick"] = w_ord.tick + 1
        self.assertEqual(summarize(w_ord)["reason"], "unordered_events")
        w_rev = deepcopy(w)
        w_rev.events[0]["tick"] = w_rev.tick
        self.assertEqual(summarize(w_rev)["reason"], "unordered_events")
        w_neg = deepcopy(w)
        w_neg.events[0]["tick"] = -1
        self.assertEqual(summarize(w_neg)["reason"], "unordered_events")

        # 3) Unpaired unload (boarded missing from both events and counts) -> unbalanced.
        w_unp = world()
        s = w_unp.spawn(1, "transport", (10.5, 4.5))
        k = w_unp.spawn(1, "knight", (9.5, 4.5))
        self.go(w_unp, 6, s1=[Order(k, "board", s)])
        self.go(w_unp, 40, s1=[Order(s, "move", point=(19.5, 4.5))])
        self.go(w_unp, 2, s1=[Order(s, "unload", point=(20.5, 4.5))])
        w_unp.events[:] = [e for e in w_unp.events if e["event"] != "boarded"]
        w_unp.counts["boarded"] = 0
        ru = summarize(w_unp)
        self.assertEqual(ru["status"], "ok")
        self.assertFalse(ru["balanced"])
        self.assertEqual(len(ru["unpaired"]), 1)
        self.assertEqual(ru["seats"]["1"]["unpaired_unloads"], 1)

        # 4) Missing exit event -> final_state_disagrees, unbalanced even if capacity_used stale.
        w_dis = world()
        s2 = w_dis.spawn(1, "transport", (10.5, 4.5))
        k2 = w_dis.spawn(1, "knight", (9.5, 4.5))
        self.go(w_dis, 6, s1=[Order(k2, "board", s2)])
        del w_dis.units[k2]  # passenger vanished without death/removed event
        rd = summarize(w_dis)
        self.assertEqual(rd["status"], "ok")
        self.assertFalse(rd["balanced"])
        c_dis = rd["carriers"][str(s2)]
        self.assertFalse(c_dis["balanced"])
        self.assertEqual((c_dis["unknown"], c_dis["aboard"]), (1, 0))
        self.assertEqual(rd["trips"][0]["outcome"], "unknown")
        self.assertEqual(rd["trips"][0]["evidence"][-1], "final_state_disagrees")

        # 5) Live ship holding passenger without any boarded event -> unbalanced.
        w_ghost = world()
        s3 = w_ghost.spawn(1, "transport", (10.5, 4.5))
        k3 = w_ghost.spawn(1, "knight", (9.5, 4.5))
        self.go(w_ghost, 6, s1=[Order(k3, "board", s3)])
        w_ghost.events[:] = [e for e in w_ghost.events if e["event"] != "boarded"]
        w_ghost.counts["boarded"] = 0
        rg = summarize(w_ghost)
        self.assertEqual(rg["status"], "ok")
        self.assertFalse(rg["balanced"])
        self.assertFalse(rg["carriers"][str(s3)]["balanced"])

        # 6) Reboarded without unload (middle unload truncated from both events & counts) -> unbalanced.
        w_reb = world()
        s4 = w_reb.spawn(1, "transport", (10.5, 4.5))
        k4 = w_reb.spawn(1, "knight", (9.5, 4.5))
        self.go(w_reb, 6, s1=[Order(k4, "board", s4)])
        self.go(w_reb, 2, s1=[Order(s4, "unload", point=(9.5, 4.5))])
        self.go(w_reb, 6, s1=[Order(k4, "board", s4)])
        w_reb.events[:] = [e for e in w_reb.events if e["event"] != "unloaded"]
        w_reb.counts["unloaded"] = 0
        rr = summarize(w_reb)
        self.assertEqual(rr["status"], "ok")
        self.assertFalse(rr["balanced"])
        c_reb = rr["carriers"][str(s4)]
        self.assertFalse(c_reb["balanced"])
        self.assertEqual((c_reb["boarded"], c_reb["unknown"], c_reb["aboard"]), (2, 1, 1))
        self.assertTrue(any("reboarded@" in t["evidence"][-1] for t in rr["trips"]))

        # 7) Landed from a different carrier than open trip -> unknown + unpaired + unbalanced.
        w_oth = world()
        sa = w_oth.spawn(1, "transport", (10.5, 4.5))
        sb = w_oth.spawn(1, "transport", (10.5, 5.5))
        k5 = w_oth.spawn(1, "knight", (9.5, 4.5))
        self.go(w_oth, 6, s1=[Order(k5, "board", sa)])
        self.go(w_oth, 2, s1=[Order(sa, "unload", point=(9.5, 4.5))])
        for e in w_oth.events:
            if e["event"] == "unloaded" and e["actor"] == k5:
                e["carrier"] = sb
        ro = summarize(w_oth)
        self.assertEqual(ro["status"], "ok")
        self.assertFalse(ro["balanced"])
        self.assertEqual(len(ro["unpaired"]), 1)
        self.assertEqual((ro["carriers"][str(sa)]["unknown"], ro["carriers"][str(sa)]["aboard"]), (1, 0))
        self.assertTrue(any("landed_from_other_carrier@" in t["evidence"][-1] for t in ro["trips"]))

        # 8) Carrier vanished from world.units while passenger still claims inside -> unbalanced.
        w_van = world()
        sv = w_van.spawn(1, "transport", (10.5, 4.5))
        kv = w_van.spawn(1, "knight", (9.5, 4.5))
        self.go(w_van, 6, s1=[Order(kv, "board", sv)])
        del w_van.units[sv]
        rv = summarize(w_van)
        self.assertEqual(rv["status"], "ok")
        self.assertFalse(rv["balanced"])
        self.assertFalse(rv["carriers"][str(sv)]["balanced"])
        self.assertEqual(rv["trips"][0]["outcome"], "unknown")
        self.assertEqual(rv["trips"][0]["evidence"][-1], "final_state_disagrees")

    def test_garrison_exit_anchors_subsequent_island_crossing(self):
        w = world()
        tc = w.spawn(1, "town_center", (6, 4))
        worker = w.spawn(1, "villager", (8.5, 3.5))
        ship = w.spawn(1, "transport", (10.5, 4.5))
        self.go(w, 10, s1=[Order(worker, "board", tc)])
        self.assertEqual(w.units[worker].inside, tc)
        self.go(w, 2, s1=[Order(tc, "unload", point=(7.5, 4.5))])
        self.go(w, 12, s1=[Order(worker, "move", point=(9.5, 4.5))])
        self.go(w, 8, s1=[Order(worker, "board", ship)])
        self.assertEqual(w.units[worker].inside, ship)
        self.go(w, 40, s1=[Order(ship, "move", point=(19.5, 4.5))])
        self.go(w, 2, s1=[Order(ship, "unload", point=(20.5, 4.5))])
        r = self.check(summarize(w), w)
        self.assertEqual(r["excluded"], {"garrison_boarded": 1, "garrison_unloaded": 1})
        self.assertEqual(r["trips"][0]["outcome"], "cross_island")
        self.assertTrue(r["trips"][0]["evidence"][0].startswith("garrison_exit@"))

    def test_abnormal_input_types_refuse_without_raising(self):
        for bad in (None, 42, "world", {}, [], object()):
            r = summarize(bad)
            self.assertEqual((r["status"], r["reason"]), ("unverifiable", "not_a_world"))
            json.dumps(r)

        base = world()
        ship = base.spawn(1, "transport", (10.5, 4.5))
        rider = base.spawn(1, "knight", (9.5, 4.5))
        self.go(base, 6, s1=[Order(rider, "board", ship)])

        def mutated(**overrides):
            w = deepcopy(base)
            for k, v in overrides.items():
                setattr(w, k, v)
            return w

        invalid_cases = [
            ("trace", "yes"),
            ("trace", 1),
            ("trace", None),
            ("tick", True),
            ("tick", -1),
            ("tick", 1.5),
            ("tick", "0"),
            ("hz", True),
            ("hz", 0),
            ("hz", -4),
            ("hz", float("nan")),
            ("hz", float("inf")),
            ("hz", "4"),
            ("grid", None),
            ("grid", SimpleNamespace(rows=["X"], width=1, height=1, contains=lambda p: True)),
            ("grid", SimpleNamespace(rows=[], width=0, height=0, contains=lambda p: False)),
            ("units", []),
            ("units", {"1": base.units[ship]}),
            ("units", {0: base.units[ship]}),
            ("players", []),
            ("players", {"1": base.players[1]}),
            ("rules", SimpleNamespace(types=[])),
            ("counts", []),
            ("counts", {"spawn": True}),
            ("counts", {"spawn": -1}),
            ("counts", {"spawn": "2"}),
            ("events", None),
            ("events", "not-a-list"),
            ("events", {}),
        ]
        for field, val in invalid_cases:
            with self.subTest(field=field, val=val):
                r = summarize(mutated(**{field: val}))
                self.assertEqual((r["status"], r["reason"]), ("unverifiable", "invalid_world"))
                self.assertEqual(r["field"], field)
                json.dumps(r)

        malformed_event_lists = [
            [None],
            ["bad"],
            [{"tick": 0}],
            [{"tick": 0, "event": "spawn", "actor": "bad"}],
            [{"tick": 0, "event": "spawn", "actor": True}],
            [{"tick": 0, "event": "spawn", "actor": 0}],
            [{"tick": 0, "event": "spawn", "actor": 1, "garrison": True}],
            [{"tick": 0, "event": "spawn", "actor": 1, "garrison": -1}],
            [{"tick": 0, "event": "spawn", "actor": 1, "owner": "1"}],
            [{"tick": 0, "event": "spawn", "actor": 1, "kind_name": 123}],
            [{"tick": 0, "event": "spawn", "actor": 1, "pos": "bad"}],
            [{"tick": 0, "event": "spawn", "actor": 1, "pos": [float("nan"), 1.0]}],
            [{"tick": 0, "event": "spawn", "actor": 1, "pos": [True, 1]}],
            [{"tick": 0, "event": "boarded", "actor": 1}],
            [{"tick": 0, "event": "boarded", "actor": 1, "carrier": "ship"}],
            [{"tick": 0, "event": "boarded", "actor": 1, "carrier": 0}],
            [{"tick": 0, "event": "unloaded", "actor": 1, "carrier": 2, "pos": 123}],
            [{"tick": 0, "event": "death", "actor": 1, "reason": 99}],
            [{"tick": 0, "event": "removed", "actor": 1, "reason": ["resigned"]}],
        ]
        for evs in malformed_event_lists:
            with self.subTest(evs=evs):
                w = world()
                w.tick = 1
                w.events = evs
                w.counts = {
                    k: sum(1 for e in evs if isinstance(e, dict) and e.get("event") == k)
                    for k in ("spawn", "boarded", "unloaded", "death", "removed")
                }
                r = summarize(w)
                self.assertEqual((r["status"], r["reason"]), ("unverifiable", "malformed_events"))
                json.dumps(r)


if __name__ == "__main__":
    unittest.main()
