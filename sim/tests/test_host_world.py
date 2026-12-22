"""Small verification scenes with public views, real orders and no strategy fallback."""
from copy import deepcopy
from dataclasses import replace
from unittest import TestCase

from sim import Grid, Order, Slot, World
from sim.economy import audit
from sim.match import Match, setup
from sim.per import Seat
from sim.per.host_controller import HostController, for_match
from sim.per.language import ScriptError
from sim.tests.test_host_vm import script


CONTACT = """
(defrule (true) =>
  (set-strategic-number sn-focus-player-number 2)
  (up-full-reset-search)
  (up-find-remote c: skirmisher-line c: 240)
  (up-get-search-state 45)
  (xs-script-call "Evaluate"))
(defrule (goal 50 2) (goal 51 7) (up-can-train 0 g: 51) =>
  (up-find-local c: archery-range c: 1)
  (up-target-point 0 action-train g: 51))
"""
EVALUATE = """
void Evaluate() {
  xsSetGoal(51, 0);
  xsSetGoal(50, 0);
  if (xsGetGoal(47) >= 3) {
    xsSetGoal(51, 7);
    xsSetGoal(50, 2);
  }
}
"""


class WorldTests(TestCase):
    def make(self, src=CONTACT, xs=EVALUATE, *, n=3, stock=(100, 100, 0, 0),
             cap=20, age=2, **opts):
        layout = Grid.plain(42, 37)
        seat = Seat(5, layout.rows, {5: (9, 10), 12: (30, 27)}, numbers={1: 5, 2: 12}, cap=cap)
        w = World(layout, [Slot(5, age=age, stock=stock, cap=cap), Slot(12)], limit_s=90)
        w.spawn(5, "town_center", (9, 10))
        building = w.spawn(5, "range", (13.5, 9.5))
        w.spawn(12, "town_center", (30, 27))
        for i in range(n):
            w.spawn(12, "skirmisher", (17.5, i+9.5))
        ai = HostController(script(src, xs), seat, rules=w.rules, **opts)
        self.addCleanup(audit, w)
        return ai, w, building

    def issue(self, w, orders):
        receipts = w.issue({5: orders})
        self.assertEqual(len(receipts), len(orders))
        self.assertFalse(any(reason for _, _, reason in receipts), receipts)

    def test_contact_xs_ack_duc_actor_queue_payment_and_completion(self):
        ai, w, site = self.make()
        before = w.observe(5)
        self.assertEqual(len(before.visible), 3)
        orders = ai(before)
        self.assertEqual(orders, (Order(site, "train", item="skirmisher"),))
        self.assertEqual(ai.goals[47], 3)
        self.assertEqual(ai.goals[50], 2)
        self.assertEqual(ai.xs_calls, 1)
        self.assertEqual(ai.state.approximations, set())
        self.assertEqual(ai(before), orders)
        self.assertEqual(ai.state.passes, 1)
        self.issue(w, orders)
        self.assertEqual(w.observe(5).stock, (75, 65, 0, 0))
        self.assertEqual(w.observe(5).own[1].queue, ("skirmisher",))
        w.step()
        self.assertEqual(ai(w.observe(5)), ())
        for _ in range(40*w.hz):
            w.step()
        self.assertFalse(w.observe(5).own[1].queue)
        self.assertEqual(sum(u.kind == "skirmisher" for u in w.observe(5).own), 1)

    def test_no_counter_on_two_foes_or_absent_ack_or_short_budget(self):
        for kw in ({"n": 2}, {"stock": (24, 100, 0, 0)}, {"stock": (100, 34, 0, 0)},
                   {"xs": EVALUATE.replace("50, 2", "50, 1")}, {"age": 1}):
            with self.subTest(kw=kw):
                ai, w, _ = self.make(**kw)
                self.assertFalse(ai(w.observe(5)))
                self.assertEqual(ai.xs_calls, 1)
        ai, w, _ = self.make(cap=1)
        w.spawn(5, "villager", (6.5, 10.5))
        self.assertFalse(ai(w.observe(5)))

    def test_time_on_target_is_per_actor_and_clears_on_contact_loss(self):
        ai, w, _ = self.make("""
          (defrule (true) =>
            (up-full-reset-search) (up-find-local c: archer c: 1)
            (up-set-target-object 1 c: 0)
            (up-get-object-data object-data-target-time 81))""", "", n=2, allow_approximate=True)
        uid = w.spawn(5, "archer", (15.5, 11.5))
        v = w.observe(5)
        ai(v)
        self.assertEqual(ai.goals[81], -2)
        self.assertNotIn("object:sampled-target-time", ai.state.approximations)
        def snapshot(tick, target):
            actors = tuple(replace(u, order=Order(uid, "attack", target=target)) if u.id == uid else u
                           for u in v.own)
            return replace(v, tick=tick, own=actors)
        first, second = (c.id for c in v.visible if c.kind == "skirmisher")
        ai(snapshot(1, first))
        self.assertEqual(ai.goals[81], 0)
        ai(snapshot(1+v.hz, first))
        self.assertEqual(ai.goals[81], 1000)
        ai(snapshot(2+v.hz, second))
        self.assertEqual(ai.goals[81], 0)
        ai(replace(snapshot(3+v.hz, second), visible=(), memory=v.visible))
        self.assertEqual(ai.goals[81], -2)
        self.assertIn("object:sampled-target-time", ai.state.approximations)

    def test_public_contacts_do_not_grant_access_to_private_techs(self):
        body = """
          (defrule (true) =>
            (up-full-reset-search) (set-strategic-number sn-focus-player-number 2)
            (up-find-remote c: skirmisher-line c: 3))
          (defrule (up-set-target-object 2 c: 0) =>
            (up-get-object-data object-data-heresy 81)
            (up-get-object-data object-data-faith 82))"""
        ai, w, _ = self.make(body, "")
        with self.assertRaisesRegex(ScriptError, "contact:unknown-tech:heresy"):
            ai(w.observe(5))
        self.assertFalse(ai.goals)
        ai, w, _ = self.make(body, "", allow_approximate=True)
        ai(w.observe(5))
        self.assertEqual((ai.goals[81], ai.goals[82]), (0, 0))
        self.assertIn("contact:unknown-tech:heresy", ai.state.approximations)
        self.assertIn("contact:unknown-tech:faith", ai.state.approximations)

    def test_hidden_contact_and_stale_selection_cannot_issue_attack(self):
        ai, w, _ = self.make("""
          (defrule (true) =>
            (up-full-reset-search) (set-strategic-number sn-focus-player-number 2)
            (up-find-local c: archer c: 1) (up-find-remote c: skirmisher c: 3)
            (up-get-search-state 45))
          (defrule (up-set-target-object search-remote c: 0) =>
            (up-get-object-data 0 55))
          (defrule (up-set-target-by-id g: 55) => (up-target-objects 1 action-default -1 -1))
          (defrule (true) => (up-get-object-data 0 56))""", "", n=1)
        archer = w.spawn(5, "archer", (15.5, 11.5))
        v = w.observe(5)
        orders = ai(v)
        self.assertEqual(len(orders), 1)
        self.assertEqual((orders[0].actor, orders[0].verb), (archer, "attack"))
        self.assertIn(orders[0].target, [u.id for u in v.visible])
        self.issue(w, orders)
        prior = ai.goals[55]
        self.assertLess(prior, 2**31)
        hidden = replace(v, tick=v.tick+1, visible=(), memory=v.visible)
        self.assertFalse(ai(hidden))
        self.assertEqual((ai.goals[47], ai.goals[55], ai.goals[56]), (0, prior, -1))

    def test_no_production_redirect_to_an_unselected_site(self):
        ai, w, site = self.make()
        w.spawn(5, "range", (13.5, 14.5))
        self.issue(w, (Order(site, "train", item="skirmisher"),))
        self.assertFalse(ai(w.observe(5)))
        self.assertEqual(ai.blocked, (("train", "skirmisher", "no_eligible_site_or_budget"),))

    def test_actual_queue_cancellation_and_refund(self):
        ai, w, site = self.make("""
          (defrule (true) => (up-reset-building 1 c: archery-range))""", "")
        self.issue(w, (Order(site, "train", item="skirmisher"),))
        w.step()
        orders = ai(w.observe(5))
        self.assertEqual(orders, (Order(site, "cancel"),))
        self.issue(w, orders)
        self.assertEqual(w.observe(5).stock, (100, 100, 0, 0))
        self.assertEqual(w.observe(5).own[1].queue, ())

    def test_cost_and_escrow_order_and_clearing(self):
        ai, w, _ = self.make("""
          (defrule (true) =>
            (up-setup-cost-data 1 100) (up-add-object-cost c: archer c: 2)
            (up-modify-escrow wood c:= 80) (up-get-fact 6 0 111)
            (up-get-fact 7 0 112) (up-get-fact 8 0 113))
          (defrule (escrow-amount wood == 80) (not (can-train skirmisher))
             (can-train-with-escrow skirmisher)
             => (up-release-escrow) (train skirmisher) (up-get-fact 6 0 114))""",
                             "", stock=(100, 100, 220, 320))
        self.issue(w, ai(w.observe(5)))
        self.assertEqual([ai.goals[i] for i in range(100, 104)], [0, 50, 0, 90])
        self.assertEqual([ai.goals[i] for i in range(111, 115)], [20, 320, 220, 65])

    def test_view_and_register_fork_and_failure_isolation(self):
        ai, w, _ = self.make()
        v = w.observe(5)
        with self.assertRaises(TypeError):
            ai(w)
        with self.assertRaises(ValueError):
            ai(w.observe(12))
        ai(v)
        with self.assertRaises(ValueError):
            ai(replace(v, visible=()))
        clone = deepcopy(ai)
        clone(replace(v, tick=1, visible=()))
        self.assertEqual((ai.goals[47], clone.goals[47]), (3, 0))
        clone.reset()
        self.assertFalse(clone.goals)
        self.assertEqual(ai.state.passes, 1)
        bad = HostController(script("(defrule (true) => (train villager) (unknown))"), ai.seat,
                             allow_approximate=True)
        with self.assertRaisesRegex(ScriptError, "unknown operation"):
            bad(v)
        self.assertFalse(bad.orders)
        self.assertFalse(bad.state.memory)
        self.assertIsNone(bad.last_view)

    def test_asymmetric_roster_and_limited_player_knowledge(self):
        cfg = Match(teams=(1, 1, 2), limit_s=30)
        w, _ = setup(cfg, seed=5)
        p = script("""
          (defrule (player-number 3) (player-human any-enemy)
            (up-players-in-game enemy == 2)
            (stance-toward 2 enemy)
            => (up-find-player enemy find-ordered 101) (up-get-fact 22 0 102))
          (defrule (player-number 1) (player-human 2) (players-stance 2 ally)
            => (up-get-fact 22 0 102))""")
        a, b = (for_match(p, cfg, i, seed=5, humans=(1, 2)) for i in (1, 3))
        self.assertFalse(a(w.observe(1)))
        self.assertFalse(b(w.observe(3)))
        self.assertEqual((a.goals, b.goals), ({102: 1}, {101: 1, 102: 3}))
