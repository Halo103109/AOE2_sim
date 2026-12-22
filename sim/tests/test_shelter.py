"""Retention never bypasses payment, population, ownership, or a blocked exit."""
from copy import deepcopy
from unittest import TestCase

from sim import Grid, Order, Slot, World
from sim.economy import audit
from sim.shelter import Shelter


class ShelterTests(TestCase):
    def setUp(self):
        cfg = {"shelter": {"training_capacity": {"barracks": 1}}, "construction": {}}
        self.w = w = World(Grid.plain(42, 30), [Slot(1, stock=(900, 800, 700, 600)), Slot(2)],
                           hz=1, limit_s=200, systems=cfg)
        self.s, self.p = w.systems.shelter, w.players[1]
        self.tc = w.spawn(1, "town_center", (9, 10))
        self.enemy = w.spawn(2, "town_center", (33, 22))
        self.b = w.spawn(1, "barracks", (20.5, 14.5))
        self.addCleanup(audit, w)
        self.addCleanup(self.s.audit, w)

    def issue(self, *orders):
        self.assertEqual([r for _, _, r in self.w.issue({1: orders})], [""] * len(orders))

    def board(self):
        w = self.w
        v = w.spawn(1, "villager", (11.5, 10.5))
        site = w.resource("wood", (13.5, 12.5), 50)
        w.observe(1)
        self.issue(Order(v, "gather", w.resource_handle(1, site)))
        self.issue(Order(v, "board", self.tc))
        self.issue(Order(v, "board", self.tc))
        w.step()
        self.assertEqual(w.units[v].inside, self.tc)
        return v, site

    def test_production_only_capacity_never_grants_a_board_right(self):
        w, b = self.w, self.b
        self.issue(Order(b, "hold_inside", 1), Order(b, "train", item="militia"))
        w.advance(until=21)
        first, = self.s.recruits
        self.assertEqual((w.units[first].inside, w.units[b].capacity_used), (b, 1))
        self.assertEqual((self.p.pop, self.p.reserved), (1, 0))
        self.issue(Order(b, "train", item="militia"))
        balance = tuple(self.p.stock)
        w.advance(until=46)
        self.assertEqual((w.units[b].queue[0].ticks, self.p.pop, self.p.reserved), (0, 1, 1))
        self.issue(Order(b, "hold_inside", -1))
        w.step()
        self.assertEqual((self.p.pop, self.p.reserved), (2, 0))
        self.assertEqual(tuple(self.p.stock), balance)
        self.assertEqual(w.units[b].capacity_used, 0)
        self.assertFalse(self.s.recruits)
        self.assertEqual(w.issue({1: [Order(first, "board", b)]})[0][-1], "cannot_board")
        self.assertEqual(w.produced[1, "militia"], 2)

    def test_minus_one_releases_only_recruits_zero_resumes_known_task(self):
        w, tc = self.w, self.tc
        v, site = self.board()
        self.issue(Order(tc, "hold_inside", 1), Order(tc, "train", item="villager"))
        self.issue(Order(tc, "rally", point=(17, 9)))
        w.advance(until=26)
        trainee, = self.s.recruits
        self.assertEqual(w.units[trainee].order.verb, "idle")
        self.assertEqual(w.units[tc].capacity_used, 2)
        self.issue(Order(tc, "hold_inside", -1))
        w.step()
        self.assertEqual((w.units[trainee].inside, w.units[trainee].order.point), (0, (17, 9)))
        self.assertEqual(w.units[v].inside, tc)
        self.issue(Order(tc, "hold_inside", 0))
        w.step()
        self.assertEqual((w.units[v].inside, w.units[v].order), (0, Order(v, "gather", site)))
        self.assertEqual(w.units[tc].capacity_used, 0)
        self.assertFalse(self.s.tasks or self.s.modes or self.s.returning)
        self.assertEqual(w.counts["resumed"], 1)
        w.advance(until=105)
        self.assertGreater(self.p.totals["delivered"][1], 0)

    def test_hold_is_independent_of_exit_space_and_release_retries(self):
        w, tc = self.w, self.tc
        for cell in w.grid.around(w.units[tc].pos, 3.75, "land"):
            w.spawn(1, "villager", cell)
        for x in (5, 8, 11, 14, 17, 20, 23, 26, 29, 32):
            w.spawn(1, "house", (x, 25))
        self.issue(Order(tc, "hold_inside", 1), Order(tc, "train", item="villager"))
        w.advance(until=25)
        trainee, = self.s.recruits
        self.issue(Order(tc, "hold_inside", 0))
        w.step()
        self.assertEqual(self.s.returning, {trainee: tc})
        fork = deepcopy(w)
        self.issue(Order(tc, "hold_inside", 1))
        blocker = next(u.id for u in w.units.values() if u.kind == "villager" and not u.inside)
        for game in (w, fork):
            game.kill(game.units[blocker], 0)
            game.step()
            audit(game)
        self.assertEqual(w.units[trainee].inside, tc)
        self.assertEqual(fork.units[trainee].inside, 0)
        self.assertFalse(fork.systems.shelter.returning)

    def test_return_work_ignores_unrelated_manual_unload_and_destroyed_host(self):
        w, tc = self.w, self.tc
        v, _ = self.board()
        self.issue(Order(tc, "unload", v))
        self.assertEqual(w.units[v].order.verb, "idle")
        self.assertFalse(self.s.tasks)
        self.issue(Order(tc, "hold_inside", 1), Order(tc, "train", item="villager"))
        w.advance(until=26)
        recruit, = self.s.recruits
        self.issue(Order(tc, "return_work"))
        w.kill(w.units[tc], 0)
        self.assertFalse(self.s.recruits or self.s.modes or self.s.returning)
        self.assertFalse(w.units[recruit].inside)

    def test_death_of_passenger_releases_exactly_one_place(self):
        v, _ = self.board()
        self.w.kill(self.w.units[v], 0)
        self.assertFalse(self.s.tasks)
        self.assertEqual(self.w.units[self.tc].capacity_used, 0)

    def test_reject_invalid_settings_duplicate_modes_and_foreign_actor(self):
        w, tc = self.w, self.tc
        for table in ({"town_center": 1}, {"villager": 1}, {"bogus": 1},
                      {"barracks": True}, {"barracks": 0}):
            with self.assertRaises(ValueError):
                Shelter({"training_capacity": table}).bind(w)
        reasons = w.issue({1: [Order(tc, "hold_inside", 1), Order(tc, "hold_inside", 0),
                               Order(self.enemy, "hold_inside", 1), Order(self.b, "hold_inside", 15)]})
        self.assertEqual([r for _, _, r in reasons],
                         ["conflict", "conflict", "unavailable", "invalid_shelter_order"])
        self.assertFalse(self.s.modes)
        with self.assertRaises(ValueError):
            w.spawn(1, "militia", w.units[self.b].pos, _producer=w.units[self.b])
