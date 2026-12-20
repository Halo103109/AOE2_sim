"""A shot fired at t may include only movement after t in its miss distance."""
from math import dist
import unittest

from sim import Order, Rules, Slot, World
from sim.map import Grid


class FlightTests(unittest.TestCase):
    def launch(self, *, hz=4, speed=16, point=(25.0, 10.5), start=6.0):
        data = Rules.load().export()
        data["types"]["galley"].update(projectile=speed, accuracy=1)
        data["types"]["transport"].update(speed=1.45, radius=.5)
        w = World(Grid.plain(32, 24, water_y=0), [Slot(3), Slot(7)],
                  rules=Rules.from_dict(data), hz=hz)
        a = w.spawn(3, "galley", (3.0, 10.5))
        b = w.spawn(7, "transport", (start, 10.5))
        intents = {3: [Order(a, "attack", w.observe(3).visible[0].id)]}
        if point:
            intents[7] = [Order(b, "move", point=point)]
        w.step(intents)
        w.issue({3: [Order(a, "idle")]})
        fire, = (e for e in w.events if e["event"] == "fire")
        self.assertEqual(fire["aim"], w.units[b].pos)
        self.assertEqual(fire["impact"], w.tick + fire["flight_ticks"])
        return w, a, b, fire

    def test_only_movement_since_release_counts(self):
        for hz in (4, 10, 20):
            for point in ((25.0, 10.5), (6.0, 21.5), (1.0, 10.5), None):
                with self.subTest(hz=hz, point=point):
                    w, _, b, fire = self.launch(hz=hz, point=point)
                    shot, = w.shots
                    self.assertEqual(shot.aim, fire["aim"])
                    self.assertEqual(shot.due, fire["impact"])
                    w.advance(until=shot.due/hz)
                    shift = dist(shot.aim, w.units[b].pos)
                    self.assertAlmostEqual(shift, (1.45 if point else 0) * fire["flight_ticks"]/hz)
                    self.assertLess(shift, shot.radius)
                    self.assertEqual(w.units[b].hp, 100 - shot.damage)
                    self.assertEqual(w.events[-1]["tick"], shot.due)

    def test_two_ticks_can_miss_or_hit_if_target_stops(self):
        w, _, b, fire = self.launch(speed=7)
        self.assertEqual(fire["flight_ticks"], 2)
        stop = w.fork()
        w.advance(until=.75)
        self.assertEqual(w.events[-1]["event"], "miss")
        self.assertAlmostEqual(dist(w.units[b].pos, fire["aim"]), .725)
        stop.advance({7: [Order(b, "idle")]}, until=.75)
        self.assertEqual(stop.events[-1]["event"], "damage")
        self.assertEqual(w.events[-1]["tick"], stop.events[-1]["tick"])

    def test_instant_shot_is_not_delayed(self):
        w, _, b, fire = self.launch(speed=0)
        self.assertFalse(w.shots)
        self.assertEqual(fire["flight_ticks"], 0)
        damage, = (e for e in w.events if e["event"] == "damage")
        self.assertEqual(damage["tick"], fire["tick"])
        self.assertLess(w.units[b].hp, 100)

    def test_fire_eligibility_is_decided_before_both_players_move(self):
        # The target is just inside the firing envelope at the start,
        # and has left it by the time movement resolves.
        w, a, b, fire = self.launch(start=8.9)
        self.assertGreater(w.units[b].x - w.units[a].x, 5 + .45 + .5)
        self.assertEqual(fire["tick"], 1)
        self.assertEqual(fire["aim"], w.units[b].pos)
