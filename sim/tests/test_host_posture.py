"""Compare public-world consequences, not just the PER registers."""
from copy import deepcopy
from unittest import TestCase

from sim import Grid, Order, Slot, World
from sim.economy import audit
from sim.per import Seat
from sim.per.host_controller import HostController
from sim.per.language import ScriptError
from sim.posture import Posture
from sim.tests.test_host_vm import script


class PostureTests(TestCase):
    def scene(self, kind="militia", *, enabled=True):
        grid = Grid.plain(50, 30)
        systems = {"posture": {"defensive_radius": 4}} if enabled else None
        w = World(grid, [Slot(1), Slot(2)], hz=2, systems=systems, limit_s=160)
        w.spawn(1, "town_center", (4, 4))
        w.spawn(2, "town_center", (43, 24))
        uid = w.spawn(1, kind, (14.5, 13.5))
        self.addCleanup(audit, w)
        return w, uid

    def ai(self, w, body, approx=False):
        return HostController(script("(defrule (true) => " + body + " (disable-self))"),
                              Seat(1, w.grid.rows, {1: (4, 4), 2: (43, 24)}),
                              rules=w.rules, allow_approximate=approx)

    def issue(self, w, *orders):
        self.assertEqual([r for _, _, r in w.issue({1: orders})], [""] * len(orders))

    def test_aggressive_chases_only_known_enemy_and_never_worker(self):
        w, a = self.scene()
        b = w.spawn(2, "villager", (18.5, 13.5))
        c = w.spawn(1, "villager", (17.5, 15.5))
        w.step()
        self.assertGreater(w.units[a].x, 14.5)
        self.assertEqual(w.units[c].pos, (17.5, 15.5))
        self.assertEqual(w.units[b].pos, (18.5, 13.5))
        for _ in range(12):
            w.step()
        self.assertLess(w.units[b].hp, w.spec(w.units[b]).hp)

    def test_defensive_leash_returns_after_target_leaves_area(self):
        w, a = self.scene()
        b = w.spawn(2, "villager", (17.5, 13.5))
        w.step({1: [Order(a, "stance", 1)]})
        self.assertGreater(w.units[a].x, 14.5)
        w.step({2: [Order(b, "move", point=(20.5, 13.5))]})
        for _ in range(12):
            w.step()
        self.assertIn(b, w.players[1].visible)
        self.assertAlmostEqual(w.units[a].x, 14.5)
        self.assertNotIn(a, w.systems.posture.anchors)

    def test_stand_ground_never_chases_fires_in_range_and_passive_obeys_attack(self):
        w, a = self.scene("archer")
        b = w.spawn(2, "villager", (20.5, 13.5))
        self.issue(w, Order(a, "stance", 2))
        for _ in range(6):
            w.step()
        self.assertEqual(w.units[a].pos, (14.5, 13.5))
        self.assertEqual(w.units[a].ready, 0)
        w.step({2: [Order(b, "move", point=(17.5, 13.5))]})
        for _ in range(9):
            w.step()
        self.assertEqual(w.units[a].pos, (14.5, 13.5))
        ready = w.units[a].ready
        self.assertGreater(ready, 0)
        self.issue(w, Order(a, "stance", 3))
        for _ in range(9):
            w.step()
        self.assertEqual(w.units[a].ready, ready)
        contact, = w.observe(1).visible
        self.assertFalse(hasattr(contact, "stance"))
        self.issue(w, Order(a, "attack", contact.id))
        for _ in range(3):
            w.step()
        self.assertGreater(w.units[a].ready, ready)

    def test_patrol_returns_survives_reissue_and_yields_to_explicit_move(self):
        w, a = self.scene()
        command = Order(a, "patrol", point=(17.5, 13.5))
        self.issue(w, command, Order(a, "stance", 3))
        for _ in range(8):
            w.step()
        self.assertEqual(w.systems.posture.routes[a], ((14.5, 13.5), True))
        twin = deepcopy(w)
        for _ in range(8):
            w.step({1: [command]})
            twin.step()
        self.assertEqual(w.units[a].pos, twin.units[a].pos)
        self.assertAlmostEqual(w.units[a].x, 14.5)
        self.assertFalse(w.systems.posture.routes[a][1])
        w.step({1: [Order(a, "move", point=(13.5, 13.5))]})
        self.assertNotIn(a, w.systems.posture.routes)
        for _ in range(10):
            w.step()
        self.assertEqual(w.units[a].order.verb, "idle")
        self.assertEqual(w.units[a].pos, (13.5, 13.5))
        self.assertEqual(w.systems.posture.stances[a], 3)

    def test_patrol_resumes_after_visible_threat_and_cleanup_on_retire(self):
        w, a = self.scene()
        b = w.spawn(2, "villager", (13.5, 13.5))
        w.step({1: [Order(a, "patrol", point=(22.5, 13.5))]})
        self.assertEqual(w.units[a].focus, b)
        w.step({2: [Order(b, "retire")]})
        for _ in range(5):
            w.step()
        self.assertGreater(w.units[a].x, 14.5)
        w.step({1: [Order(a, "stance", 1)]})
        w.step({1: [Order(a, "retire")]})
        self.assertEqual(w.systems.posture.state(), dict(stances=[], routes=[], anchors=[]))

    def test_stance_is_type_scoped_and_independent_of_local_search(self):
        w, a = self.scene("archer")
        b = w.spawn(1, "archer", (17.5, 13.5))
        c = w.spawn(1, "militia", (23.5, 13.5))
        ai = self.ai(w, """(up-full-reset-search) (up-find-local c: militia c: 1)
            (set-goal 71 3) (up-set-attack-stance archer c: stance-defensive)
            (up-set-attack-stance archer g: 71)""")
        orders = ai(w.observe(1))
        self.assertEqual(set(orders), {Order(a, "stance", 3), Order(b, "stance", 3)})
        self.issue(w, *orders)
        self.assertEqual({u.id: u.stance for u in w.observe(1).own if u.id in (a, b, c)},
                         {a: 3, b: 3, c: 0})

    def test_direct_stance_and_patrol_read_back_then_stop(self):
        w, a = self.scene("archer")
        select = """(up-full-reset-search) (up-find-local c: archer c: 1)
                 (up-set-target-object 1 c: 0)"""
        read = """(up-get-object-data object-data-attack-stance 71)
                 (up-get-object-data object-data-patrolling 72)"""
        ai = self.ai(w, select + """(set-goal 52 22) (set-goal 53 13)
                  (up-target-point 52 action-patrol -1 stance-stand-ground)""" + read)
        orders = ai(w.observe(1))
        self.assertEqual([o.verb for o in orders], ["patrol", "stance"])
        self.assertEqual((ai.goals[71], ai.goals[72]), (2, 1))
        self.issue(w, *orders)
        w.step()
        self.assertGreater(w.units[a].x, 14.5)
        for op, active in [("", 1), ("(up-target-point 0 action-stop -1 -1)", 0), ("", 0)]:
            ai = self.ai(w, select + op + read)
            orders = ai(w.observe(1))
            self.assertEqual((ai.goals[71], ai.goals[72]), (2, active))
            self.issue(w, *orders)

    def test_empty_remote_setting_and_delayed_patrol_stay_independent(self):
        from sim.cadence import CadenceConfig, CadencePolicy
        w, a = self.scene("archer")
        ai = self.ai(w, """(up-full-reset-search) (up-find-local c: archer c: 1)
            (set-goal 52 22) (set-goal 53 13)
            (up-target-point 52 action-patrol -1 stance-stand-ground)
            (up-target-point 52 action-patrol -1 stance-stand-ground)
            (up-target-objects 0 action-none -1 stance-no-attack)""")
        paced = CadencePolicy(ai, CadenceConfig(reaction_delay_s=.5))
        self.assertFalse(paced(w.observe(1)))
        w.step()
        orders = paced(w.observe(1))
        self.assertEqual({o.verb for o in orders}, {"patrol", "stance"})
        self.issue(w, *orders)
        self.assertEqual(w.systems.posture.stances[a], 3)
        self.assertEqual(w.units[a].order.verb, "patrol")

    def test_movement_keeps_passive_stance_at_destination(self):
        w, a = self.scene("archer")
        w.spawn(2, "villager", (19.5, 12.5))
        ai = self.ai(w, """(up-full-reset-search) (up-find-local c: archer c: 1)
            (set-goal 52 17) (set-goal 53 13)
            (up-target-point 52 action-move -1 stance-no-attack)
            (up-target-point 52 action-move -1 stance-no-attack)""")
        self.issue(w, *ai(w.observe(1)))
        for _ in range(20):
            w.step()
        self.assertEqual(w.units[a].ready, 0)
        self.assertEqual(w.units[a].order.verb, "idle")
        self.assertEqual(w.systems.posture.stance(w.units[a]), 3)

    def test_restart_rebuilds_patrol_and_stance_after_turn(self):
        from sim.match import Match, openings
        from sim.per import host_restart
        from sim.per.host_match import ScriptMatch
        from sim.tests.test_host_match import branching
        book = dict(openings(), systems={"posture": {}})
        base = ScriptMatch(Match(), {1: branching()}, humans=(2,), book=book)
        m = base.fork()
        scout = next(u for u in m.observe(2).own if u.kind == "scout")
        m.step({2: [Order(scout.id, "patrol", point=(46.5, 33.5)),
                    Order(scout.id, "stance", 3)]}, ticks=1)
        for _ in range(6):
            m.step({2: []})
        restored = host_restart.loads(base, host_restart.dumps(m))
        for _ in range(9):
            for world in (m, restored):
                world.step({2: []})
            self.assertEqual(m.observe(2), restored.observe(2))
        self.assertEqual(m.report(), restored.report())
        own = next(u for u in m.observe(2).own if u.id == scout.id)
        self.assertEqual((own.order.verb, own.stance), ("patrol", 3))

    def test_invalid_and_off_modes(self):
        for config in ({"radius": 5}, {"defensive_radius": False}, {"defensive_radius": 0}):
            with self.assertRaises(ValueError):
                Posture(config)
        w, a = self.scene("archer")
        v = w.spawn(1, "villager", (24.5, 17.5))
        for order in [Order(v, "stance", 1), Order(a, "stance", 4),
                      Order(a, "patrol", point=(-1, 8)), Order(a, "stance", True)]:
            self.assertTrue(w.issue({1: [order]})[0][2])
        self.assertEqual([x[-1] for x in w.issue({1: [Order(a, "stance", 1), Order(a, "stance", 2)]})],
                         ["conflict", "conflict"])
        self.assertEqual(w.systems.posture.stances, {})
        w, a = self.scene("archer", enabled=False)
        self.assertFalse(hasattr(w.observe(1).own[-1], "stance"))
        self.assertTrue(w.issue({1: [Order(a, "stance", 1)]})[0][2])
        cmd = """(up-full-reset-search) (up-find-local c: archer c: 1)
          (set-goal 52 22) (set-goal 53 13) (up-target-point 52 action-patrol -1 -1)"""
        with self.assertRaises(ScriptError):
            self.ai(w, cmd)(w.observe(1))
        self.assertEqual(self.ai(w, cmd, True)(w.observe(1))[0].verb, "assault")
