"""Ship manifest and island crossings, replayed from real traced Worlds."""
import json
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
            w.step()

    def check(self, report):
        self.assertEqual(json.loads(json.dumps(report)), report)
        self.assertEqual(report["status"], "ok")
        self.assertTrue(report["balanced"], report["carriers"])
        # Manifest conservation: every transport boarding ends in exactly one outcome.
        boarded = sum(m["boarded"] for m in report["carriers"].values())
        self.assertEqual(len(report["trips"]), boarded)
        self.assertEqual(sum(s[o] for s in report["seats"].values() for o in OUTCOMES), boarded)
        for m in report["carriers"].values():
            self.assertEqual(m["boarded"], m["unloaded"] + m["lost"] + m["aboard"])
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
        r = self.check(summarize(w))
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

    def test_coastal_landing_on_same_land_is_not_a_crossing(self):
        w = world()
        ship = w.spawn(1, "transport", (4.5, 8.5))
        rider = w.spawn(1, "knight", (4.5, 7.5))
        self.go(w, 6, s1=[Order(rider, "board", ship)])
        self.go(w, 12, s1=[Order(ship, "move", point=(8.5, 8.5))])
        self.go(w, 2, s1=[Order(ship, "unload", point=(8.5, 7.5))])
        self.assertIsNone(w.units[rider].inside or None)
        r = self.check(summarize(w))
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
        r = self.check(summarize(w))
        seat = r["seats"]["1"]
        self.assertEqual((seat["lost_at_sea"], seat["aboard_at_end"]), (2, 1))
        self.assertIsNotNone(r["carriers"][str(doomed)]["sunk"])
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
        r = self.check(summarize(w))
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
        r = self.check(summarize(w))
        self.assertEqual(list(r["seats"]), ["3", "7", "42"])
        self.assertEqual(r["seats"]["3"]["cross_island"], 2)
        self.assertEqual(sorted(r["seats"]["3"]["passengers"]), sorted(riders))
        self.assertEqual(r["seats"]["42"]["same_island"], 1)
        self.assertEqual(sum(r["seats"]["7"][o] for o in OUTCOMES), 0)
        self.assertEqual({t["carrier"] for t in r["trips"] if t["seat"] == 3}, {ship})

    def test_missing_evidence_is_unknown_not_a_crossing(self):
        rows = list(ROWS)
        rows[3] = "." * 9 + "=" + rows[3][10:]
        w = world(rows=rows)
        ship = w.spawn(1, "transport", (10.5, 4.0))
        wader = w.spawn(1, "knight", (9.5, 3.5))   # born on shallows: no land component
        rider = w.spawn(1, "knight", (9.5, 4.5))
        self.go(w, 6, s1=[Order(wader, "board", ship), Order(rider, "board", ship)])
        self.go(w, 40, s1=[Order(ship, "move", point=(19.5, 4.0))])
        self.go(w, 2, s1=[Order(ship, "unload", point=(20.5, 4.0))])
        r = self.check(summarize(w))
        why = {t["passenger"]: (t["outcome"], t["evidence"][-1]) for t in r["trips"]}
        self.assertEqual(why[wader], ("unknown", "no_origin"))
        self.assertEqual(why[rider], ("unknown", "shallows_present"))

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


if __name__ == "__main__":
    unittest.main()
