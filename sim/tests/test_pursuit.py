"""Reproduce a moving target whose last known firing boundary used to drift forever."""
from math import ceil, dist
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.arena import Arena, Army, play
from sim.combat import separation


def lane(*, sea=False, hz=4, windup=0.4, speed=None, way="away", reverse=False, gap=0.75,
         target_first=False, terrain=None, target_x=20.5):
    data = Rules.load().export()
    hunter, bait = ("galley", "transport") if sea else ("knight", "skirmisher")
    data["types"][hunter]["windup"] = windup
    if speed is not None:
        data["types"][bait]["speed"] = speed
    rules = Rules.from_dict(data)
    a, b = rules.types[hunter], rules.types[bait]
    facing = -1 if reverse else 1
    grid = terrain or Grid.plain(128, 100, water_y=0 if sea else None)
    world = World(grid, [Slot(1, facing=facing), Slot(2, facing=-facing)],
                  rules=rules, hz=hz, limit_s=32)
    x = grid.width - target_x if reverse else target_x
    y = 8.5
    if target_first:
        target = world.spawn(2, bait, (x, y))
    actor = world.spawn(1, hunter, (x - facing * (a.radius + b.radius + a.reach + gap), y))
    if not target_first:
        target = world.spawn(2, bait, (x, y))
    intents = {1: [Order(actor, "attack", world.observe(1).visible[0].id)]}
    if way != "hold":
        dx, dy = (60, 60) if way == "diagonal" else (95, 0)
        intents[2] = [Order(target, "move", point=(x + facing*dx, y+dy))]
    if any(why for _, _, why in world.issue(intents)):
        raise ValueError("lane setup rejected")
    return world, world.units[actor], world.units[target]


class PursuitTests(unittest.TestCase):
    def test_seeded_case_with_assault_and_explicit_attack_in_both_directions(self):
        for tactic in ("charge", "focus"):
            cfg = Arena(Army("knight", tactic), Army("skirmisher", "focus"),
                        distance=4.125, jitter=.125, limit_s=16, hz=4, interval=2)
            a, b = [play(cfg, seed=835001, reverse=sign, trace=True) for sign in (False, True)]
            self.assertEqual(a["players"], b["players"])
            self.assertEqual(a["events"], b["events"])
            self.assertEqual(a["winners"], [1])
            fires = [e["tick"] for e in a["trace"]
                     if e["event"] == "fire" and e["actor"] == a["trace"][0]["actor"]]
            self.assertEqual(fires, [15, 23, 31])

    def test_open_lanes_reach_on_closing_speed_then_pay_the_entire_windup(self):
        for sea in (False, True):
            for hz in (2, 4, 16):
                for windup in (0, .4, 1.15):
                    with self.subTest(sea=sea, hz=hz, windup=windup):
                        w, a, b = lane(sea=sea, hz=hz, windup=windup)
                        sa, sb = w.spec(a), w.spec(b)
                        first = ceil(.75 * hz/(sa.speed-sb.speed) - 1e-8) + 1
                        release = first + w.ticks(windup)
                        for tick in range(1, release+1):
                            before = separation(a, b, sa, sb)
                            self.assertEqual(before <= sa.reach+1e-8, tick >= first)
                            origin = a.pos
                            w.step()
                            self.assertLessEqual(dist(origin, a.pos), sa.speed/hz + 1e-7)
                            self.assertEqual(a.shot_no, int(tick == release))
                        self.assertEqual(a.pos, origin)

    def test_sideways_motion_does_not_strand_the_unit_beyond_reach(self):
        for sea in (False, True):
            snapshots = []
            for reverse in (False, True):
                w, a, b = lane(sea=sea, way="diagonal", reverse=reverse)
                w.advance(until=4)
                self.assertTrue(a.shot_no)
                snapshots.append((w.grid.width-a.x if reverse else a.x, a.y, a.ready, b.hp))
            self.assertEqual(*snapshots)

    def test_equal_or_slower_pursuer_does_not_get_extra_range_or_speed(self):
        for speed in (1.35, 1.55):
            w, a, _ = lane(speed=speed)
            w.advance(until=10)
            self.assertFalse(a.shot_no)
        w, a, _ = lane(speed=1.75, gap=-0.03, windup=2)
        w.step()
        self.assertTrue(a.windup)
        w.advance(until=5)
        self.assertFalse(a.windup)
        self.assertFalse(a.shot_no)

    def test_same_observation_same_move_despite_simultaneous_stop(self):
        for target_first in (True, False):
            w, a, b = lane(gap=.25, target_first=target_first)
            w.step()
            alone = w.fork()
            alone.issue({2: [Order(b.id, "idle")]})
            self.assertEqual(w.observe(1), alone.observe(1))
            origin = a.pos
            w.step()
            alone.step()
            self.assertNotEqual(b.pos, alone.units[b.id].pos)
            self.assertEqual(a.pos, alone.units[a.id].pos)
            self.assertEqual(a.path_goal, alone.units[a.id].path_goal)
            self.assertAlmostEqual(dist(origin, a.pos), w.spec(a).speed/w.hz)

    def test_lost_target_uses_actual_last_sighting_not_the_prediction(self):
        w = World(Grid.plain(128, 94), [Slot(1), Slot(2)], hz=4)
        a = w.units[w.spawn(1, "knight", (6, 8))]
        scout = w.spawn(1, "villager", (20, 10))
        b = w.units[w.spawn(2, "skirmisher", (21, 8))]
        w.step({1: [Order(a.id, "attack", w.observe(1).visible[0].id)],
                2: [Order(b.id, "move", point=(115, 8))]})
        last_seen = b.pos
        w.step()
        w.kill(w.units[scout], 0)
        self.assertFalse(w.observe(1).visible)
        self.assertEqual(w.observe(1).memory[0].pos, last_seen)
        self.assertEqual(a.last_target, last_seen)
        self.assertNotEqual(a.path_goal[:2], last_seen)
        other = w.fork()
        other.issue({2: [Order(b.id, "move", point=(110, 80))]})
        for state in (w, other):
            state.step()
            self.assertFalse(state.units[a.id].focus)
            self.assertEqual(state.units[a.id].path_goal[:2], last_seen)
        self.assertNotEqual(b.pos, other.units[b.id].pos)
        self.assertEqual(w.observe(1), other.observe(1))

    def test_blocked_projection_and_static_corner_do_not_trigger_a_follow_step(self):
        shore = Grid(["."*17 + "~"*24] * 18)
        w, a, b = lane(way="hold", terrain=shore, target_x=16.66, gap=.25)
        w.step({2: [Order(b.id, "move", point=(16.9, 8.5))]})
        w.step()
        self.assertEqual(a.path_goal[:2], b.pos)
        self.assertAlmostEqual(separation(a, b, w.spec(a), w.spec(b)), w.spec(a).reach)
        # Near a square corner, a legal attack need not be in reach of the
        # inscribed circle. A stationary building must not induce a chase.
        w = World(Grid.plain(32, 32), [Slot(1), Slot(2)], hz=4)
        actor = w.spawn(1, "knight", (7.5, 7.5))
        w.spawn(2, "town_center", (10, 10))
        w.advance({1: [Order(actor, "attack", w.observe(1).visible[0].id)]}, until=2)
        self.assertEqual(w.units[actor].pos, (7.5, 7.5))
        self.assertEqual(w.units[actor].shot_no, 1)

    def test_guard_stays_stationary_during_windup(self):
        w, a, b = lane(gap=-0.1)
        origin = a.pos
        w.advance({1: [Order(a.id, "guard")]}, until=2)
        self.assertEqual(a.pos, origin)
        self.assertFalse(a.shot_no)
