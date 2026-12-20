"""Physical runs must stand on their own. Compare after undoing x reflection."""
import unittest
from sim import Grid, Slot, World, Order
from sim.arena import play as clash, Arena, Army
from sim.match import Match, play


class SymmetryTests(unittest.TestCase):
    def test_settlement_openings_and_production(self):
        for terrain in ("open", "coast"):
            config = Match(
                teams=(1, 1, 2), strategies=("rush", "boom", "balanced"), terrain=terrain, limit_s=165
            )
            a, b = [play(config, seed=21, reverse=flag, trace=True) for flag in (False, True)]
            self.assertEqual(a["players"], b["players"])
            self.assertEqual(a["events"], b["events"])
            width = a["trace"][0]["pos"][0] + b["trace"][0]["pos"][0]
            for left, right in zip(a["trace"], b["trace"]):
                for key in ("pos", "point", "destination", "aim"):
                    p, q = left.pop(key, None), right.pop(key, None)
                    if p is not None or q is not None:
                        self.assertAlmostEqual(p[0] + q[0], width)
                        self.assertAlmostEqual(p[1], q[1])
                self.assertEqual(left, right)

    def test_choke_shore_and_water_profiles(self):
        for cfg in (
            Arena(Army("knight:3"), Army("pikeman:6"), terrain="choke", gap=2, jitter=0.14),
            Arena(Army("fire_ship:3"), Army("galley:4"), jitter=0.12),
            Arena(Army("knight,galley"), Army("pikeman,fire_ship"), terrain="shore"),
        ):
            a, b = [clash(cfg, seed=41, reverse=flag) for flag in (False, True)]
            self.assertEqual(a["players"], b["players"])
            self.assertEqual(a["events"], b["events"])
            self.assertEqual(a["time"], b["time"])

    def test_integer_goal_next_to_obstacles_and_equal_paths(self):
        positions = []
        for sign in (1, -1):
            w = World(Grid.plain(32, 16), [Slot(1, facing=sign)])
            x = lambda a: a if sign == 1 else 32 - a
            k = w.spawn(1, "spearman", (x(4.5), 8.5))
            for y in range(6, 11):
                w.spawn(1, "wall", (x(15.5), y + 0.5))
            w.issue({1: [Order(k, "assault", point=(x(27), 8))]})
            path = []
            for tick in range(145):
                w.step()
                path.append((round(x(w.units[k].x), 6), round(w.units[k].y, 6)))
            self.assertEqual(path[-1], (27.0, 8.0))
            positions.append(path)
        self.assertEqual(*positions)

    def test_walkable_field_does_not_reserve_an_extra_exit(self):
        # A 2x2 farm touches the preferred exit of a 4x4 town center.
        for sign in (1, -1):
            x = lambda t: t if sign == 1 else 28 - t
            w = World(Grid.plain(28, 18), [Slot(1, stock=(100, 0, 0, 0), facing=sign)])
            town = w.spawn(1, "town_center", (x(9), 10))
            w.spawn(1, "farm", (x(6), 9))
            w.advance({1: [Order(town, "train", item="villager")]}, until=30)
            worker, = (u for u in w.units.values() if u.kind == "villager")
            self.assertEqual((x(worker.x), worker.y), (6.5, 9.5))

    def test_invalid_axis(self):
        for v in (True, None, -2, 2, 0.5):
            with self.assertRaises(ValueError):
                Slot(1, facing=v)
