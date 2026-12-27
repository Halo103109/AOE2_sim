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

    def host(self, text=COUNTS, *, enabled=True, loose=True, owner=1):
        book = openings()
        if enabled is not None:
            book["script_farm_counts"] = enabled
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

    def test_opening_identity_rejects_a_cross_mode_restart(self):
        packages = {1: local(COUNTS), 2: local(COUNTS)}
        original = ScriptMatch(Match(), packages)
        changed = ScriptMatch(Match(), packages, book=dict(openings(), script_farm_counts=True))
        raw = host_restart.dumps(original)
        with self.assertRaises(ReplayError):
            host_restart.loads(changed, raw)
        self.assertEqual(host_restart.loads(original, raw).report(), original.report())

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
