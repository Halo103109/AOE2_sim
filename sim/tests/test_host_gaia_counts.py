"""Neutral predicates over two equal seat views, including hidden-map negatives."""
from dataclasses import replace
from unittest import TestCase

from sim import Grid, Slot, World
from sim.match import openings
from sim.per import Seat, host_snapshot
from sim.per.host_controller import HostController
from sim.per.host_restart import machine_digest
from sim.per.language import ScriptError
from sim.tests.test_host_vm import script


class GaiaTests(TestCase):
    def world(self, *, hidden=False, rows=None):
        grid = Grid(rows) if rows else Grid.plain(40, 28)
        w = World(grid, [Slot(1), Slot(2)], hz=2, systems={"harvest": {"farm_sources": {"farm": "farm"}}})
        w.spawn(1, "town_center", (5, 7))
        w.spawn(2, "town_center", (33, 20))
        if hidden:
            w.resource("gold", (30.5, 18.5), 300, source="gold_vein")
            w.resource("wood", (37.5, 20.5), 75, source="forest")
        for kind, source, x in (("food", "berry", 8), ("gold", "gold_vein", 9),
                                ("gold", "gold_vein", 10), ("wood", "forest", 11)):
            w.resource(kind, (x+.5, 7.5), 200, source=source)
        return w

    @staticmethod
    def host(world, program, *, flag=True, approximate=False, owner=1):
        starts = {1: (5, 7), 2: (33, 20)}
        if world.grid.width < 40:
            starts = {1: (4, 4), 2: (6, 6)}
        seat = Seat(owner, world.grid.rows, starts)
        book = openings()
        if flag is not None:
            book = dict(book, script_gaia_counts=flag)
        return HostController(script(program), seat, rules=world.rules, book=book, allow_approximate=approximate)

    def test_visible_lower_bound_for_all_six_comparisons(self):
        w = self.world(hidden=True)
        checks = ("66 > 1", "gold-mine >= 2", "class-gold-mine != 1", "915 >= 1",
                  "class-berry-bush >= 1", "66 < 2", "66 <= 1", "66 == 1")
        program = "".join(f"(defrule (cc-players-unit-type-count gaia {expr}) => (set-goal {i} 1))"
                          for i, expr in enumerate(checks, 1))
        ai = self.host(w, program)
        self.assertEqual(ai(w.observe(1)), ())
        self.assertEqual(ai.goals, {i: 1 for i in range(1, 6)})
        self.assertEqual(ai.state.counters["gaia/lower-bound"], len(checks))
        self.assertFalse(ai.approximation_counts)
        # A goal or strategic number can supply the threshold. Its value
        # must not be cached with the node count.
        c = self.host(w, """
          (defrule (true) => (set-goal 12 2) (set-strategic-number 310 1))
          (defrule (cc-players-unit-type-count 0 66 g:>= 12) => (set-goal 12 1))
          (defrule (cc-players-unit-type-count 0 66 g:> 12)
                   (cc-players-unit-type-count 0 66 s:> 310) => (set-goal 22 1))
        """)
        c(w.observe(1))
        self.assertEqual((c.goals[12], c.goals[22]), (1, 1))

    def test_certified_upper_bound_and_ambiguous_interior(self):
        w = self.world(hidden=True)
        tests = ("< 11", "<= 10", "!= 11", "> 10", ">= 11", "== 11")
        p = "".join(f"(defrule (cc-players-unit-type-count 0 66 {expr}) => (set-goal {i} 1))"
                    for i, expr in enumerate(tests, 1))
        ai = self.host(w, p)
        self.assertEqual(ai.gaia_limits, ())
        with self.assertRaisesRegex(ScriptError, "count:gaia-incomplete"):
            ai(w.observe(1))
        original = host_snapshot.named_content(ai)
        ai.gaia_limits = ((66, 10),)
        self.assertNotEqual(original, host_snapshot.named_content(ai))
        ai(w.observe(1))
        self.assertEqual(ai.goals, {1: 1, 2: 1, 3: 1})
        self.assertEqual(ai.state.counters["gaia/upper-bound"], len(tests))
        for expr in ("== 5", "!= 5", "< 4", "> 2", ">= 10", "<= 2"):
            c = self.host(w, f"(defrule (cc-players-unit-type-count 0 66 {expr}) => (do-nothing))")
            c.gaia_limits = ai.gaia_limits
            held = machine_digest(c)
            with self.assertRaisesRegex(ScriptError, "count:gaia-incomplete"):
                c(w.observe(1))
            self.assertEqual(machine_digest(c), held)

    def test_converged_bounds_and_inconsistent_opening_rejection(self):
        w = self.world()
        p = "(defrule (cc-players-unit-type-count 0 66 == 2) => (set-goal 1 2))"
        ai = self.host(w, p)
        ai.gaia_limits = ((66, 2),)
        ai(w.observe(1))
        self.assertEqual(ai.goals[1], 2)
        self.assertEqual(ai.state.counters["gaia/exact"], 1)
        for approximate in (False, True):
            c = self.host(w, p, approximate=approximate)
            c.gaia_limits = ((66, 1),)
            with self.assertRaisesRegex(ScriptError, "exceeds opening bound"):
                c(w.observe(1))

    def test_same_view_hidden_prefix_different_totals_no_leak(self):
        a, b = self.world(), self.world(hidden=True)
        self.assertNotEqual(a.checksum(), b.checksum())
        self.assertEqual(a.observe(1), b.observe(1))
        self.assertNotEqual(a.observe(2), b.observe(2))
        program = """
          (defrule (cc-players-unit-type-count 0 66 >= 2) => (set-goal 1 41))
          (defrule (cc-players-unit-type-count 0 66 == 2) => (set-goal 2 42))
          (defrule (cc-players-unit-type-count 0 66 < 3) => (set-goal 3 43))
          (defrule (cc-players-unit-type-count 0 66 != 2) => (set-goal 4 44))
        """
        before = a.checksum()
        strict = self.host(a, program)
        held = machine_digest(strict)
        with self.assertRaisesRegex(ScriptError, "count:gaia-incomplete"):
            strict(a.observe(1))
        self.assertEqual((a.checksum(), machine_digest(strict), strict.last_view), (before, held, None))
        x, y = (self.host(w, program, approximate=True) for w in (a, b))
        self.assertEqual(x(a.observe(1)), y(b.observe(1)))
        self.assertEqual(machine_digest(x), machine_digest(y))
        self.assertEqual(x.goals, {1: 41})
        self.assertEqual(x.approximation_counts, {"count:gaia-incomplete": 3})

    def test_causes_of_unknown_remain_distinct_from_known_resources(self):
        w = self.world()
        snapshot = w.observe(1)
        program = """
          (defrule (true) => (up-get-fact gaia-type-count gold 90))
          (defrule (cc-players-unit-type-count 0 66 > 0) => (set-goal 1 1))
        """
        old = replace(snapshot, tick=snapshot.tick+1)
        ai = self.host(w, program, approximate=True)
        ai(old)
        self.assertEqual(ai.goals, {90: 2})
        self.assertEqual(ai.approximation_counts, {"count:gaia-incomplete": 1})
        empty = replace(snapshot, resources=tuple((i, k, p, 0, m, t) for i, k, p, _, m, t in snapshot.resources))
        ai = self.host(w, program, approximate=True)
        ai(empty)
        self.assertEqual(ai.goals, {90: 0})
        self.assertEqual(ai.approximation_counts, {"count:gaia-incomplete": 1})
        program = "(defrule (cc-players-unit-type-count 0 907 > 0) => (set-goal 8 1))"
        with self.assertRaisesRegex(ScriptError, "count:gaia-incomplete"):
            self.host(w, program)(replace(snapshot, harvest_sources=()))
        crop = w.spawn(1, "farm", (10, 11))
        farm_view = w.observe(1)
        field = next(u.resource_id for u in farm_view.own if u.id == crop)
        farm_only = replace(farm_view, resources=tuple(r for r in farm_view.resources if r[0] == field))
        with self.assertRaisesRegex(ScriptError, "count:gaia-incomplete"):
            self.host(w, program)(farm_only)

    def test_a_live_unclaimed_herd_is_not_a_standing_count_after_capture(self):
        w = World(Grid.plain(40, 28), [Slot(1), Slot(2)], hz=2, systems={
            "harvest": {}, "livestock": {"speed": 1, "capture_radius": 3}})
        w.spawn(1, "town_center", (5, 7))
        w.spawn(2, "town_center", (33, 20))
        w.spawn(1, "villager", (8.5, 8.5))
        w.resource("food", (8.5, 7.5), 100, source="herd")
        p = "(defrule (cc-players-unit-type-count 0 958 >= 1) => (set-goal 1 1))"
        free = self.host(w, p)
        free(w.observe(1))
        self.assertEqual(free.goals[1], 1)
        w.step()
        self.assertEqual(w.observe(1).livestock[0][1], 1)
        with self.assertRaisesRegex(ScriptError, "count:gaia-incomplete"):
            self.host(w, p)(w.observe(1))

    def test_dry_terrain_proves_no_fish_but_shallows_and_open_water_do_not(self):
        program = """
          (defrule (cc-players-unit-type-count gaia 905 == 0)
                   (cc-players-unit-type-count gaia 933 <= 0) => (set-goal 7 1))
        """
        dry = self.world()
        c = self.host(dry, program)
        c(dry.observe(1))
        self.assertEqual(c.goals[7], 1)
        self.assertEqual(c.state.counters["gaia/exact"], 2)
        for tile in ("~", "="):
            w = self.world(rows=["."*40]*27 + ["."*39+tile])
            with self.assertRaisesRegex(ScriptError, "count:gaia-incomplete"):
                self.host(w, program)(w.observe(1))

    def test_all_map_in_sight_and_inside_or_unfinished_exclusions(self):
        w = World(Grid.plain(8, 8), [Slot(1), Slot(2)])
        tc = w.spawn(1, "town_center", (4, 4))
        w.resource("gold", (7.5, 7.5), 100)
        p = "(defrule (cc-players-unit-type-count 0 66 == 1) => (set-goal 2 1))"
        view = w.observe(1)
        ai = self.host(w, p)
        ai(view)
        self.assertEqual(ai.goals[2], 1)
        self.assertEqual(ai.state.counters["gaia/exact"], 1)
        self.assertEqual(view.own[0].id, tc)
        for own in (replace(view.own[0], inside=999), replace(view.own[0], finished=False)):
            with self.assertRaisesRegex(ScriptError, "count:gaia-incomplete"):
                self.host(w, p)(replace(view, own=(own,)))

    def test_not_a_new_player_or_a_foreign_count_bypass(self):
        w = self.world()
        p = "(defrule (cc-players-unit-type-count 0 66 > 0) => (set-goal 1 1))"
        off, original, active = [self.host(w, p, flag=option) for option in (False, None, True)]
        self.assertEqual(host_snapshot.named_content(off), host_snapshot.named_content(original))
        self.assertNotEqual(host_snapshot.named_content(off), host_snapshot.named_content(active))
        for c in (off, original):
            with self.assertRaisesRegex(ScriptError, "count:visible-only"):
                c(w.observe(1))
        for expr in ("cc-players-unit-type-count 2 66 > 0", "cc-players-unit-type-count 0 4 > 0",
                     "cc-players-building-type-count 0 84 == 0", "cc-players-unit-type-count 0 1 > 0"):
            with self.assertRaisesRegex(ScriptError, "count:visible-only"):
                self.host(w, f"(defrule ({expr}) => (do-nothing))")(w.observe(1))
        with self.assertRaisesRegex(ValueError, "script_gaia_counts"):
            self.host(w, p, flag=1)
        sentinel = self.host(w, "(defrule (player-in-game 0) => (set-goal 1 99))", approximate=True)
        self.assertFalse(sentinel(w.observe(1)))
        self.assertNotIn(1, sentinel.goals)
