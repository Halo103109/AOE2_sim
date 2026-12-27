"""Public harvest handles, search filters and DUC worker orders at more than one tick."""
from dataclasses import replace
from unittest import TestCase

from sim import Grid, Order, Slot, World
from sim.economy import audit
from sim.match import Match, openings
from sim.per import Seat
from sim.per.host_controller import HostController
from sim.per.host_probe import probe
from sim.per.language import ScriptError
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
                self.assertEqual(ai.state.memory["point"], (825, 975))

    def test_worker_task_names_protect_builders_from_a_gather_selection(self):
        w, ai, _, busy = self.fixture("""
        (defrule (true) =>
          (up-full-reset-search) (up-find-local c: villager c: 8)
          (up-remove-objects 1 object-data-language-id c:== 5122)
          (up-remove-objects 1 object-data-language-id c:== 5496)
          (up-get-search-state 41)
          (up-filter-status c: status-resource c: list-active)
          (up-find-resource c: gold c: 1)
          (up-target-objects 0 action-default -1 -1))""")
        w.resource("food", (9.5, 9.5), 120, source="herd")
        w.resource("gold", (11.5, 9.5), 200)
        shepherd = w.spawn(1, "villager", (10.5, 8.5))
        free = w.spawn(1, "villager", (11.5, 8.5))
        site = w.spawn(1, "house", (13, 7), foundation=True, hp=1)
        w.step({1: [Order(busy, "finish", site), Order(shepherd, "gather", -1)]})
        orders = ai(w.observe(1))
        self.assertEqual(orders, (Order(free, "gather", -2),))
        self.assertEqual(ai.goals[41], 1)
        w.step({1: orders})
        self.assertEqual(w.units[busy].order.verb, "finish")
        self.assertEqual(w.units[shepherd].order.target, -1)

    def test_boundary_margin_uses_same_units_as_point(self):
        w, ai, _, _ = self.fixture("""
          (defrule (true) =>
            (set-goal 51 0) (set-goal 52 3000)
            (up-bound-precise-point 51 1 c: 500)
            (set-goal 53 -30) (set-goal 54 30)
            (up-bound-precise-point 53 0 c: 5))""")
        ai(w.observe(1))
        self.assertEqual([ai.goals[i] for i in (51, 52, 53, 54)], [500, 2199, 5, 21])
        self.assertFalse(ai.state.approximations)

    def test_virtual_negative_margin_cannot_move_outside_map(self):
        w, ai, _, _ = self.fixture("""
          (defrule (true) =>
            (set-goal 51 -2000) (set-goal 52 3300)
            (up-bound-precise-point 51 1 c: -500)
            (up-full-reset-search) (up-find-local c: villager c: 1)
            (set-strategic-number sn-target-point-adjustment 6)
            (up-target-point 51 action-move -1 -1))""")
        ai.allow_approximate = True
        self.assertEqual(ai(w.observe(1)), ())
        self.assertEqual([ai.goals[51], ai.goals[52]], [-500, 3199])
        self.assertIn("point:expanded-bounds", ai.state.approximations)
        self.assertEqual(ai.blocked[0][2], "no_eligible_direct_order")

    def test_unchecked_search_is_strict_only_if_both_scales_agree(self):
        for low, high, expected in ((-1, 40, 1), (40, -1, 0), (-1, 2, 0)):
            with self.subTest(low=low, high=high):
                w, ai, *_ = self.fixture(f"""
                    (defrule (true) =>
                      (set-goal 61 5) (set-goal 62 5)
                      (up-set-precise-target-point 61)
                      (up-filter-status c: 3 c: 0)
                      (up-filter-distance c: {low} c: {high})
                      (up-find-resource c: gold c: 8)
                      (up-get-search-state 71))""")
                w.resource("gold", (11.5, 8.5), 180)
                w.step()
                ai(w.observe(1))
                self.assertEqual(ai.goals[73], expected)
                self.assertFalse(ai.state.approximations)
                self.assertEqual(ai.state.counters["point/equal-distance-filter"], 1)

    def test_both_coordinate_domains_are_consumed_in_their_native_units(self):
        # The unchecked setter can carry a regular position for resource
        # search, or hundredths for object-data-to-precise. A tile read in this
        # scan is exact. The same numbers from the script still need the switch.
        for source, known in (("(up-get-point 12 61)", True), ("(set-goal 61 10) (set-goal 62 7)", False)):
            for loose in (False, True):
                with self.subTest(source=source, loose=loose):
                    w, ai, tc, worker = self.fixture(f"""
                        (defrule (true) =>
                          (up-full-reset-search)
                          (up-find-local c: villager c: 1)
                          (up-set-target-object 1 c: 0)
                          {source}
                          (up-set-precise-target-point 61)
                          (up-filter-status c: 3 c: 0)
                          (up-filter-distance c: -1 c: 3)
                          (up-find-resource c: gold c: 8)
                          (up-get-search-state 71)
                          (set-goal 61 1050) (set-goal 62 850)
                          (up-set-precise-target-point 61)
                          (up-get-object-data 80 74)
                          (set-goal 61 14) (set-goal 62 10)
                          (up-set-target-point 61)
                          (up-get-object-data 46 75))""")
                    ai.allow_approximate = loose
                    w.resource("gold", (11.5, 8.5), 180)
                    w.step()
                    if not known and not loose:
                        with self.assertRaisesRegex(ScriptError, "point:unchecked-search-center"):
                            ai(w.observe(1))
                        continue
                    ai(w.observe(1))
                    self.assertEqual((ai.goals[73], ai.goals[74], ai.goals[75]), (1, 100, 19))
                    self.assertEqual(ai.state.approximations,
                                     set() if known else {"point:unchecked-search-center"})
                    self.assertNotIn("unchecked_point", ai.state.memory)

    def test_default_action_farms_the_building_and_reports_its_worker(self):
        body = """
        (defrule (true) =>
          (up-full-reset-search)
          (set-strategic-number sn-focus-player-number my-player-number)
          (up-find-remote c: farm c: 10) (up-set-target-object 2 c: 0)
          (up-get-object-data 0 20) (up-get-object-data 32 21)
          (up-find-local c: villager c: 10) (up-set-target-object 1 c: 0)
          (up-get-object-data 23 22) (up-get-object-data 7 23)
          (up-get-object-target-data 1 24)
          (up-remove-objects 2 32 c:> 0)
          (up-get-search-state 40))
        (defrule (goal 42 1) => (up-target-objects 0 action-default -1 -1))
        """
        w, ai, _, worker = self.fixture(body)
        field = w.spawn(1, "farm", (9, 5))
        other = w.spawn(1, "villager", (11.5, 7.5))
        supply = next(u.resource_id for u in w.observe(1).own if u.id == field)
        self.assertNotEqual(w.units[field].resource_id, supply)
        first = ai(w.observe(1))
        self.assertEqual(first, (Order(worker, "gather", supply),))
        self.assertEqual((ai.goals[21], ai.goals[42]), (0, 1))
        self.assertEqual(w.issue({1: first}), ((1, worker, ""),))
        w.step()
        self.assertFalse(ai(w.observe(1)))
        self.assertEqual((ai.goals[21], ai.goals[42]), (1, 0))
        self.assertEqual(ai.goals[20], ai.goals[22])
        self.assertEqual((ai.goals[23], ai.goals[24]), (ai.catalog.classes[50], 50))
        self.assertEqual(w.units[other].order.verb, "idle")
        w.advance(until=90)
        self.assertGreater(w.observe(1).stock[0], 0)
        self.assertTrue(w.players[1].totals["delivered"][0])

    def test_existing_field_claim_and_spent_site_block_reassignment(self):
        body = """
        (defrule (true) =>
          (up-full-reset-search)
          (set-strategic-number sn-focus-player-number my-player-number)
          (up-find-local c: villager c: 1)
          (up-find-remote c: farm c: 10)
          (up-target-objects 0 action-default -1 -1))
        """
        w, ai, _, worker = self.fixture(body)
        field = w.spawn(1, "farm", (9, 5))
        supply = next(u.resource_id for u in w.observe(1).own if u.id == field)
        other = w.spawn(1, "villager", (11.5, 7.5))
        w.step({1: [Order(other, "gather", supply)]})
        self.assertFalse(ai(w.observe(1)))
        self.assertEqual(w.units[worker].order.verb, "idle")
        w.step({1: [Order(other, "idle")]})
        view = w.observe(1)
        spent = replace(view, resources=tuple((i, k, p, 0, m, t) for i, k, p, _, m, t in view.resources))
        self.assertFalse(ai(spent))
        self.assertFalse(ai.state.approximations)
        w.step()
        self.assertEqual(ai(w.observe(1)), (Order(worker, "gather", supply),))

    def test_default_action_keeps_hostile_fields_hostile(self):
        w, ai, _, worker = self.fixture("""
        (defrule (true) => (up-full-reset-search)
          (set-strategic-number sn-focus-player-number 2)
          (up-find-local c: villager c: 1)
          (up-find-remote c: farm c: 10)
          (up-target-objects 0 action-default -1 -1))
        """)
        w.spawn(2, "farm", (9, 5))
        orders = ai(w.observe(1))
        self.assertFalse(any(o.verb == "gather" for o in orders))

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
