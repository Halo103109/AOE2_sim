"""The opt-in built-in scout must operate on public information only."""
from __future__ import annotations

from types import SimpleNamespace
import unittest

from sim.map import Grid
from sim.maps.__main__ import parser
from sim.maps.cliffs import connect, known
from sim.maps.diagnostics import _contacts, _record_policy, controls
from sim.maps.explore import explore
from sim.maps.projection import Issues
from sim.model import Order
from sim.studio.scenes import _seats


class ContactsTest(unittest.TestCase):
    def test_party_size_does_not_inflate_enemy_count(self):
        view = SimpleNamespace(allies=(1, 2), resources=[1, 2],
                               visible=[SimpleNamespace(owner=i) for i in (2, 3, 2)])
        self.assertEqual(_contacts(view), dict(allied=2, enemies=1, resources=2))

    def test_policy_blocks_are_distinct_from_command_receipts(self):
        policy = SimpleNamespace(blocked=(("train", "knight", "age_required"),),
                                 approximation_counts={"example": 2}, first_approximation={"example": 8})
        row = dict(approximateCalls=0, policyBlocks=0, firstPolicyBlock=None, firstApproximation=None)
        _record_policy(row, policy, 120)
        _record_policy(row, policy, 122)
        self.assertEqual(row["firstApproximation"], dict(tick=120, code="example", rule=8))
        self.assertEqual((row["approximateCalls"], row["policyBlocks"]), (4, 2))
        self.assertEqual(row["firstPolicyBlock"]["reason"], "age_required")


class ScoutTest(unittest.TestCase):
    def setUp(self):
        self.grid = Grid.plain(32, 32)
        self.grid.explored = tuple("1"*32 if y != 20 else "1"*13+"0"*6+"1"*13 for y in range(32))
        self.gov = SimpleNamespace(grid=self.grid, home=(14, 14), book={"worker": "villager"})
        worker = SimpleNamespace(id=4, kind="villager", inside=0, order=Order(4, "idle"), cargo=0)
        self.scout = SimpleNamespace(id=9, kind="scout", inside=0, pos=(14.5, 14.5),
                                     order=Order(9, "guard"), finished=True)
        self.view = SimpleNamespace(own=[worker, self.scout], tick=42, hz=2, allies=(),
                                    visible=[], resources=[], stock=[100, 0, 0, 0])
        self.build = Order(12, "produce", item="villager")
        self.batch = self.build, self.scout.order

    def test_exploration_is_blind_and_may_only_replace_guard(self):
        orders = explore(self.gov, self.view, self.batch)
        self.assertEqual(orders[0], self.build)
        move = orders[1]
        self.assertEqual((move.actor, move.verb), (9, "move"))
        x, y = map(int, move.point)
        self.assertEqual(self.grid.explored[y][x], "0")
        # A depleted tree is not a new wood supply. Prior movement with the
        # same target is preserved without re-issuing the order.
        self.view.resources = [(100, "wood", (10, 10), 0, "land", True)]
        self.scout.order = move
        self.assertEqual(explore(self.gov, self.view, self.batch), (self.build,))
        for verb in ("attack", "assault", "move", "board"):
            batch = self.build, Order(9, verb)
            self.assertEqual(explore(self.gov, self.view, batch), batch)
        self.view.resources = [(100, "wood", (10, 10), 1, "land", True)]
        self.assertEqual(explore(self.gov, self.view, self.batch), self.batch)

    def test_do_not_interrupt_or_scout_in_known_terrain(self):
        for key, value in [("stock", [0, 60, 0, 0]), ("visible", [SimpleNamespace(owner=2)]),
                           ("own", [self.scout])]:
            backup = getattr(self.view, key)
            setattr(self.view, key, value)
            self.assertEqual(explore(self.gov, self.view, self.batch), self.batch)
            setattr(self.view, key, backup)
        self.grid.explored = ("1"*32,)*32
        self.assertEqual(explore(self.gov, self.view, self.batch), self.batch)

    def test_cli_swap_moves_only_control_settings(self):
        seats = [dict(civ="celts", team=None, age=1), dict(civ="ethiopians", team=None, age=1)]
        doc = dict(scenario=dict(slots=seats))
        def options(ids):
            args = parser().parse_args(["play", "a"*64, "--ai", "immortal,builtin", "--swap",
                                        "--wood-scout", ids, "--ack-diagnostic"])
            return controls(doc, args)
        a, b = options("2")["seats"]
        self.assertEqual(a, dict(seats[0], ai="builtin", woodScout=True))
        self.assertEqual(b, dict(seats[1], ai="immortal"))
        for invalid in ("0", "2,2", "3", "no"):
            with self.assertRaises(ValueError):
                options(invalid)
        for first, key in ((dict(ai="builtin", woodScout=1), True),
                           (dict(ai="immortal", woodScout=True), True),
                           (dict(ai="builtin", woodScout=True), False)):
            cfg = dict(mode="match", seats=[first, {}])
            if key:
                cfg.update(mapKey="a"*64)
            with self.assertRaisesRegex(ValueError, "寻林"):
                _seats(cfg, None, None, {})


class CliffTest(unittest.TestCase):
    def test_facet_requires_reciprocal_link(self):
        self.assertTrue(known(dict(id=2178, classId=10, group=1)))
        self.assertFalse(known(dict(id=2178, classId=70, group=1)))
        self.assertFalse(known(dict(id=2178)))
        self.assertFalse(known(dict(id=273)))
        def row(a, b):
            left = dict(pos=[1.5, 1.5], facet=a, ref=1)
            right = dict(pos=[4.5, 1.5], facet=b, ref=2)
            grid = [list(".#..#...") if i == 1 else list("........") for i in range(8)]
            connect([left, right], grid, Issues())
            return "".join(grid[1])
        self.assertEqual(row(16, 17), ".####...")
        self.assertEqual(row(16, 18), ".#..#...")
        self.assertEqual(row(16, 240), ".#..#...")
