"""Isolate new soldiers' idle acquisition from scripted attack orders."""
import os
from pathlib import Path
from unittest import TestCase, skipUnless

from sim import Grid, Order, Slot, World, converted
from sim.combat import can_fire
from sim.economy import audit
from sim.posture import PASSIVE, STAND


def events(w, actor, name):
    return [e for e in w.events if e["actor"] == actor and e["event"] == name]


class IdleDefense(TestCase):
    def test_paid_rally_finishes_move_before_acquisition(self):
        for enabled in (False, True):
            with self.subTest(posture=enabled):
                systems = {"construction": {}}
                if enabled:
                    systems["posture"] = {}
                w = World(Grid.plain(48, 32), [Slot(1, age=2, stock=(35, 25, 0, 0)), Slot(2)],
                          systems=systems, hz=2)
                w.spawn(1, "town_center", (5, 6))
                w.spawn(2, "town_center", (41, 24))
                b = w.spawn(1, "barracks", (10.5, 12.5))
                point = (20.5, 12.5)
                target = w.spawn(2, "villager", (21.25, 12.5))
                for order in (Order(b, "rally", point=point), Order(b, "train", item="spearman")):
                    receipt, = w.issue({1: [order]})
                    self.assertFalse(receipt[2])
                self.assertEqual(w.observe(1).stock, (0, 0, 0, 0))
                self.assertEqual(tuple(w.players[1].totals["spent"]), (35, 25, 0, 0))
                for _ in range(44):
                    w.step()
                trained, = events(w, b, "trained")
                uid = trained["target"]
                self.assertEqual((trained["tick"], trained["kind_name"]), (44, "spearman"))
                rally, = events(w, uid, "rallied")
                self.assertEqual((rally["verb"], w.units[uid].order.verb), ("move", "move"))
                for _ in range(48):
                    if w.units[uid].order.verb != "move":
                        break
                    w.step()
                arrival, = events(w, uid, "arrive")
                self.assertEqual(arrival["tick"], w.tick)
                self.assertEqual((w.units[uid].pos, w.units[uid].order.verb), (point, "idle"))
                self.assertIn(target, w.players[1].visible)
                self.assertFalse(events(w, uid, "fire"))
                twin = w.fork()
                for game in (w, twin):
                    for _ in range(16):
                        game.step()
                    audit(game)
                self.assertEqual(twin.checksum(), w.checksum())
                self.assertFalse(events(w, uid, "accepted"))
                self.assertEqual(bool(events(w, uid, "fire")), enabled)
                self.assertEqual(bool(events(w, uid, "damage")), enabled)
                if not enabled:
                    # A target-free guard is a positive control, not a policy.
                    self.assertFalse(w.issue({1: [Order(uid, "guard")]})[0][2])
                    for _ in range(16):
                        w.step()
                    audit(w)
                hit = events(w, uid, "damage")[0]
                self.assertGreater(hit["tick"], arrival["tick"])
                self.assertEqual(hit["target"], target)
                self.assertGreater(hit["damage"], 0)

    def scene(self, enabled, pair=None):
        systems = dict(pair.options["systems"]) if pair else {"construction": {}}
        self.assertFalse({"incoming", "building_guard", "posture"} & systems.keys())
        if enabled:
            systems["posture"] = {}
        slots = [Slot(i, age=4, civ="britons") if pair else Slot(i, age=3) for i in (1, 2)]
        w = World(Grid.plain(52, 32), slots, hz=2, rules=pair.rules if pair else None, systems=systems)
        for owner, point in ((1, (5, 6)), (2, (46, 24))):
            w.spawn(owner, pair.options["base"] if pair else "town_center", point)
        self.addCleanup(audit, w)
        return w

    def check_classes(self, pair=None):
        for actor, enemy in ((1, 2), (2, 1)):
            for kind in ("spearman", "crossbowman", "ram"):
                for enabled in (False, True):
                    with self.subTest(side=actor, unit=kind, posture=enabled):
                        w = self.scene(enabled, pair)
                        uid = w.spawn(actor, kind, (20.5, 13.5))
                        contact = w.spec(w.units[uid]).radius + w.players[enemy].types["villager"].radius
                        x = 23.5 if kind == "crossbowman" else 20.5 + contact
                        target = w.spawn(enemy, "villager", (x, 13.5))
                        w.observe(actor)
                        self.assertIn(target, w.players[actor].visible)
                        a, b = w.units[uid], w.units[target]
                        self.assertTrue(can_fire(a, b, w.spec(a), w.spec(b)))
                        for _ in range(20):
                            w.step()
                        self.assertFalse(events(w, uid, "accepted"))
                        self.assertEqual(bool(events(w, uid, "fire")), enabled)
                        hits = events(w, uid, "damage")
                        self.assertEqual(bool(hits), enabled)
                        if enabled:
                            self.assertEqual(hits[0]["target"], target)
                            self.assertGreater(hits[0]["damage"], 0)
                        self.assertEqual(a.pos, (20.5, 13.5))

    def test_in_range_both_sides(self):
        self.check_classes()

    @skipUnless(os.environ.get("AOE2_TEST_PROFILES"), "requires a local Build 188329 conversion")
    def test_registered_in_range_both_sides(self):
        self.check_classes(converted.load("match", Path(os.environ["AOE2_TEST_PROFILES"])))

    def test_stance_is_an_independent_setting_with_no_task_serial(self):
        w = self.scene(True)
        uid = w.spawn(1, "spearman", (20.5, 13.5))
        task = Order(uid, "move", point=(26.5, 13.5))
        primary, setting = w.issue({1: [task, Order(uid, "stance", PASSIVE)]})
        self.assertEqual((primary[2], primary.serial), ("", (1, 0)))
        self.assertEqual((setting[2], setting.serial), ("", None))
        w.step()
        update, = w.issue({1: [Order(uid, "stance", STAND)]})
        self.assertEqual((update[2], update.serial), ("", None))
        self.assertEqual(w.units[uid].order, task)
        self.assertEqual(w.systems.posture.stance(w.units[uid]), STAND)
        self.assertEqual(w.observe(1).commands, ((uid, 1, 0),))
        rejected, = w.issue({1: [Order(uid, "stance", 4)]})
        self.assertEqual((rejected[2], rejected.serial), ("invalid_stance", None))
        next_task, = w.issue({1: [Order(uid, "idle")]})
        self.assertEqual((next_task[2], next_task.serial), ("", (2, 1)))

    def test_worker_hidden_enemy_passive_and_stand_ground(self):
        for stance, x in ((None, 38.5), (PASSIVE, 21.25), (STAND, 23.5)):
            with self.subTest(stance=stance):
                w = self.scene(True)
                uid = w.spawn(1, "spearman", (20.5, 13.5))
                worker = w.spawn(1, "villager", (x, 14.25)) if stance is not None else None
                target = w.spawn(2, "villager", (x, 13.5))
                if stance is not None:
                    self.assertFalse(w.issue({1: [Order(uid, "stance", stance)]})[0][2])
                for _ in range(12):
                    w.step()
                self.assertEqual(target in w.players[1].visible, stance is not None)
                self.assertFalse(events(w, uid, "fire"))
                self.assertEqual(w.units[uid].pos, (20.5, 13.5))
                if worker:
                    self.assertFalse(events(w, worker, "fire"))
                    self.assertEqual(w.units[worker].pos, (x, 14.25))
