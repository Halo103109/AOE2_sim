"""Exercise PER with a movable source, through a real World with no governor."""
from unittest import TestCase

from sim import Grid, Order, Slot, World
from sim.economy import audit
from sim.match import openings
from sim.per import Seat
from sim.per.host_probe import probe
from sim.per.host_controller import HostController
from sim.tests.test_host_vm import script


class HerdScriptTests(TestCase):
    def fixture(self, code, *, approximate=False):
        grid = Grid.plain(42, 24)
        w = World(grid, [Slot(1), Slot(2)], hz=2, systems={
            "harvest": {}, "livestock": {"speed": 1, "capture_radius": 3}})
        seat = Seat(1, grid.rows, {1: (5, 7), 2: (34, 12)})
        w.spawn(1, "town_center", (5, 7))
        worker = w.spawn(1, "villager", (8.5, 8.5))
        w.spawn(2, "town_center", (34, 12))
        w.resource("food", (8.5, 7.5), 100, source="herd")
        w.resource("food", (33.5, 9.5), 100, source="herd")
        w.resource("food", (8.5, 9.5), 50, source="berry")
        self.addCleanup(audit, w)
        return w, HostController(script(code), seat, rules=w.rules, allow_approximate=approximate), worker

    def test_capture_search_move_and_stop(self):
        w, ai, _ = self.fixture("""
          (defrule (true) =>
            (up-full-reset-search) (up-find-local c: class-livestock c: 10)
            (up-get-search-state 51) (up-get-fact unit-type-count sheep 55))
          (defrule (up-set-target-object 1 c: 0) =>
            (up-get-object-data 20 60) (up-get-object-data 19 61)
            (up-get-object-data 16 62) (up-get-object-data 0 63)
            (set-goal 71 11) (set-goal 72 8)
            (up-target-point 71 action-move -1 -1))""")
        self.assertEqual(ai(w.observe(1)), ())
        self.assertEqual((ai.goals[51], ai.goals[55]), (0, 0))
        w.step()
        orders = ai(w.observe(1))
        self.assertEqual((ai.goals[51], ai.goals[55]), (1, 1))
        self.assertEqual((ai.goals[60], ai.goals[61], ai.goals[62]), (1, 2, 100))
        handle = ai.goals[63]
        self.assertEqual(orders, (Order(-1, "move", point=(11, 8)),))
        w.step({1: orders})
        self.assertEqual(ai(w.observe(1)), ())
        self.assertEqual(ai.goals[63], handle)
        self.assertGreater(w.observe(1).resources[0][2][0], 8.5)
        self.assertFalse(ai.assisted)

    def test_source_to_inventory_preserves_identity_and_quantity(self):
        w, ai, worker = self.fixture("""
          (defrule (true) =>
            (up-full-reset-search) (up-find-local c: class-livestock c: 10)
            (up-get-search-state 51))
          (defrule (up-set-target-object 1 c: 0) =>
            (up-get-object-data 0 60) (up-full-reset-search)
            (up-find-local c: villager c: 1)
            (up-filter-status c: status-ready c: list-active)
            (up-find-resource c: class-livestock c: 1)
            (up-target-objects 0 action-default -1 -1) (disable-self))
          (defrule (true) =>
            (up-full-reset-search) (up-filter-status c: status-gather c: list-active)
            (up-find-resource c: class-livestock c: 10) (up-get-search-state 71))
          (defrule (up-set-target-object 2 c: 0) =>
            (up-get-object-data 0 61) (up-get-object-data 19 62))""")
        w.step()
        stock = w.observe(1).stock[0]
        orders = ai(w.observe(1))
        self.assertEqual(orders, (Order(worker, "gather", -1),))
        self.assertEqual(ai.goals[73], 0)
        w.step({1: orders})
        self.assertFalse(ai(w.observe(1)))
        self.assertEqual((ai.goals[51], ai.goals[73], ai.goals[62]), (0, 1, 5))
        self.assertEqual(ai.goals[60], ai.goals[61])
        self.assertEqual(w.issue({1: [Order(-1, "move", point=(7, 9))]})[0][2], "unavailable")
        for _ in range(160):
            w.step()
        self.assertGreater(w.observe(1).stock[0], stock)
        self.assertEqual(w.counts["livestock_preparation"], 1)
        self.assertLess(w.observe(1).resources[0][3], 100)

    def test_probe_separates_animal_moves_from_direct_gathering(self):
        book = openings()
        book["systems"] = {"harvest": {}, "livestock": {"speed": 1, "capture_radius": 4}}
        book["site_sources"] = ["herd"] + [None]*(len(book["sites"])-1)
        result = probe(script("""
          (defrule (true) =>
            (up-full-reset-search) (up-find-local c: sheep c: 10)
            (set-goal 51 12) (set-goal 52 35) (up-target-point 51 action-move -1 -1)
            (up-full-reset-search) (up-find-local c: villager c: 1)
            (up-filter-status c: status-ready c: list-active)
            (up-find-resource c: class-livestock c: 10)
            (up-target-objects 0 action-default -1 -1) (disable-self))"""),
                       seed=11, book=book, seconds=50)
        self.assertTrue(result["ok"], result.get("error"))
        self.assertEqual(result["livestock_orders"], {"move": 1})
        self.assertEqual(result["livestock_prepared"], 1)
        self.assertEqual(result["accepted"], {"move": 1, "gather": 1})
        self.assertEqual(result["harvest_drawn_by_source"], {"herd": result["accounts"]["collected"][0]})

    def test_tasks_count_measures_target_work_not_worker_order(self):
        w, ai, worker = self.fixture("""
          (defrule (true) => (up-full-reset-search) (up-find-local c: villager c: 1)
            (up-set-target-object 1 c: 0)
            (up-get-object-data object-data-tasks-count 60)
            (up-get-object-data object-data-action 61)
            (up-get-object-data object-data-order 62)
            (up-get-object-data object-data-target-id 63))
          (defrule (up-set-target-by-id g: 63) =>
            (up-get-object-data object-data-tasks-count 64))""")
        w.step()
        w.step({1: [Order(worker, "gather", -1)]})
        ai(w.observe(1))
        self.assertEqual((ai.goals[60], ai.goals[61], ai.goals[62], ai.goals[64]), (0, 613, 713, 1))
        other = w.spawn(1, "villager", (9.5, 7.5))
        w.step({1: [Order(other, "gather", -1)]})
        ai(w.observe(1))
        self.assertEqual(ai.goals[64], 2)

    def test_path_uses_land_and_does_not_disclose_other_herds(self):
        w, ai, _ = self.fixture("""
          (defrule (true) => (up-full-reset-search)
            (up-find-local c: sheep c: 8) (up-get-search-state 51))
          (defrule (up-set-target-object 1 c: 0) =>
            (set-goal 63 12) (set-goal 64 8)
            (up-get-path-distance 63 1 65))""", approximate=True)
        w.step()
        ai(w.observe(1))
        self.assertEqual(ai.goals[51], 1)
        self.assertTrue(0 < ai.goals[65] < 65535)
        self.assertIn("point:public-path", ai.state.approximations)
