"""Public harvest handles, search filters and DUC worker orders at more than one tick."""
from dataclasses import replace
from unittest import TestCase

from sim import Grid, Order, Slot, World
from sim.economy import audit
from sim.match import Match, openings
from sim.per import Seat
from sim.per.host_controller import HostController
from sim.per.host_probe import probe
from sim.tests.test_host_vm import script


class ResourceTests(TestCase):
    def fixture(self, body, *, worker=(10.5, 7.5), helper=False):
        grid = Grid.plain(40, 27)
        w = World(grid, [Slot(1), Slot(2)], hz=2,
                  systems={"harvest": {"farm_sources": {"farm": "farm"}}, "construction": {}})
        seat = Seat(1, grid.rows, {1: (5, 7), 2: (33, 20)})
        tc = w.spawn(1, "town_center", (5, 7))
        w.spawn(2, "town_center", (33, 20))
        v = w.spawn(1, "villager", worker)
        self.addCleanup(audit, w)
        ai = HostController(script(body), seat, rules=w.rules, auto_gather=helper)
        return w, ai, tc, v

    def test_targets_are_live_after_zero_and_memory_does_not_reveal_fog(self):
        w, ai, tc, v = self.fixture("""
        (defrule (true) => (up-full-reset-search)
          (up-filter-status c: status-resource c: list-active)
          (up-find-resource c: gold c: 10)
          (up-get-search-state 51))
        (defrule (up-set-target-object 2 c: 0) => (up-get-object-data 0 60))""")
        site = w.resource("gold", (8.5, 8.5), 300, source="gold_vein")
        w.resource("gold", (33.5, 13.5), 300, source="gold_vein")
        v0 = w.observe(1)
        self.assertFalse(ai(v0))
        self.assertEqual(ai.goals[53], 1)
        gold = ai.goals[60]
        w.step()
        self.assertFalse(ai(w.observe(1)))
        self.assertEqual((ai.goals[53], ai.goals[60]), (1, gold))
        self.assertEqual(dict(w.observe(1).harvest_sources), {w.resource_handle(1, site): "gold_vein"})
        # Simulate hiding the deposit while keeping the immutable last sight.
        seen = w.observe(1)
        ai(replace(seen, tick=seen.tick+1))
        self.assertEqual(ai.goals[53], 0)
        w.step()
        w.step()
        ai(w.observe(1))
        self.assertEqual((ai.goals[53], ai.goals[60]), (1, gold))

    def test_filter_status_is_not_a_range_and_harvest_kinds_are_distinct(self):
        w, ai, _, worker = self.fixture("""
        (defrule (true) =>
          (up-full-reset-search)
          (up-filter-status c: status-ready c: list-active)
          (up-find-resource c: class-livestock c: 30)
          (up-get-search-state 51)
          (up-full-reset-search)
          (up-filter-status c: status-resource c: list-active)
          (up-find-resource c: class-berry-bush c: 30)
          (up-get-search-state 61)
          (up-full-reset-search)
          (up-filter-status c: status-resource c: list-inactive)
          (up-find-resource c: gold c: 30)
          (up-get-search-state 71))
        (defrule (true) =>
          (up-full-reset-search)
          (up-find-resource c: wood c: 10)
          (up-get-search-state 81)
          (up-get-fact gaia-type-count food 90)
          (up-get-fact gaia-type-count class-livestock 91)
          (up-get-fact gaia-type-count class-berry-bush 92))""")
        for key, source, x in (("food", "herd", 8.5), ("food", "berry", 9.5),
                               ("gold", "gold_vein", 10.5), ("wood", "forest", 11.5)):
            w.resource(key, (x, 8.5), 300, source=source)
        w.step()
        self.assertFalse(ai(w.observe(1)))
        self.assertEqual([ai.goals[i] for i in (53, 63, 73, 83, 90, 91, 92)], [1, 1, 0, 1, 2, 1, 1])

    def test_direct_move_precision_uses_sn_but_never_rescales_search_center(self):
        for mode, x, y, pair in ((0, 14, 11, (14, 11)), (5, 14, 11, (14.5, 11.5)),
                                (6, 1425, 1135, (14.25, 11.35))):
            with self.subTest(mode=mode):
                w, ai, _, v = self.fixture(f"""
                (defrule (true) =>
                  (up-full-reset-search)
                  (up-find-local c: villager c: 1)
                  (set-goal 60 825) (set-goal 61 975)
                  (up-set-precise-target-point 60)
                  (set-goal 62 {x}) (set-goal 63 {y})
                  (set-strategic-number sn-target-point-adjustment {mode})
                  (up-target-point 62 action-move -1 -1))""")
                self.assertEqual(ai(w.observe(1)), (Order(v, "move", point=pair),))
                self.assertEqual(ai.state.memory["point"], (8.25, 9.75))

    def test_only_a_real_field_counts_as_a_farm(self):
        w, ai, _, worker = self.fixture("""
        (defrule (true) =>
          (up-get-fact unit-type-count villager-farmer 101)
          (up-get-fact unit-type-count villager-forager 102)
          (up-get-fact unit-type-count villager-food 103)
          (up-get-fact gaia-type-count food 104))""")
        w.spawn(1, "farm", (9, 5))
        w.resource("food", (9.5, 6.5), 120, source="berry")
        w.step()
        sources = {s: i for i, s in w.observe(1).harvest_sources}
        for site, wanted in (("berry", (0, 1)), ("farm", (1, 0))):
            receipts = w.issue({1: [Order(worker, "gather", sources[site])]})
            self.assertFalse(receipts[0][-1])
            w.step()
            self.assertFalse(ai(w.observe(1)))
            self.assertEqual((ai.goals[101], ai.goals[102]), wanted)
            self.assertEqual((ai.goals[103], ai.goals[104]), (1, 1))

    def test_helper_never_erases_script_work_on_the_next_tick(self):
        w, ai, _, worker = self.fixture("""
        (defrule (true) =>
          (set-strategic-number sn-food-gatherer-percentage 0)
          (up-full-reset-search)
          (up-find-local c: villager c: 1)
          (up-filter-status c: status-resource c: list-active)
          (up-find-resource c: food c: 1)
          (up-target-objects 0 action-default -1 -1) (disable-self))""", helper=True)
        w.resource("food", (11.5, 7.5), 120, source="berry")
        before = w.observe(1).stock
        for i in range(140):
            orders = ai(w.observe(1))
            if not i:
                self.assertEqual(orders, (Order(worker, "gather", -1),))
            else:
                self.assertFalse(orders)
            self.assertFalse(ai.assisted)
            w.step({1: orders})
        self.assertGreater(w.observe(1).stock[0], before[0])

    def test_scenario_book_is_shared_by_world_and_seat(self):
        cfg = Match(cap=100, limit_s=10)
        b = openings()
        b["systems"] = {"harvest": {}, "construction": {}}
        b["site_sources"] = ["herd"] + [None]*(len(b["sites"])-1)
        test = script("""(defrule (up-gaia-type-count c: class-livestock == 1)
                       => (train villager) (disable-self))""")
        a, default = (probe(test, config=cfg, seconds=1, book=book) for book in (b, None))
        self.assertTrue(a["ok"], a.get("error"))
        self.assertEqual(a["accepted"], {"train/villager": 1})
        self.assertFalse(default["accepted"])
        self.assertNotEqual(a["opening_digest"], default["opening_digest"])
        self.assertIn("harvest", a["services"])
        self.assertEqual(a["accounts"]["spent"], (50, 0, 0, 0))
        self.assertEqual(a["deliveries"], 0)
        self.assertEqual(sum(a["worker_observations"].values()), 9)
