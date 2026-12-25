"""What Studio reports about shots, checked against the events and hit points of the same fight."""
from __future__ import annotations

import json
import subprocess
import sys
import unittest

from sim.studio import weapons
from sim.tests.studio_shots import AREA, FIGHTS, RULES, driver, film, judge, units, world
from sim.tests.test_studio_inspection import frozen


def frames(name):
    result = film(name)
    return result, [s["frame"] for s in result["steps"]]


def arrivals(steps):
    return [(s, hit) for s in steps for hit in s["frame"].get("impacts", ())]


class DynamicWeapon(unittest.TestCase):
    def test_research_that_adds_a_projectile_reports_the_weapon_the_engine_fires(self):
        result, views = frames("researched")
        rows = {u["kind"]: u for u in units(FIGHTS["researched"][3])[0]}
        self.assertIsNone(rows["gun"]["weapon"]["missile"])  # the public rules still say: at once
        own = views[0]["defs"]["1"]["gun"]
        self.assertEqual(own["projectile"], 3)
        missile = own["weapon"]["missile"]
        self.assertEqual((missile["mode"], missile["source"]), ("ground", "weapon"))
        launch = next(e for s in result["steps"] for e in s["events"] if e["event"] == "launch")
        self.assertEqual(launch["mode"], missile["mode"])
        self.assertEqual(own["weapon"]["blast"], rows["gun"]["weapon"]["blast"])

    def test_without_the_research_nothing_is_reported_and_no_shot_flies(self):
        _, views = frames("instant")
        self.assertTrue(all("1" not in v["defs"] and not v["flights"] for v in views))

    def test_research_that_removes_the_projectile_is_reported_too(self):
        _, views = frames("disarmed")
        own = views[0]["defs"]["1"]["mortar"]
        self.assertEqual((own["projectile"], own["weapon"]["missile"]), (0, None))
        self.assertFalse(any(v["flights"] for v in views))

    def test_module_default_is_named_as_the_source(self):
        rows = {u["kind"]: u["weapon"]["missile"] for u in units(FIGHTS["default"][3])[0]}
        self.assertEqual((rows["chaser"]["source"], rows["mortar"]["source"]), ("default", "weapon"))

    def test_a_seat_learns_its_own_weapon_only(self):
        battle = driver(world("researched")[0])
        battle._step()
        self.assertIn("weapon", battle.snapshot(1)["defs"]["1"]["gun"])
        self.assertNotIn("1", battle.snapshot(2)["defs"])


class Flights(unittest.TestCase):
    def test_landing_point_is_the_launched_aim_and_not_the_target(self):
        result, views = frames("dud")
        launch = next(e for s in result["steps"] for e in s["events"] if e["event"] == "launch")
        flying = [f for v in views for f in v["flights"]]
        self.assertTrue(flying)
        for item in flying:
            self.assertEqual((item["aim"], item["start"]), (launch["aim"], launch["origin"]))
            self.assertEqual((f"1:{item['source']}", item["kind"]), (result["attacker"], "wild"))
        target = next(u for u in views[1]["units"] if u.get("aimPoint"))["aimPoint"]
        self.assertGreater(abs(target[0]-launch["aim"][0]) + abs(target[1]-launch["aim"][1]), 1)
        (_, hit), = arrivals(result["steps"])
        self.assertEqual(hit["point"], launch["aim"])

    def test_chasing_backing_off_and_out_of_reach_fire_nothing(self):
        for name, action in (("pursuit", "pursue"), ("retreat", "back_off"), ("fixed", "attack")):
            with self.subTest(name):
                result, views = frames(name)
                for step in result["steps"]:
                    me = next(u for u in step["frame"]["units"] if "1:"+u["id"] == result["attacker"])
                    self.assertEqual((me["action"], step["fires"]), (action, False))
                    self.assertIn("aimPoint", me)
                    self.assertFalse(step["frame"]["flights"] or step["frame"].get("impacts"))
                    self.assertFalse(step["lost"])

    def test_shots_are_for_the_referee_only(self):
        for name in ("dud", "legacy", "melee"):
            battle = driver(world(name)[0])
            for _ in range(5):
                battle._step()
                for seat in (1, 2):
                    self.assertFalse({"flights", "impacts", "arrivals"} & set(battle.snapshot(seat)))


class Explosions(unittest.TestCase):
    # name: result, exploded, number of units that lost hit points
    CASES = {"dud": ("miss", False, 0), "empty": ("miss", True, 0), "stray": ("indirect", True, 1),
             "researched": ("hit", True, 1), "instant": ("hit", True, 1), "default": ("hit", True, 1),
             "legacy": ("hit", True, 2), "legacy_dud": ("miss", False, 0), "melee": ("hit", True, 2)}

    def test_exploded_agrees_with_lost_hit_points(self):
        for name, (outcome, exploded, victims) in self.CASES.items():
            with self.subTest(name):
                result, _ = frames(name)
                (step, hit), = arrivals(result["steps"])
                self.assertEqual((hit["result"], hit["exploded"], hit["radius"]), (outcome, exploded, AREA["radius"]))
                self.assertEqual(len(step["lost"]), victims)
                self.assertEqual("1:"+hit["source"], result["attacker"])
                self.assertEqual(sum(bool(s["lost"]) for s in result["steps"]), bool(victims))

    def test_recording_changes_nothing_in_the_world(self):
        for name in FIGHTS:
            with self.subTest(name):
                (w, *_), (control, *_) = world(name), world(name)
                battle = driver(w)
                for _ in range(FIGHTS[name][-1]):
                    battle._step()
                    battle.snapshot()
                    for k in control.players:
                        control.observe(k)
                    control.issue({k: () for k in control.players})
                    control.step()
                    self.assertNotIn("splash", vars(w.battlefield))
                    self.assertEqual(w.checksum(), control.checksum())
                    self.assertEqual(w.events, control.events)
                self.assertEqual(frozen(w), frozen(control))

    def test_a_failing_step_leaves_no_listener(self):
        w = world("dud")[0]
        with self.assertRaises(RuntimeError), weapons.explosions(w):
            raise RuntimeError
        self.assertNotIn("splash", vars(w.battlefield))

    def test_worlds_without_area_weapons_keep_their_impacts(self):
        from sim import Grid, Order, Slot, World
        for settings in (None, {"projectiles": {}}, {"battlefield": {}}):
            w = World(Grid.plain(30, 20), [Slot(1), Slot(2)], hz=4, rules=RULES, systems=settings)
            me, foe = w.spawn(1, "mortar", (6, 10)), w.spawn(2, "dummy", (10, 10))
            w._refresh()
            w.issue({1: [Order(me, "attack", w.contact_id(1, foe))]})
            battle, seen = driver(w), []
            for _ in range(8):
                battle._step()
                seen += battle.snapshot().get("impacts", [])
            self.assertEqual([(h["result"], h["radius"]) for h in seen],
                             [("hit", 0)] if settings and "projectiles" in settings else [])
            self.assertFalse(any("exploded" in h for h in seen))

    def test_frames_are_json(self):
        for name in FIGHTS:
            for view in frames(name)[1]:
                json.dumps(view, allow_nan=False)


class Rectangle(unittest.TestCase):
    def test_a_point_beside_the_long_wall_is_inside_the_minimum_range(self):
        # The reviewed case: 6 x 2 at (10, 10), minimum 2, cursor held at (13.1, 10).
        near, legal, over = judge([["fort", 10, 10, 3.1, 0], ["fort", 10, 10, 5, 0], ["fort", 10, 10, 0, 2.5]])
        self.assertAlmostEqual(near["gap"], .1)
        self.assertEqual((near["fires"], legal["fires"], over["fires"]), (False, True, False))

    def test_command_line_judges_rows(self):
        out = subprocess.run([sys.executable, "-B", "-m", "sim.tests.studio_shots", "--aims"], check=True,
                             input='[["fort",10,10,0,3]]', capture_output=True, text=True, timeout=60).stdout
        verdict, = json.loads(out)
        self.assertAlmostEqual(verdict["gap"], 2)
        self.assertTrue(verdict["fires"])


if __name__ == "__main__":
    unittest.main()
