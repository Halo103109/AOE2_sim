"""Self-only attack observations. Public-ids and timer semantics through PER."""
from dataclasses import replace
from unittest import TestCase

from sim import Grid, Slot, Order, World
from sim.per import Seat
from sim.per.host_controller import HostController
from sim.per.language import ScriptError
from sim.tests.test_host_vm import script


TOWN = """
(defrule (true) => (set-goal 31 0))
(defrule (town-under-attack) => (set-goal 31 1))
"""
LATEST = "(defrule (true) => (up-get-threat-data 51 52 53 54))"


class ThreatTests(TestCase):
    def scene(self, distance=5.5, *, mode="damage", with_herd=False, fatal=False):
        g = Grid.plain(43, 37)
        starts = {7: (8, 9), 5: (32, 30), 9: (8, 30)}
        self.seat = Seat(7, g.rows, starts, numbers={1: 7, 2: 9, 3: 5})
        opts = {"incoming": {"threats": mode}} if mode else {"incoming": {}}
        if with_herd:
            opts.update(harvest={}, livestock={"capture_radius": 3, "speed": 1})
        w = World(g, [Slot(i) for i in starts], hz=4, limit_s=60, systems=opts)
        for i in starts:
            w.spawn(i, "town_center", starts[i])
        self.victim = w.spawn(7, "archer", (24-distance, 15.5), hp=1 if fatal else None)
        actor = w.spawn(5, "tower", (24, 15))
        handle = next(u.id for u in w.observe(5).visible if u.kind == "archer")
        self.assertEqual(w.issue({5: [Order(actor, "attack", handle)]}), ((5, actor, ""),))
        return w

    def ai(self, w, text=TOWN, *, loose=False, radius=20):
        command = f"(defrule (true) => (set-strategic-number sn-maximum-town-size {radius}))"
        return HostController(script(command + text), self.seat, rules=w.rules, allow_approximate=loose)

    def test_visible_fatal_hit_latches_location_and_returns_classes_in_ms(self):
        for herd in (False, True):
            w = self.scene(fatal=True, with_herd=herd)
            ai = self.ai(w, TOWN+"(defrule (town-under-attack) => (up-get-threat-data 51 52 53 54))")
            ai(w.observe(7))
            self.assertEqual(ai.goals[31], 0)
            for _ in range(16):
                w.step()
                if self.victim not in w.units:
                    break
            self.assertNotIn(self.victim, w.units)
            branch = w.fork()
            w.step()
            branch.step()
            self.assertEqual(w.checksum(), branch.checksum())
            view = w.observe(7)
            self.assertEqual(view.threats, ((w.tick-1, 5, "tower", "archer", (18.5, 15.5), self.victim),))
            self.assertFalse(w.observe(5).threats or w.observe(9).threats)
            self.assertFalse(ai(view))
            self.assertEqual(ai.goals[31], 1)
            self.assertEqual([ai.goals[k] for k in range(51, 55)], [250, 3, 952, 900])
            self.assertFalse(ai.state.approximations)
            w.advance(until=w.tick+39)
            ai(w.observe(7))
            self.assertEqual(ai.goals[31], 0)
            self.assertEqual(w.observe(7).threats, view.threats)  # absolute last record remains available

    def test_hidden_shooter_is_redacted_even_when_damage_is_fatal(self):
        w = self.scene(8.5, fatal=True)
        ai = self.ai(w, TOWN)
        ai(w.observe(7))
        while self.victim in w.units and w.tick < 20:
            w.step()
        v = w.observe(7)
        self.assertFalse(v.visible or v.incoming)
        self.assertEqual(v.threats, ((w.tick, -1, "", "archer", (15.5, 15.5), self.victim),))
        ai(v)
        self.assertEqual(ai.goals[31], 1)
        with self.assertRaisesRegex(ScriptError, "threat:unseen-source"):
            self.ai(w, LATEST)(v)
        diagnostic = self.ai(w, LATEST, loose=True)
        diagnostic(v)
        self.assertEqual([diagnostic.goals[i] for i in range(51, 55)], [0, -1, -1, 900])
        limited = self.ai(w, "(defrule (true) => (up-get-threat-data 51 0 0 54))")
        limited(v)
        self.assertEqual(limited.goals[54], 900)

    def test_derives_town_and_latest_attack_independently(self):
        w = self.scene()
        ai = self.ai(w, TOWN+LATEST, radius=6, loose=True)
        v = w.observe(7)
        ai(v)
        self.assertEqual(ai.goals[51], -1)
        self.assertIn("threat:no-history", ai.state.approximations)
        rows = ((2, 5, "tower", "archer", (9, 9), 1), (3, 9, "scout", "villager", (26, 20), 2))
        ai(replace(v, tick=4, threats=rows))
        self.assertEqual(ai.goals[31], 1)
        self.assertEqual([ai.goals[i] for i in range(51, 55)], [250, 2, 947, 904])
        ai(replace(v, tick=10, threats=rows))
        self.assertIn("threat:town-window", ai.state.approximations)
        ai(replace(v, tick=42, threats=rows))
        self.assertEqual(ai.goals[31], 0)
        self.assertEqual(ai.goals[51], 9750)
        # An out-of-town attack must stay out after a later radius change.
        other = self.ai(w, TOWN, radius=6)
        other(v)
        other(replace(v, tick=4, threats=rows[1:]))
        self.assertEqual(other.goals[31], 0)
        other.state.strategic[74] = 40
        other(replace(v, tick=5, threats=rows[1:]))
        self.assertEqual(other.goals[31], 0)

    def test_launch_and_damage_are_separate_assumptions(self):
        w, alt = self.scene(mode="release"), self.scene()
        w.step()
        alt.step()
        self.assertFalse(alt.observe(7).threats)
        self.assertEqual(w.observe(7).threats[0][0], 1)
        self.assertNotEqual(w.checksum(), alt.checksum())
        w = self.scene(mode=None)
        self.assertFalse(hasattr(w.observe(7), "threats"))
        with self.assertRaisesRegex(ScriptError, "threat:observed-damage-only"):
            self.ai(w)(w.observe(7))
        with self.assertRaises(ValueError):
            self.scene(mode="auto")

    def test_object_timer_survives_legacy_damage_inference(self):
        w = self.scene(mode=None)
        ai = self.ai(w, """
            (defrule (true) =>
              (up-full-reset-search)
              (up-find-local c: town-center c: 1)
              (up-set-target-object 1 c: 0)
              (up-get-object-data 36 71)
              (up-find-local c: archer c: 1)
              (up-set-target-object 1 c: 1)
              (up-get-object-data 36 72)
              (up-get-object-data 35 73))"""+LATEST, loose=True)
        before = w.observe(7)
        ai(before)
        hurt = tuple(replace(u, hp=u.hp-1) for u in before.own)
        ai(replace(before, own=hurt, tick=1))
        self.assertEqual([ai.goals[i] for i in range(71, 74)], [60, 0, 1])
        ai(replace(before, own=hurt, tick=5))
        self.assertEqual([ai.goals[i] for i in range(71, 74)], [59, 0, 1])
        self.assertEqual([ai.goals[i] for i in range(51, 55)], [1000, -1, -1, 900])
        self.assertIn("threat:observed-damage-only", ai.state.approximations)

    def test_visible_resource_cell_is_not_a_trainable_class(self):
        w = self.scene()
        w.resource("wood", (11.5, 11.5), 200)
        w.step()
        ai = self.ai(w, """
            (defrule (true) => (set-goal 60 11) (set-goal 61 11))
            (defrule (up-point-contains 60 c: 915) => (set-goal 65 1))
            (defrule (up-point-contains 60 c: 349) => (set-goal 66 1))
            (defrule (up-point-contains 60 c: 932) => (set-goal 67 1))""")
        ai(w.observe(7))
        self.assertEqual([ai.goals.get(i, 0) for i in range(65, 68)], [1, 1, 0])
        self.assertFalse(ai.state.approximations)
