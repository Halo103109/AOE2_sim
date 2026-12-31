"""Fixed defenses can resume guard after losing a designated target, only when opted in."""
from unittest import TestCase

from sim import Grid, Order, Slot, World
from sim.combat import can_fire, separation
from sim.posture import BuildingGuard


def field(enabled=True, **settings):
    systems = {"timing": {}, **settings}
    if enabled:
        systems["building_guard"] = {}
    return World(Grid.plain(32, 20), [Slot(1), Slot(2)], systems=systems, hz=4)


def shots(w, actor):
    return [(e["tick"], e["target"]) for e in w.events if e["event"] == "fire" and e["actor"] == actor]


class FixedDefense(TestCase):
    def attack(self, w, actor, target):
        handle = w.contact_id(1, target)
        self.assertIsNotNone(handle)
        self.assertEqual(tuple(w.issue({1: [Order(actor, "attack", handle)]})[0]), (1, actor, ""))

    def kill_first(self, enabled, kind="tower", crew=0, **systems):
        w = field(enabled, **systems)
        actor = w.spawn(1, kind, (6, 10), garrison=crew)
        a = w.spawn(2, "militia", (10.5, 10.5), hp=1)
        b = w.spawn(2, "militia", (11.5, 9.5))
        self.attack(w, actor, a)
        for _ in range(24):
            w.step()
            if a not in w.units:
                break
        self.assertNotIn(a, w.units)
        self.assertEqual(shots(w, actor), [(1, a)])
        self.assertEqual(w.units[actor].order, Order(actor, "attack", a))
        return w, actor, b

    def test_death_guard_and_new_shot_are_separate_ticks_with_existing_reload(self):
        for kind, crew in (("tower", 0), ("castle", 0), ("town_center", 3)):
            for enabled in (False, True):
                with self.subTest(kind=kind, enabled=enabled):
                    w, actor, b = self.kill_first(enabled, kind, crew)
                    lost, ready = w.tick, w.units[actor].ready
                    self.assertTrue(can_fire(w.units[actor], w.units[b], w.spec(w.units[actor]), w.spec(w.units[b])))
                    w.step()
                    self.assertEqual(w.units[actor].order.verb, "guard" if enabled else "idle")
                    self.assertEqual(w.units[actor].ready, ready)
                    self.assertEqual(len(shots(w, actor)), 1)
                    restored = [e for e in w.events if e["event"] == "guard_resumed"]
                    event = dict(event="guard_resumed", actor=actor, tick=lost+1)
                    self.assertEqual(restored, [event] if enabled else [])
                    for _ in range(20):
                        w.step()
                    later = shots(w, actor)[1:]
                    if enabled:
                        self.assertEqual(later[0], (max(lost + 2, ready), b))
                        self.assertTrue(any(e["event"] == "damage" and e["target"] == b and e["damage"] > 0
                                            for e in w.events))
                    else:
                        self.assertEqual(later, [])

    def test_replacement_and_explicit_stop_win_over_automatic_recovery(self):
        for stop in (False, True):
            w, actor, b = self.kill_first(True)
            if stop:
                w.step({1: [Order(actor, "idle")]})
            else:
                self.attack(w, actor, b)
            for _ in range(16):
                w.step()
            self.assertEqual(w.counts["guard_resumed"], 0)
            self.assertEqual([t for _, t in shots(w, actor)[1:]][:1], [] if stop else [b])

    def test_visible_target_outside_either_range_boundary_keeps_priority(self):
        for x in (7.5, 15.5):
            w = field()
            actor = w.spawn(1, "tower", (6, 10))
            a = w.spawn(2, "knight", (x, 10.5))
            w.spawn(2, "militia", (11.5, 9.5))
            self.attack(w, actor, a)
            u, v = w.units[actor], w.units[a]
            gap = separation(u, v, w.spec(u), w.spec(v))
            self.assertTrue(gap < w.spec(u).minimum if x < 10 else gap > w.spec(u).reach)
            for _ in range(24):
                w.step()
            self.assertEqual(u.order, Order(actor, "attack", a))
            self.assertEqual((w.counts["guard_resumed"], shots(w, actor)), (0, []))

    def test_visibility_loss_uses_the_same_fallback_without_tracking_the_fleeing_unit(self):
        w = field()
        actor = w.spawn(1, "tower", (6, 10))
        a = w.spawn(2, "knight", (15.5, 10.5))
        b = w.spawn(2, "militia", (11.5, 9.5))
        self.attack(w, actor, a)
        w.step({2: [Order(a, "move", point=(28.5, 10.5))]})
        for _ in range(40):
            if w.counts["guard_resumed"]:
                break
            w.step()
        self.assertIn(a, w.units)
        self.assertNotIn(a, w.players[1].visible)
        self.assertEqual(w.counts["guard_resumed"], 1)
        self.assertIsNone(w.units[actor].last_target)
        self.assertEqual(shots(w, actor), [])
        w.step()
        self.assertEqual(shots(w, actor), [(w.tick, b)])

    def test_no_autonomous_soldier_or_empty_town_center_fire(self):
        for kind, pos in (("archer", (6.5, 10.5)), ("town_center", (6, 10))):
            w = field()
            actor = w.spawn(1, kind, pos)
            a = w.spawn(2, "militia", (9.5, 10.5))
            w.spawn(2, "militia", (10.5, 10.5))
            self.attack(w, actor, a)
            w.kill(w.units[a], 0)
            for _ in range(24):
                w.step()
            self.assertEqual(w.counts["guard_resumed"], int(kind == "town_center"))
            self.assertEqual(shots(w, actor), [])

    def test_unfinished_foreign_id_and_settings_boundaries(self):
        with self.assertRaises(ValueError):
            field(False, building_guard={"radius": 9})
        w = field()
        for name, incomplete in (("tower", True), ("tower", False), ("house", False)):
            actor = w.spawn(1, name, (6, 4 + len(w.units) * 5), foundation=incomplete)
            u = w.units[actor]
            for target in (-1, 0, 5):
                u.assign(Order(actor, "attack", target))
                self.assertEqual(BuildingGuard.resumes(u, w.spec(u)),
                                 bool(name == "tower" and not incomplete and target > 0))
