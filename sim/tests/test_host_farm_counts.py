"""Farm counts are optional seat-local PER approximations, never referee facts."""
from dataclasses import replace
from types import SimpleNamespace
from unittest import TestCase

from sim import Grid, Order, Rules, Slot, World
from sim.economy import audit
from sim.match import Match, openings
from sim.per import Seat, host_restart
from sim.per.host_controller import HostController
from sim.per.host_match import ScriptMatch
from sim.per.language import ScriptError
from sim.session import ReplayError
from sim.studio import branch
from sim.studio.battle import Battle
from sim.tests.test_host_match import local
from sim.tests.test_host_vm import script


COUNTS = """
(defrule (true) =>
  (set-strategic-number 74 30)
  (up-get-fact building-type-count farm 51) (up-get-fact building-type-count-total farm 52)
  (up-get-fact idle-farm-count 0 53) (up-get-fact building-count 0 54)
  (up-get-fact building-type-in-town farm 55)
  (up-get-fact unit-type-count farm 56) (up-get-fact unit-type-count-total farm 57)
  (up-get-fact building-type-count mill 58)
  (up-full-reset-search) (up-find-local c: farm c: 10) (up-get-search-state 61))
(defrule (up-pending-objects c: farm == 1) => (set-goal 70 1))
(defrule (up-pending-objects c: farm == 0) => (set-goal 70 0))
(defrule (up-pending-placement c: farm) => (set-goal 71 1))
"""
REASON = "farm:spent-counts-v1"
IDLE_REASON = "farm:idle-spent-v1"
LINE = """(defrule (true) => (set-goal 30 13) (set-goal 31 9) (up-build-line 30 30 c: farm))"""


class FarmCounts(TestCase):
    def setUp(self):
        data = Rules.load().export()
        data["supplies"]["farm"] = ["food", 4]
        w = self.w = World(Grid.plain(36, 18), [Slot(1, stock=(0, 240, 0, 0)), Slot(2)],
                           rules=Rules.from_dict(data), hz=4, limit_s=500)
        w.spawn(1, "town_center", (4, 8))
        w.spawn(1, "mill", (10, 9))
        self.field = w.spawn(1, "farm", (13, 9))
        self.a = w.spawn(1, "villager", (13, 9))
        self.b = w.spawn(1, "villager", (14, 10))
        self.supply = next(u.resource_id for u in w.observe(1).own if u.id == self.field)
        self.assertNotEqual(self.supply, w.units[self.field].resource_id)
        self.addCleanup(audit, w)

    def host(self, text=COUNTS, *, enabled=True, loose=True, owner=1, idle_filter=None, **flags):
        book = openings() | flags
        if enabled is not None:
            book["script_farm_counts"] = enabled
        if idle_filter is not None:
            book["script_idle_farm_counts"] = idle_filter
        seat = Seat(owner, self.w.grid.rows, {1: (4, 8), 2: (31, 8)})
        return HostController(script(text), seat, rules=self.w.rules, book=book, allow_approximate=loose)

    def exhaust(self, until=23):
        self.w.advance({1: [Order(self.a, "gather", self.supply)]}, until=until)
        self.assertEqual(self.w.observe(1).resources[0][3], 0)

    def counts(self, done, total, idle, *, view=None, **options):
        ai = self.host(**options)
        self.assertFalse(ai(view or self.w.observe(1)))
        g = ai.goals
        self.assertEqual((g[51], g[52], g[53], g[56], g[57]), (done, total, idle, done, total))
        self.assertEqual((g[70], g.get(71, 0)), (total - done, int(total > done)))
        self.assertEqual(g[58], 1)
        return ai

    def test_own_visible_farm_reads_supply_and_last_delivery_separately(self):
        code = COUNTS + """
        (defrule (up-compare-goal 61 c:> 0) =>
          (up-set-target-object 1 c: 0)
          (up-get-object-data 1 81) (up-get-object-data 15 82) (up-get-object-data 16 83))
        """
        def read():
            h = self.host(code, enabled=False, script_farm_visibility=True)
            self.assertFalse(h(self.w.observe(1)))
            return h, tuple(h.goals.get(i, -1) for i in (51, 52, 53, 61, 81, 82, 83))

        before, fields = read()
        self.assertEqual(fields, (1, 1, 1, 1, 50, 16, 4))
        self.assertIn("farm:own-food-readout", before.state.approximations)
        self.exhaust(12.5)
        self.assertEqual(self.w.units[self.a].cargo, 4)
        carrying, fields = read()
        self.assertEqual(fields[:4], (0, 0, -1, 0))
        self.assertIn("farm:spent-local-search", carrying.state.approximations)
        self.assertIn("farm:final-load-idle", carrying.state.approximations)
        self.assertEqual(carrying.goals[54], 3)
        self.assertEqual(self.counts(0, 0, 0).goals[61], 1)
        self.w.advance(until=23)
        delivered, fields = read()
        self.assertEqual(fields[:4], (0, 0, 0, 0))
        self.assertNotIn("farm:final-load-idle", delivered.state.approximations)
        self.assertIn(self.field, self.w.units)
        self.assertEqual(self.w.players[1].totals["delivered"][0], 4)
        self.assertEqual(self.w.players[1].stock[1], 240)

    def test_expired_farm_lookup_skips_only_current_own_land_type_50(self):
        self.exhaust()
        original = self.w.observe(1)
        hid, _, pos, _, medium, now = original.resources[0]
        for resource in ((), ((hid, "food", pos, 0, medium, now - 1),),
                         ((hid, "wood", pos, 0, medium, now),), ((hid, "food", pos, 0, "water", now),)):
            with self.subTest(data=resource):
                h = self.host(enabled=False, script_farm_visibility=True)
                h(replace(original, resources=resource))
                self.assertEqual(tuple(h.goals[i] for i in (51, 52, 53, 61)), (1, 1, 1, 1))
        new = self.w.spawn(1, "farm", (17, 9))
        self.w.step()
        body = """(defrule (true) => (up-full-reset-search)
                    (up-find-local c: 50 c: 1) (up-get-search-state 41)
                    (up-set-target-object 1 c: 0)
                    (up-get-object-data 8 51) (up-get-object-data 16 52)
                    (up-find-local c: 50 c: 1) (up-get-search-state 61))"""
        h = self.host(body, enabled=False, script_farm_visibility=True)
        h(self.w.observe(1))
        self.assertEqual(tuple(h.goals[i] for i in (41, 51, 52, 61)), (1, 17, 4, 1))
        self.assertEqual(self.w.units[new].kind, "farm")
        self.w.spawn(2, "villager", (14, 11))
        self.w.step()
        q = "(defrule (true) => (up-get-player-fact 1 building-type-count farm 81))"
        other = self.host(q, owner=2, loose=False, enabled=False, script_farm_visibility=True)
        other(self.w.observe(2))
        self.assertEqual(other.goals[81], 2)

    def test_farm_visibility_is_not_a_free_or_immediate_rebuild(self):
        self.exhaust()
        h = self.host("(defrule (true) => (build farm))" + COUNTS,
                      script_farm_visibility=True, idle_filter=True)
        self.assertEqual(h(self.w.observe(1)), (Order(self.a, "renew", self.field),))
        self.assertEqual(tuple(h.goals[i] for i in (51, 52, 53, 61)), (0, 1, 0, 0))
        self.assertEqual(self.w.players[1].stock[1], 240)
        self.assertEqual(self.w.issue({1: h.orders})[0][2], "")
        self.w.step()
        self.assertEqual(self.w.players[1].stock[1], 180)
        self.assertEqual(self.counts(0, 1, 0, script_farm_visibility=True).goals[61], 0)
        self.w.advance(until=38)
        self.assertEqual(self.counts(1, 1, 0, script_farm_visibility=True).goals[61], 1)

    def test_last_load_requires_own_active_food_cargo_and_rolls_back(self):
        self.exhaust(12.5)
        v = self.w.observe(1)
        for change in (dict(cargo=0, cargo_kind=""), dict(cargo_kind="wood"), dict(inside=self.field)):
            altered = tuple(replace(u, **change) if u.id == self.a else u for u in v.own)
            h = self.host(enabled=False, script_farm_visibility=True)
            h(replace(v, own=altered))
            self.assertEqual(h.goals[53], 0)
        with self.assertRaisesRegex(ValueError, "script_farm_visibility"):
            self.host(script_farm_visibility=1)
        for op, reason in (("up-get-fact idle-farm-count 0 50", "farm:final-load-idle"),
                           ("up-find-local c: 50 c: 1", "farm:spent-local-search")):
            h = self.host(f"(defrule (true) => ({op}))", loose=False, enabled=False,
                          script_farm_visibility=True)
            with self.assertRaisesRegex(ScriptError, reason):
                h(v)
            self.assertEqual(h.state.passes, 0)
            self.assertFalse(h.orders)

    def test_visibility_keeps_the_last_trip_out_of_site_selection(self):
        self.exhaust(12.5)
        mode = dict(enabled=False, script_farm_visibility=True, script_spent_farm_search=True)
        ai = self.host(COUNTS + self.dead_query(), **mode)
        self.assertFalse(ai(self.w.observe(1)))
        self.assertEqual(tuple(ai.goals[i] for i in (51, 52, 53, 61, 42)), (0, 0, -1, 0, 0))
        self.w.advance(until=23)
        self.assertFalse(ai(self.w.observe(1)))
        self.assertEqual(tuple(ai.goals[i] for i in (51, 52, 53, 61, 42)), (0, 0, 0, 0, 1))
        self.assertEqual(self.w.players[1].totals["delivered"][0], 4)

    def test_visibility_counts_a_field_once_with_an_unassigned_live_neighbor(self):
        self.exhaust(12.5)
        self.w.spawn(1, "farm", (17, 9))
        self.w.step()
        view = self.w.observe(1)
        self.assertGreater(self.w.units[self.a].cargo, 0)
        # A repeated assignment in the observed data must not double the deduction.
        worker = next(u for u in view.own if u.id == self.a)
        duplicate = tuple(replace(u, order=Order(self.b, "gather", self.supply),
                                  cargo=worker.cargo, cargo_kind="food")
                          if u.id == self.b else u for u in view.own)
        for current in (view, replace(view, own=duplicate)):
            for older in (False, True):
                ai = self.host(enabled=older, idle_filter=older, script_farm_visibility=True)
                self.assertFalse(ai(current))
                self.assertEqual(tuple(ai.goals[i] for i in (51, 52, 53, 61)), (1, 1, 0, 1))
        self.w.advance(until=23)
        self.assertEqual(self.counts(1, 1, 1, script_farm_visibility=True).goals[61], 1)

    def test_visibility_refuses_strict_food_fields_and_mismatched_session(self):
        for key in (15, 16):
            body = f"""(defrule (true) => (up-full-reset-search)
                (up-find-local c: 50 c: 1) (up-set-target-object 1 c: 0)
                (up-get-object-data {key} 82))"""
            ai = self.host(body, enabled=False, loose=False, script_farm_visibility=True)
            before = host_restart.machine_digest(ai)
            with self.assertRaisesRegex(ScriptError, "farm:own-food-readout"):
                ai(self.w.observe(1))
            self.assertEqual(host_restart.machine_digest(ai), before)
            self.assertFalse(ai.orders)
        players = {1: local(COUNTS), 2: local(COUNTS)}
        for value in (True, False):
            source = ScriptMatch(Match(), players, book=dict(openings(), script_farm_visibility=value))
            other = ScriptMatch(Match(), players, book=dict(openings(), script_farm_visibility=not value))
            original = host_restart.dumps(source)
            with self.assertRaises(ReplayError):
                host_restart.loads(other, original)
            self.assertEqual(host_restart.loads(source, original).report(), source.report())

    def test_empty_is_still_an_idle_building_and_searchable(self):
        self.assertNotIn(REASON, self.counts(1, 1, 1).state.approximations)
        self.exhaust(12.5)
        self.assertEqual(self.w.units[self.a].cargo, 4)
        self.counts(0, 0, 0)  # Worker still assigned on the last delivery.
        self.w.advance(until=23)
        ai = self.counts(0, 0, 1)
        self.assertEqual((ai.goals[54], ai.goals[55], ai.goals[61]), (3, 1, 1))
        self.assertEqual(ai.state.approximations, {REASON})
        self.assertGreater(ai.approximation_counts[REASON], 0)
        self.assertEqual(self.w.players[1].totals["delivered"][0], 4)

    def test_request_renewal_in_progress_and_harvest_again(self):
        self.exhaust()
        ai = self.host("(defrule (building-type-count-total farm == 0) => (build farm))" + COUNTS)
        orders = ai(self.w.observe(1))
        self.assertEqual(orders, (Order(self.a, "renew", self.field),))
        self.assertEqual([ai.goals[k] for k in (51, 52, 70, 71)], [0, 1, 1, 1])
        self.assertEqual(self.w.issue({1: orders})[0][2], "")
        self.w.step()
        self.assertTrue(self.w.units[self.field].renewing)
        self.assertNotIn(REASON, self.counts(0, 1, 0).state.approximations)
        self.w.advance(until=38)
        self.counts(1, 1, 0)
        self.w.advance(until=60)
        self.counts(0, 0, 1)
        self.assertEqual(self.w.players[1].totals["delivered"][0], 8)
        self.assertEqual(self.w.renewed[1, "farm"], 1)

    def test_new_foundation_beside_a_spent_farm(self):
        self.exhaust()
        order = Order(self.b, "build", point=(17, 9), item="farm")
        self.assertEqual(self.w.issue({1: [order]})[0][2], "")
        self.w.step()
        self.counts(0, 1, 1)
        self.counts(1, 2, 1, enabled=False)
        self.w.advance(until=44)
        self.counts(1, 1, 1)

    def test_missing_stale_or_nonfood_is_not_proof_of_depletion(self):
        self.exhaust()
        v = self.w.observe(1)
        hid, _, pos, _, medium, tick = v.resources[0]
        for rows in ((), ((hid, "food", pos, 0, medium, tick-1),),
                     ((hid, "food", pos, 1, medium, tick),), ((hid, "wood", pos, 0, medium, tick),)):
            with self.subTest(resources=rows):
                ai = self.counts(1, 1, 1, view=replace(v, resources=rows))
                self.assertNotIn(REASON, ai.state.approximations)

    def test_other_seat_only_counts_visible_buildings(self):
        self.exhaust()
        body = "(defrule (true) => (up-get-player-fact 1 building-type-count farm 81))"
        for seen in (0, 1):
            if seen:
                self.w.spawn(2, "villager", (14, 11))
                self.w.step()
            ai = self.host(body, owner=2, loose=False)
            v = self.w.observe(2)
            self.assertFalse(v.resources)
            ai(v)
            self.assertEqual(ai.goals[81], seen)

    def test_disabled_books_and_strict_refusal(self):
        self.exhaust()
        for enabled in (None, False):
            for loose in (False, True):
                self.assertFalse(self.counts(1, 1, 1, enabled=enabled, loose=loose).state.approximations)
        with self.assertRaisesRegex(ValueError, "script_farm_counts"):
            self.host(enabled=1)
        ai = self.host(loose=False)
        with self.assertRaises(ScriptError) as raised:
            ai(self.w.observe(1))
        self.assertEqual(raised.exception.reason, REASON)
        self.assertFalse(ai.state.passes)

    def test_idle_filter_is_independent_and_only_marks_changed_answers(self):
        self.counts(1, 1, 1, idle_filter=True, loose=False)
        self.exhaust(12.5)
        # The final load is still assigned. The idle answer is unchanged.
        ai = self.counts(1, 1, 0, enabled=False, idle_filter=True, loose=False)
        self.assertFalse(ai.state.approximations)
        self.w.advance(until=23)
        for direct, idle, expected, reasons in (
                (False, None, (1, 1, 1), set()), (True, False, (0, 0, 1), {REASON}),
                (False, True, (1, 1, 0), {IDLE_REASON}), (True, True, (0, 0, 0), {REASON, IDLE_REASON})):
            with self.subTest(direct=direct, idle=idle):
                ai = self.counts(*expected, enabled=direct, idle_filter=idle)
                self.assertEqual(ai.state.approximations, reasons)
                self.assertEqual((ai.goals[54], ai.goals[55], ai.goals[61]), (3, 1, 1))

    def test_idle_filter_rejects_stale_and_unrelated_evidence(self):
        self.exhaust()
        v = self.w.observe(1)
        hid, _, pos, _, medium, tick = v.resources[0]
        for rows in ((), ((hid, "food", pos, 0, medium, tick-1),),
                     ((hid, "food", pos, 1, medium, tick),), ((hid, "wood", pos, 0, medium, tick),),
                     ((hid-1000, "food", pos, 0, medium, tick),)):
            with self.subTest(resources=rows):
                ai = self.counts(1, 1, 1, view=replace(v, resources=rows), idle_filter=True, loose=False)
                self.assertFalse(ai.state.approximations)

    def test_idle_gate_reseeds_once_and_follows_payment_to_delivery(self):
        self.exhaust()
        gate = "(defrule (idle-farm-count == 0) (building-type-count-total farm == 0) => (build farm))"
        before = self.w.players[1].stock[1]
        self.assertFalse(self.host(gate)(self.w.observe(1)))
        ai = self.host(gate + gate + COUNTS, idle_filter=True)
        orders = ai(self.w.observe(1))
        self.assertEqual(orders, (Order(self.a, "renew", self.field),))
        self.assertEqual([ai.goals[k] for k in (51, 52, 53, 70, 71)], [0, 1, 0, 1, 1])
        self.assertEqual(self.w.players[1].stock[1], before)
        self.assertEqual(self.w.issue({1: orders})[0][2], "")
        paid = self.w.spec(self.w.units[self.field]).cost[1]
        self.assertGreater(paid, 0)
        self.w.step()
        self.assertEqual(self.w.players[1].stock[1], before - paid)
        self.assertTrue(self.w.units[self.field].renewing)
        self.assertFalse(ai(self.w.observe(1)))
        self.counts(0, 1, 0, idle_filter=True, loose=False)
        self.w.advance(until=38)
        self.counts(1, 1, 0, idle_filter=True, loose=False)
        self.w.advance(until=60)
        self.counts(0, 0, 0, idle_filter=True)
        self.assertEqual(self.w.players[1].totals["delivered"][0], 8)
        self.assertEqual(self.w.players[1].stock[1], before - paid)
        self.assertEqual(self.w.renewed[1, "farm"], 1)

    def test_idle_filter_does_not_grant_wood_or_a_builder(self):
        self.exhaust()
        v = self.w.observe(1)
        body = "(defrule (idle-farm-count == 0) => (build farm))"
        for view in (replace(v, stock=(4, 0, 0, 0)),
                     replace(v, own=tuple(u for u in v.own if u.kind != "villager"))):
            ai = self.host(body, idle_filter=True)
            self.assertFalse(ai(view))
            self.assertIn(IDLE_REASON, ai.state.approximations)

    def test_idle_filter_preserves_unused_live_fields_and_ignores_foundations(self):
        self.exhaust()
        self.w.spawn(1, "farm", (17, 9))
        self.w.spawn(1, "farm", (21, 9), foundation=True)
        self.w.step()
        self.counts(1, 2, 1, idle_filter=True)
        self.counts(1, 2, 2, idle_filter=False)

    def test_idle_filter_privacy_validation_and_strict_rollback(self):
        self.exhaust()
        with self.assertRaisesRegex(ValueError, "script_idle_farm_counts"):
            self.host(idle_filter=1)
        ai = self.host("(defrule (true) => (set-goal 81 77) (up-get-fact idle-farm-count 0 82))",
                       idle_filter=True, loose=False)
        with self.assertRaises(ScriptError) as raised:
            ai(self.w.observe(1))
        self.assertEqual(raised.exception.reason, IDLE_REASON)
        self.assertFalse(ai.state.passes)
        self.assertNotEqual(ai.goals.get(81), 77)
        self.w.spawn(2, "villager", (14, 11))
        self.w.step()
        other = self.host("(defrule (true) => (up-get-player-fact 1 idle-farm-count 0 81))",
                          owner=2, idle_filter=True)
        self.assertFalse(other(self.w.observe(2)))
        self.assertEqual(other.goals[81], -1)
        self.assertEqual(other.state.approximations, {"private:unknown:4"})

    def test_idle_filter_is_bound_to_restarts(self):
        packages = {1: local(COUNTS), 2: local(COUNTS)}
        original = ScriptMatch(Match(), packages)
        changed = ScriptMatch(Match(), packages, book=dict(openings(), script_idle_farm_counts=True))
        for first, second in ((original, changed), (changed, original)):
            raw = host_restart.dumps(first)
            with self.assertRaises(ReplayError):
                host_restart.loads(second, raw)
            self.assertEqual(host_restart.loads(first, raw).report(), first.report())

    def dead_query(self, *, status=5, which=0, code=357, focus=1, extra=""):
        return f"""(defrule (true) =>
          (up-full-reset-search) (set-strategic-number 251 {focus})
          (up-filter-status c: {status} c: {which}) {extra}
          (up-find-status-remote c: {code} c: 20) (up-get-search-state 40)
          (up-reset-filters))"""

    def test_spent_search_only_matches_local_land_and_explicit_status(self):
        def search(view, *, enabled=True, **args):
            ai = self.host(self.dead_query(**args), script_spent_farm_search=enabled)
            self.assertFalse(ai(view))
            return ai.goals[42], ai

        self.assertEqual(search(self.w.observe(1))[0], 0)
        self.exhaust(12.5)
        self.assertEqual(search(self.w.observe(1))[0], 0)
        self.w.advance(until=23)
        v = self.w.observe(1)
        for args in ({"enabled": False}, {"status": 2}, {"which": 1}, {"code": 1188}, {"focus": 2},
                     {"extra": "(up-filter-distance c: 80 c: 100)"}):
            with self.subTest(args=args):
                self.assertEqual(search(v, **args)[0], 0)
        found, ai = search(v)
        self.assertEqual(found, 1)
        self.assertIn("farm:spent-search-357-v1", ai.state.approximations)
        # Lookups return existing seat handles. They must not create extra buildings.
        body = self.dead_query() + """(defrule (true) =>
                 (up-set-target-object 2 c: 0) (up-get-object-data 0 44)
                 (up-full-reset-search) (up-find-local c: farm c: 1)
                 (up-set-target-object 1 c: 0) (up-get-object-data 0 45))"""
        ai = self.host(body, script_spent_farm_search=True)
        self.assertFalse(ai(v))
        self.assertGreater(ai.goals[44], 0)
        self.assertEqual(ai.goals[44], ai.goals[45])

    def test_exact_replant_is_separate_from_search_and_debits_only_once(self):
        self.exhaust()
        body = self.dead_query() + LINE + LINE + self.dead_query() + COUNTS
        disabled = self.host(body, script_spent_farm_search=True)
        self.assertFalse(disabled(self.w.observe(1)))
        self.assertEqual(disabled.goals[42], 1)
        ai = self.host(body, script_spent_farm_search=True, script_farm_site_renewal=True)
        w = self.w
        before = w.players[1].stock[1]
        orders = ai(w.observe(1))
        self.assertEqual(orders, (Order(self.a, "renew", self.field),))
        self.assertEqual([ai.goals[k] for k in (42, 51, 52, 70)], [0, 0, 1, 1])
        self.assertEqual(w.players[1].stock[1], before)
        self.assertIn("farm:renew-exact-site-v1", ai.state.approximations)
        self.assertEqual(w.issue({1: orders})[0][2], "")
        w.step()
        self.assertEqual(w.players[1].stock[1], before - w.spec(w.units[self.field]).cost[1])
        self.assertFalse(ai(w.observe(1)))
        self.assertEqual(ai.goals[42], 0)
        w.advance(until=60)
        self.assertEqual(w.renewed[1, "farm"], 1)
        self.assertEqual(w.players[1].totals["delivered"][0], 8)

    def test_line_and_quote_require_the_exact_spent_site_and_budget(self):
        def line(view, x=13):
            body = f"""(defrule (true) => (set-goal 30 {x}) (set-goal 31 9))
            (defrule (up-can-build-line 0 30 c: farm) => (set-goal 33 1))
            (defrule (true) => (up-build-line 30 30 c: farm))"""
            ai = self.host(body, enabled=False, script_farm_site_renewal=True)
            return ai(view), ai.goals.get(33, 0)
        self.assertEqual(line(self.w.observe(1)), ((), 0))
        self.exhaust(12.5)
        self.assertEqual(line(self.w.observe(1)), ((), 0))
        self.w.advance(until=23)
        v = self.w.observe(1)
        self.assertEqual(line(v), ((Order(self.a, "renew", self.field),), 1))
        self.assertEqual(line(v, 14), ((), 0))
        self.assertEqual(line(replace(v, stock=(4, 0, 0, 0))), ((), 0))
        vacant = replace(v, own=tuple(u for u in v.own if u.kind != "villager"))
        self.assertFalse(line(vacant)[0])
        hid, _, pos, _, medium, tick = v.resources[0]
        for rows in ((), ((hid, "food", pos, 0, medium, tick-1),),
                     ((hid, "food", pos, 0, "water", tick),), ((hid, "wood", pos, 0, medium, tick),)):
            bad = replace(v, resources=rows)
            self.assertEqual(line(bad), ((), 0))
            ai = self.host(self.dead_query(), script_spent_farm_search=True)
            self.assertFalse(ai(bad))
            self.assertEqual(ai.goals[42], 0)

    def test_named_second_field_and_refund_of_rejected_reservation(self):
        self.exhaust()
        w = self.w
        other = w.spawn(1, "farm", (17, 9))
        target = next(u.resource_id for u in w.observe(1).own if u.id == other)
        w.advance({1: [Order(self.b, "gather", target)]}, until=60)
        self.assertEqual(w.nodes[w.units[other].resource_id].amount, 0)
        before = tuple(w.players[1].stock)
        ai = self.host(LINE.replace("30 13", "30 17"), script_farm_site_renewal=True)
        orders = ai(w.observe(1))
        order, = orders
        self.assertEqual((order.verb, order.target), ("renew", other))
        # A successful intervening order consumes the field before this scan settles.
        peer = self.a if order.actor == self.b else self.b
        self.assertEqual(w.issue({1: [Order(peer, "renew", other)]})[0][2], "")
        rows = w.issue({1: orders})
        self.assertEqual(rows[0][2], "not_spent_site")
        ai.acknowledge(w.tick, rows)
        self.assertEqual(tuple(ai.state.memory["remaining"]), before)
        with self.assertRaises(ValueError):
            ai.acknowledge(w.tick, rows)
        self.assertEqual(w.players[1].stock[1], before[1] - w.spec(w.units[other]).cost[1])
        self.assertFalse(w.units[self.field].renewing)
        w.advance(until=100)
        self.assertEqual(w.renewed[1, "farm"], 1)

    def test_spent_search_never_uses_an_opponents_fields(self):
        self.exhaust()
        self.w.spawn(2, "villager", (14, 11))
        self.w.step()
        v = self.w.observe(2)
        self.assertTrue(any(obj.kind == "farm" for obj in v.visible))
        for focus in (1, 2):
            ai = self.host(self.dead_query(focus=focus), owner=2, script_spent_farm_search=True)
            self.assertFalse(ai(v))
            self.assertEqual(ai.goals[42], 0)
            self.assertNotIn("farm:spent-search-357-v1", ai.state.approximations)

    def test_spent_search_and_site_renewal_are_strict_approximations(self):
        self.exhaust()
        for setting, rule, reason in (
                ("script_spent_farm_search", self.dead_query(), "farm:spent-search-357-v1"),
                ("script_farm_site_renewal", LINE, "farm:renew-exact-site-v1")):
            with self.subTest(setting=setting):
                with self.assertRaisesRegex(ValueError, setting):
                    self.host(rule, **{setting: 1})
                ai = self.host(rule, loose=False, **{setting: True})
                with self.assertRaises(ScriptError) as denied:
                    ai(self.w.observe(1))
                self.assertEqual(denied.exception.reason, reason)
                self.assertFalse(ai.state.passes)
                self.assertFalse(ai.orders)
                self.assertEqual(self.w.players[1].stock[1], 240)

    def test_opening_identity_rejects_a_cross_mode_restart(self):
        packages = {1: local(COUNTS), 2: local(COUNTS)}
        original = ScriptMatch(Match(), packages)
        changed = ScriptMatch(Match(), packages, book=dict(openings(), script_farm_counts=True))
        raw = host_restart.dumps(original)
        with self.assertRaises(ReplayError):
            host_restart.loads(changed, raw)
        self.assertEqual(host_restart.loads(original, raw).report(), original.report())

    def test_old_field_settings_are_independent_and_bound_to_each_memory_point(self):
        keys = ("script_idle_farm_counts", "script_spent_farm_search", "script_farm_site_renewal",
                "script_farm_visibility")

        def session(**options):
            ai = self.host(enabled=False, **options)
            return Battle(SimpleNamespace(world=self.w.fork(), controllers={1: ai}, periods={1: 2}))

        default = branch.bindings(session())
        self.assertEqual(default, branch.bindings(session(**dict.fromkeys(keys, False))))
        for index, key in enumerate(keys):
            enabled = {key: True}
            point = branch.freeze(session(**enabled))
            for other in ({}, {keys[(index + 1) % len(keys)]: True}, dict.fromkeys(keys, True)):
                with self.subTest(key=key, other=other):
                    wrong = session(**other)
                    before = branch.freeze(wrong).state
                    with self.assertRaisesRegex(ReplayError, "PER"):
                        branch.restore(point, wrong)
                    self.assertEqual(before, branch.freeze(wrong).state)
            same = branch.restore(point, session(**enabled))
            self.assertTrue(same.s.controllers[1].support.book[key])
            with self.assertRaisesRegex(ReplayError, "PER"):
                branch.restore(branch.freeze(session()), session(**enabled))

    def test_memory_point_binds_script_farm_counts_before_install(self):
        def session(enabled):
            world, ai = self.w.fork(), self.host(enabled=enabled)
            return Battle(SimpleNamespace(world=world, controllers={1: ai}, periods={1: 2}))

        self.assertEqual(branch.bindings(session(False)), branch.bindings(session(None)))
        for enabled, other in ((True, False), (False, True)):
            source = session(enabled)
            point = branch.freeze(source)
            wrong = session(other)
            before = branch.freeze(wrong).state
            with self.assertRaisesRegex(ReplayError, "PER"):
                branch.restore(point, wrong)
            self.assertEqual(before, branch.freeze(wrong).state)
            fresh = branch.restore(point, session(enabled))
            self.assertEqual(fresh.s.controllers[1].support.book["script_farm_counts"], enabled)
