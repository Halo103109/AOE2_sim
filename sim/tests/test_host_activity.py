"""Object observations are tied to release and movement, never omniscient state."""
from copy import deepcopy
from unittest import TestCase

from sim import Grid, Order, Slot, World
from sim.economy import audit
from sim.per import Seat
from sim.per.host_catalog import Catalog
from sim.per.host_controller import HostController
from sim.per.language import ScriptError
from sim.tests.test_host_vm import script


class ActivityTests(TestCase):
    def setUp(self):
        self.g = Grid.plain(54, 36)
        self.starts = {1: (8, 10), 2: (44, 10), 3: (30, 30)}
        self.w = World(self.g, [Slot(k, stock=(600, 0, 0, 0)) for k in self.starts],
                       hz=4, limit_s=80, systems={"incoming": {}})
        self.addCleanup(audit, self.w)
        self.homes = {k: self.w.spawn(k, "town_center", pt) for k, pt in self.starts.items()}

    def ai(self, who, command, **opts):
        seat = Seat(who, self.g.rows, self.starts)
        return HostController(script("(defrule (true) => (up-full-reset-search) " + command + ")"),
                              seat, rules=self.w.rules, **opts)

    def target(self, actor, kind):
        w = self.w
        handle = next(obj.id for obj in w.observe(1).visible if obj.kind == kind)
        self.assertEqual(w.issue({1: [Order(actor, "attack", handle)]})[0][-1], "")

    def test_strikes_count_volley_releases_and_reset_on_new_focus(self):
        w = self.w
        actor = w.spawn(1, "castle", (22, 14))
        first = w.spawn(2, "knight", (26.5, 14.5))
        w.spawn(2, "scout", (26.5, 13.5))
        self.target(actor, "knight")
        ai = self.ai(1, """(up-find-local c: castle c: 1)
 (up-set-target-object 1 c: 0)
 (up-get-object-data object-data-attack-count 61)""")
        ai(w.observe(1))
        self.assertEqual(ai.goals[61], 0)
        hp = w.units[first].hp
        w.step()
        ai(w.observe(1))
        self.assertEqual(ai.goals[61], 1)
        self.assertEqual(w.units[first].hp, hp)
        self.assertFalse(w.observe(3).activity)
        view = w.observe(2)
        contact = next(u for u in view.visible if u.kind == "castle")
        self.assertIn((1, contact.id, 0, 1, 0), view.activity)
        self.assertNotEqual(actor, contact.id)
        branch = deepcopy(w)
        for _ in range(30):
            w.step()
            branch.step()
            ai(w.observe(1))
            if ai.goals[61] >= 2:
                break
        self.assertEqual(ai.goals[61], 2)
        self.assertEqual(w.checksum(), branch.checksum())
        self.target(actor, "scout")
        w.step()
        ai(w.observe(1))
        self.assertEqual(ai.goals[61], 0)
        self.assertFalse(w.observe(3).activity)

    def test_melee_strike_and_hidden_observer(self):
        w = self.w
        who = w.spawn(1, "scout", (20.5, 18.5))
        w.spawn(2, "knight", (21.2, 18.5))
        self.target(who, "knight")
        w.advance(until=1)
        self.assertFalse(w.observe(2).incoming)
        ai = self.ai(1, "(up-find-local c: scout-cavalry-line c: 1) "
                        "(up-set-target-object 1 c: 0) (up-get-object-data 79 64)")
        ai(w.observe(1))
        self.assertEqual(ai.goals[64], 1)
        self.assertFalse(w.observe(3).activity)
        enemy = self.ai(2, "(set-strategic-number sn-focus-player-number 1) "
                           "(up-find-remote c: scout-cavalry-line c: 1) "
                           "(up-set-target-object 2 c: 0) (up-get-object-data 79 65)",
                        allow_approximate=True)
        enemy(w.observe(2))
        self.assertEqual(enemy.goals[65], 1)
        self.assertIn("contact:visible-activity-only", enemy.state.approximations)

    def test_move_tick_and_private_progress(self):
        w = self.w
        worker = w.spawn(1, "villager", (12.5, 10.5))
        w.spawn(2, "scout", (12.5, 8.5))
        ai = self.ai(1, """(up-find-local c: villager c: 1)
 (up-set-target-object 1 c: 0)
 (up-get-object-data object-data-action-time 20)
 (up-get-object-data object-data-locked 21)
 (up-full-reset-search) (up-find-local c: town-center c: 1)
 (up-set-target-object 1 c: 0) (up-get-object-data 61 22)""")
        w.step({1: [Order(worker, "move", point=(16.5, 10.5)),
                    Order(self.homes[1], "train", item="villager")]})
        w.advance(until=5)
        ai(w.observe(1))
        self.assertTrue(0 < ai.goals[20] <= 5000)
        self.assertEqual(ai.goals[21], -2)
        self.assertEqual(ai.goals[22], 20)
        self.assertFalse(any(r[-1] for r in w.observe(2).activity))
        self.assertNotIn(self.homes[1], [r[1] for r in w.observe(2).activity])

    def test_blast_fields_are_paired_and_per_type(self):
        w = self.w
        w.spawn(1, "archer", (14.5, 12.5))
        info = dict(id=4, blast_radius100=125, blast_level=2)
        data = dict(schema="sim.catalog.index.v1", types={"archer": info,
                    "town_center": dict(id=109, blast_radius100=0, blast_level=0)}, techs={}, lines={})
        ai = self.ai(1, """(up-find-local c: archer c: 1) (up-set-target-object 1 c: 0)
 (up-get-object-data object-data-blast-radius 51) (up-get-object-data object-data-blast-level 52)
 (up-full-reset-search) (up-find-local c: town-center c: 1) (up-set-target-object 1 c: 0)
 (up-get-object-data 58 53) (up-get-object-data 59 54)""", catalog=Catalog(w.rules, data))
        ai(w.observe(1))
        self.assertEqual([ai.goals[i] for i in range(51, 55)], [125, 2, 0, 0])
        self.assertFalse(ai.state.approximations)
        for key, value in (("blast_level", None), ("blast_radius100", None),
                           ("blast_level", 256), ("blast_radius100", -1),
                           ("blast_level", True), ("blast_radius100", 1.1)):
            bad = deepcopy(data)
            if value is None:
                del bad["types"]["archer"][key]
            else:
                bad["types"]["archer"][key] = value
            with self.assertRaisesRegex(ScriptError, "blast"):
                Catalog(w.rules, bad)

    def test_graphic_frame_count_and_delay_are_not_reload(self):
        w = self.w
        w.spawn(1, "archer", (14.5, 12.5))
        info = dict(id=4, frame_delay=17, hero_flags=2)
        data = dict(schema="sim.catalog.index.v1", types={"archer": info}, techs={}, lines={})
        ai = self.ai(1, """(up-find-local c: archer c: 1) (up-set-target-object 1 c: 0)
 (up-get-object-data 74 30) (up-get-object-data 75 31) (up-get-object-data 76 32)
 (up-get-object-data 77 33) (up-get-object-data 78 34) (up-get-object-data 90 35)
 (up-get-object-data 54 36)""", catalog=Catalog(w.rules, data))
        ai(w.observe(1))
        self.assertEqual([ai.goals[i] for i in range(30, 35)], [2, 0, 0, 1, 17])
        self.assertAlmostEqual(ai.goals[35], w.rules.types["archer"].windup*1000, delta=1)
        self.assertNotEqual(ai.goals[36], ai.goals[35])
        for key in ("frame_delay", "hero_flags"):
            bad = deepcopy(data)
            bad["types"]["archer"][key] = -1
            with self.assertRaisesRegex(ScriptError, key):
                Catalog(w.rules, bad)
