"""Controlled animals are seats' resource handles, not extra military units."""
from math import dist
from unittest import TestCase

from sim import Grid, Order, Slot, World
from sim.economy import audit
from sim.match import Match, openings, setup
from sim.model import LivestockView
from sim.session import Session


CONFIG = dict(capture_radius=3, speed=1)


class LivestockTests(TestCase):
    def world(self, *, hz=2):
        w = World(Grid.plain(48, 30), [Slot(1), Slot(2)], hz=hz,
                  systems={"harvest": {}, "livestock": CONFIG})
        self.addCleanup(audit, w)
        return w

    def test_explicit_settings_and_nonblocking_sites_only(self):
        for config in ({}, {"speed": 0, "capture_radius": 1}, dict(CONFIG, foo=True),
                       dict(CONFIG, source="forest"), dict(CONFIG, speed=float("nan"))):
            with self.subTest(config=config), self.assertRaises(ValueError):
                World(Grid.plain(18, 18), [Slot(1)], systems={"harvest": {}, "livestock": config})
        with self.assertRaises(ValueError):
            World(Grid.plain(18, 18), [Slot(1)], systems={"livestock": CONFIG})
        w = self.world()
        before = w.checksum()
        with self.assertRaises(ValueError):
            w.resource("food", (5.5, 5.5), 100, source="herd", blocks=True)
        self.assertEqual(w.checksum(), before)
        self.assertEqual(w.livestock.animals, {})

    def test_same_supply_and_observation_optional(self):
        book = openings()
        book["systems"] = {"harvest": {}}
        book["site_sources"] = ["herd"] + [None]*(len(book["sites"])-1)
        ref, _ = setup(Match(), book=book, seed=11)
        book["systems"]["livestock"] = CONFIG
        w, _ = setup(Match(), book=book, seed=11)
        self.assertNotIsInstance(ref.observe(1), LivestockView)
        self.assertEqual(ref.nodes, w.nodes)
        for player in (1, 2):
            v = w.observe(player)
            self.assertIsInstance(v, LivestockView)
            self.assertEqual(v.resources, ref.observe(player).resources)
            self.assertEqual(v.livestock, ((-1, player, True, None),))
            self.assertEqual(v.pop, ref.observe(player).pop)
        # Two seats can issue distinct commands to their own first site.
        destinations = {p: w.observe(p).own[-1].pos for p in (1, 2)}
        self.assertEqual(w.issue({p: [Order(-1, "move", point=destinations[p])] for p in (2, 1)}),
                         ((1, -1, ""), (2, -1, "")))
        for player in (1, 2):
            self.assertEqual(w.observe(player).livestock[0][-1], destinations[player])

    def test_seat_addressing_in_session_and_reconstruction(self):
        book = openings()
        book["systems"] = {"harvest": {}, "livestock": CONFIG}
        book["site_sources"] = ["herd"] + [None]*(len(book["sites"])-1)
        game = Session.match(Match(), seed=11, manual=(1, 2), book=book)
        before = game.checksum
        for order in (Order(-2, "idle"), Order(-1, "train", item="villager"), Order(-1, "retire")):
            with self.assertRaises(ValueError):
                game.step({1: [order], 2: []})
            self.assertEqual(game.checksum, before)
        game.step({1: [Order(-1, "move", point=(8, 19))], 2: [Order(-1, "idle")]})
        loaded = Session.loads(game.dumps())
        self.assertEqual(loaded.checksum, game.checksum)
        self.assertEqual(loaded.observe(1), game.observe(1))
        for side in (1, 2):
            self.assertEqual(loaded.receipts(side)[0].actor, -1)
            self.assertTrue(loaded.receipts(side)[0].accepted)

    def test_capture_contest_stale_orders_and_privacy(self):
        w = self.world()
        unit = w.spawn(1, "villager", (9.5, 6.5))
        w.spawn(2, "villager", (11.5, 6.5))
        site = w.resource("food", (10.5, 6.5), 120, source="herd")
        w.resource("food", (44.5, 18.5), 80, source="herd")
        w.step()
        self.assertEqual(w.observe(1).livestock, ((-1, 0, True, None),))
        self.assertEqual(w.issue({1: [Order(-1, "move", point=(9, 10))]})[0][2], "unavailable")
        w.step({1: [Order(unit, "move", point=(2, 6))]})
        self.assertEqual(w.observe(1).livestock[0][1], 2)
        move = Order(-1, "move", point=(21, 8))
        self.assertEqual(w.issue({1: [move], 2: [move]}), ((1, -1, "unavailable"), (2, -1, "")))
        self.assertEqual(w.observe(2).livestock[0][-1], move.point)
        self.assertIsNone(w.observe(1).livestock[0][-1])
        self.assertEqual(w.issue({2: [Order(-1, "attack", 1)]})[0][2], "invalid_livestock_order")
        self.assertEqual(w.issue({2: [Order(-1, "move", point=(-1, 0))]})[0][2], "invalid_destination")
        self.assertEqual(w.issue({2: [Order(-1, "idle"), move]})[0][2], "conflict")
        self.assertEqual(w.issue({2: [Order(-2, "idle")]})[0][2], "unavailable")
        before = w.nodes[site].pos
        w.step()
        self.assertAlmostEqual(dist(before, w.nodes[site].pos), .5)
        branch = w.fork()
        w.step({2: [Order(-1, "idle")]})
        branch.step()
        self.assertNotEqual(w.nodes[site].pos, branch.nodes[site].pos)
        self.assertEqual(w.observe(2).livestock[0][-1], None)
        for _ in range(40):
            branch.step()
        self.assertEqual(branch.observe(1).livestock, ())
        self.assertEqual(branch.observe(2).livestock, ((-1, 2, True, None),))
        self.assertNotEqual(branch.observe(1).resources[0][2], branch.nodes[site].pos)
        self.assertEqual(branch.nodes[site].pos, move.point)
        audit(branch)

    def test_does_not_follow_an_unseen_herd(self):
        w = self.world()
        worker = w.spawn(1, "villager", (6.5, 7.5))
        w.spawn(2, "villager", (10.5, 7.5))
        site = w.resource("food", (9.5, 7.5), 100, source="herd")
        w.step()
        self.assertEqual(w.observe(1).livestock[0][1], 2)
        w.step({2: [Order(-1, "move", point=(29.5, 7.5))]})
        for _ in range(38):
            w.step()
        last = w.observe(1).resources[0][2]
        self.assertNotEqual(w.nodes[site].pos, last)
        w.step({1: [Order(worker, "gather", -1)]})
        for _ in range(35):
            w.step()
        self.assertLessEqual(w.units[worker].x, last[0]+1)
        self.assertEqual(w.units[worker].order.verb, "idle")
        self.assertEqual(w.nodes[site].amount, 100)

    def test_goes_around_a_building_and_transfers_before_continuing(self):
        w = self.world()
        w.spawn(1, "villager", (7.5, 8.5))
        w.spawn(1, "house", (11, 8))
        w.spawn(2, "villager", (16.5, 8.5))
        uid = w.resource("food", (8.5, 8.5), 120, source="herd")
        w.step()
        w.issue({1: [Order(-1, "move", point=(22.5, 8.5))]})
        twin = w.snapshot()
        for _ in range(50):
            w.step()
            twin.step()
            self.assertTrue(w.grid.allows(w.nodes[uid].pos, "land"))
        self.assertEqual(w.checksum(), twin.checksum())
        self.assertEqual(w.livestock.animals[uid].keeper, 2)
        self.assertIsNone(w.livestock.animals[uid].destination)
        self.assertLess(w.nodes[uid].pos[0], 16.5)
        self.assertEqual(w.issue({1: [Order(-1, "idle")]})[0][2], "unavailable")
        self.assertEqual(w.issue({2: [Order(-1, "idle")]})[0][2], "")
