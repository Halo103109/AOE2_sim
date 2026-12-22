"""Public queue limits and projectile fields must describe the world that accepts orders."""
from unittest import TestCase

from sim import Grid, Order, Slot, World
from sim.economy import audit
from sim.per import Seat
from sim.per.budget import queue_limit
from sim.per.host_controller import HostController
from sim.per.language import ScriptError
from sim.tests.test_host_vm import script


class QueueTests(TestCase):
    def start(self, n, research, actions):
        g = Grid.plain(40, 26)
        w = World(g, [Slot(1, stock=(1200, 0, 0, 0)), Slot(2)], hz=2, limit_s=300)
        self.addCleanup(audit, w)
        self.tc = w.spawn(1, "town_center", (6, 9))
        w.spawn(2, "town_center", (34, 18))
        w.spawn(1, "mill", (12, 9))
        w.spawn(1, "lumber_camp", (16, 9))
        src = f"""
(defrule (true) => (set-strategic-number sn-enable-training-queue {n})
                   (set-strategic-number sn-enable-research-queue {research}))
{actions}
"""
        seat = Seat(1, g.rows, {1: (6, 9), 2: (34, 18)})
        ai = HostController(script(src), seat, rules=w.rules)
        return w, ai

    def test_additional_queue_capacity_and_research_permission(self):
        for n, count in ((-1, 1), (0, 1), (1, 2), (2, 3), (3, 4), (99, 5)):
            for allow in (0, 1):
                sn = {"sn-enable-training-queue": n, "sn-enable-research-queue": allow}
                self.assertEqual(queue_limit(sn, False), count)
                self.assertEqual(queue_limit(sn, True), count if allow else 1)

    def test_capacity_reserves_gold_food_and_headroom_only_for_issued_jobs(self):
        for n in (0, 1, 2, 3, 4):
            w, ai = self.start(n, 1, """
(defrule (can-train villager) => (train villager))
(defrule (up-can-train 0 c: villager) => (set-goal 66 1))
""")
            for tick in range(6):
                orders = ai(w.observe(1))
                self.assertEqual(len(orders), int(tick <= n))
                w.step({1: orders})
            self.assertEqual(len(w.units[self.tc].queue), n+1)
            self.assertEqual(w.observe(1).stock[0], 1200-50*(n+1))
            self.assertNotIn(66, ai.goals)

    def test_research_uses_the_same_waiting_slots(self):
        for n, enabled, jobs, expected in ((1, 1, 1, True), (0, 1, 1, False),
                                           (2, 1, 2, True), (1, 1, 2, False), (2, 0, 1, False)):
            w, ai = self.start(n, enabled, """
(defrule (can-research feudal-age) => (research feudal-age))
""")
            for _ in range(jobs):
                w.step({1: [Order(self.tc, "train", item="villager")]})
            orders = ai(w.observe(1))
            self.assertEqual(bool(orders), expected)
            w.step({1: orders})
            if expected:
                self.assertEqual(orders[0].item, "feudal")
                w.advance(until=jobs*25+129)
                self.assertEqual(w.observe(1).age, 1)
                w.advance(until=jobs*25+130)
                self.assertEqual(w.observe(1).age, 2)
            self.assertEqual(w.observe(1).stock[0], 1200-50*jobs-500*expected)


class BallisticsTests(TestCase):
    def run_query(self, kind, techs, *, enemy=False, approximate=False, enable=True):
        query = "remote" if enemy else "local"
        side = 2 if enemy else 1
        body = f"""
(defrule (true) => (set-strategic-number sn-focus-player-number 2)
 (up-full-reset-search)
 (up-find-{query} c: {kind} c: 1)
 (up-set-target-object {side} c: 0)
 (up-get-object-data object-data-ballistics 67)
 (up-remove-objects {side} 70 == 0)
 (up-get-search-state 30))
"""
        g = Grid.plain(42, 25)
        slots = [Slot(k, age=2, techs=techs if k == side else ()) for k in (1, 2)]
        weapons = {"archer": {"lead_tech": "fletching"}, "skirmisher": {"lead": True}}
        w = World(g, slots, limit_s=120, systems={"projectiles": {"weapons": weapons}} if enable else {})
        self.addCleanup(audit, w)
        w.spawn(1, "town_center", (7, 9))
        w.spawn(2, "town_center", (35, 18))
        w.spawn(side, kind, (11.5, 9.5))
        seat = Seat(1, g.rows, {1: (7, 9), 2: (35, 18)})
        ai = HostController(script(body), seat, rules=w.rules, allow_approximate=approximate)
        ai(w.observe(1))
        return ai.goals[67], ai.goals[32 if enemy else 30], ai.state.approximations

    def test_same_condition_as_aiming_in_projectile_physics(self):
        for kind, techs, active in (("scout", ("fletching",), 0), ("archer", (), 0),
                                    ("archer", ("fletching",), 1), ("skirmisher", (), 1)):
            lead, count, _ = self.run_query(kind, techs)
            self.assertEqual((lead, count), (active, active))
        self.assertEqual(self.run_query("scout", (), enable=False)[:2], (0, 0))

    def test_never_reads_enemy_upgrades_or_ascribes_lead_to_an_unconfigured_profile(self):
        with self.assertRaisesRegex(ScriptError, "unknown-projectile-lead"):
            self.run_query("archer", (), enemy=True)
        a = self.run_query("archer", ("fletching",), enemy=True, approximate=True)
        b = self.run_query("archer", (), enemy=True, approximate=True)
        self.assertEqual(a, b)
        self.assertEqual(a[:2], (0, 0))
        self.assertIn("contact:unknown-projectile-lead", a[2])
        c = self.run_query("archer", ("fletching",), approximate=True, enable=False)
        self.assertEqual(c[:2], (0, 0))
        self.assertIn("object:no-projectile-model", c[2])
