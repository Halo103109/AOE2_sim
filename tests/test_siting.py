"""Construction policy tests. Referee state only creates or checks the fixtures."""
from copy import deepcopy
from dataclasses import replace
import unittest

from sim import Grid, Rules, Slot, World
from sim.match import openings
from sim.model import Contact
from sim.run import run
from sim.settlement import Decisions, Governor


def village(*, blocked=False, **settings):
    rules = Rules.load()
    w = World(Grid.plain(40, 32), [Slot(2, stock={"wood": 25}), Slot(9)], rules=rules, hz=2)
    w.spawn(2, "villager", (9.25, 13.5))
    if blocked:
        w.spawn(9, "stable", (14.5, 14.5))
    book = dict(openings(), siting=settings)
    return w, Governor(w.grid.rows, rules, book, "balanced", (13, 14), [(20, 20)], 100)


def risk_case(rules, kind, avoid, worker_x=6.5):
    """Two workers, one wood node, no alternative resource or garrison disclosure."""
    grid = Grid.plain(48, 32)
    w = World(grid, [Slot(2), Slot(9)], rules=rules, hz=2)
    w.spawn(2, "lumber_camp", (5, 14))
    w.spawn(2, "mill", (16, 18))
    for y in (13.5, 14.5):
        w.spawn(2, "villager", (worker_x, y))
    w.resource("wood", (11.5, 14.5), 500)
    if kind:
        w.spawn(9, kind, (19, 14))
    book = dict(openings(), siting=dict(avoid_fire=True, avoid_harvest_fire=avoid))
    bot = Governor(grid.rows, rules, book, "balanced", (7, 14), [(19, 14)], 100)
    if bool(kind) != bool(w.observe(2).visible) or not w.observe(2).resources:
        raise ValueError("fixture requires a known site and visible fort")
    p = run(w, {2: bot}, interval=3, until=90)["players"]["2"]
    return (p["totals"].get("delivered", [0]*4)[1], p["lost"].get("villager", 0)), w


class SitingTests(unittest.TestCase):
    def test_hidden_world_changes_success_but_not_what_the_builder_knows(self):
        w, bot = village(blocked=True, retry_s=45)
        clear, other = village(retry_s=45)
        view = w.observe(2)
        self.assertEqual(clear.observe(2), view)
        actions = bot(view)
        self.assertEqual(actions, other(clear.observe(2)))
        self.assertEqual(actions, bot(view))
        self.assertEqual(w.issue({2: actions})[0][2], "occupied")
        self.assertFalse(clear.issue({2: actions})[0][2])
        clear.advance(until=3)
        other(clear.observe(2))
        self.assertFalse(other.placements[2])

    def test_retry_has_bounded_lifetime_and_replays_with_controller(self):
        w, bot = village(blocked=True, retry_s=45)
        order, = bot(w.observe(2))
        w.advance({2: [order]}, until=3)
        saved, policy = deepcopy((w, bot))
        self.assertEqual(saved.checksum(), w.checksum())
        self.assertEqual(saved.observe(2), w.observe(2))
        alternate, = bot(w.observe(2))
        self.assertNotEqual(order.point, alternate.point)
        self.assertEqual(policy(saved.observe(2)), [alternate])
        for world, controller in ((w, bot), (saved, policy)):
            world.advance({2: [alternate]}, until=6)
            world.advance({2: controller(world.observe(2))}, until=12)
        self.assertEqual(w.checksum(), saved.checksum())
        self.assertEqual(bot.placements, policy.placements)
        self.assertIsNot(bot.placements, policy.placements)
        w, bot = village(blocked=True, retry_s=45)
        start = bot(w.observe(2))
        w.advance({2: start}, until=45)
        self.assertEqual(start, bot(w.observe(2)))

    def test_remember_buildings_but_release_stale_mobile_cells(self):
        w, bot = village(remember_structures=True, mobile_memory_s=30)
        view = replace(w.observe(2), tick=100)
        house = Contact(1, 9, "house", (13, 14), 100, 0, True)
        unit = Contact(2, 9, "crossbowman", (13.1, 14.1), 30, 45, True)
        initial, = bot(view)
        self.assertNotEqual(initial.point, bot(replace(view, memory=(house,)))[0].point)
        self.assertNotEqual(initial.point, bot(replace(view, memory=(unit,)))[0].point)
        stale = replace(unit, tick=view.tick-31*view.hz)
        self.assertEqual(initial, bot(replace(view, memory=(stale,)))[0])

    def test_avoid_remembered_fixed_fire_and_optional_gathering(self):
        w, bot = village(avoid_fire=True)
        w.resource("wood", (11.5, 14.5), 500)
        original = w.observe(2)
        castle = Contact(3, 9, "castle", (20, 14), 4000, 0, True)
        view = replace(original, memory=(castle,))
        plan = Decisions(bot, view)
        self.assertTrue(plan.exposed((11.5, 14.5)))
        self.assertFalse(plan.exposed((8, 14)))
        self.assertTrue(plan.exposed((8, 14), 4))
        self.assertTrue(plan.nodes["land", "wood"])
        self.assertFalse(Decisions(bot, replace(view, allies=(2, 9))).exposed((13, 14)))
        self.assertFalse(Decisions(bot, original).exposed((13, 14)))
        for order in bot(view):
            if order.verb == "build":
                self.assertFalse(plan.exposed(order.point, w.rules.types[order.item].footprint))
        _, cautious = village(avoid_fire=True, avoid_harvest_fire=True)
        self.assertFalse(Decisions(cautious, view).nodes["land", "wood"])

    def test_invalid_settings(self):
        for options in (dict(avoid_fire="yes"), dict(retry_s=-1),
                        dict(mobile_memory_s=True), dict(ignored=True)):
            self.assertRaises(ValueError, village, **options)

    def test_guard_can_save_workers_but_also_idle_them_at_an_empty_town_center(self):
        rules = Rules.load()
        for kind, expected in ((None, [(40, 0), (40, 0)]),
                               ("town_center", [(40, 0), (0, 0)]),
                               ("castle", [(20, 2), (0, 0)])):
            with self.subTest(kind=kind):
                trials = [risk_case(rules, kind, avoid) for avoid in (False, True)]
                self.assertEqual([v for v, _ in trials], expected)
                self.assertTrue(all(not w.counts["rejected"] for _, w in trials))
