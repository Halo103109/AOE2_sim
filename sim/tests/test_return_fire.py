"""A hostile release may interrupt an advancing archer, never replace its move."""
import os
from pathlib import Path
from unittest import TestCase, skipUnless

from sim import Grid, Slot, World, Order, converted
from sim.economy import audit
from sim.posture import PASSIVE, STAND
from tools.archer_contact import run


def events(world, unit, tag):
    return [e for e in world.events if e["actor"] == unit and e["event"] == tag]


class ReturnFire(TestCase):
    def check_pairs(self, pair=None):
        for task in ("idle", "patrol", "move", "rally"):
            for hostile in (False, True):
                results = []
                for enabled in (False, True):
                    a, b = (run(task, reverse=rev, opponent_fires=hostile, return_fire=enabled, pair=pair)
                            for rev in (False, True))
                    self.assertEqual(a, b | {"reverse": False})
                    results.append(a)
                old, new = results
                self.assertIsNone(old["response"])
                if task in ("move", "rally") and hostile:
                    self.assertLess(old["arrive"], old["lock"])
                    self.assertEqual(new["enemy_fired"], old["enemy_fired"])
                    self.assertLess(new["enemy_fired"], new["lock"])
                    self.assertLess(new["lock"], new["response"])
                    self.assertEqual(new["fire"], new["response"])
                    self.assertLess(new["fire"], new["outgoing"])
                    self.assertLess(new["outgoing"], new["arrive"])
                else:
                    self.assertEqual(old, new)

    def test_move_paid_rally_idle_and_patrol(self):
        self.check_pairs()

    @skipUnless(os.getenv("AOE2_TEST_PROFILES"), "needs verified Build 188329 conversion")
    def test_move_and_paid_rally_registered(self):
        self.check_pairs(converted.load("match", Path(os.environ["AOE2_TEST_PROFILES"])))

    @skipUnless(os.getenv("AOE2_TEST_PROFILES"), "needs verified Build 188329 conversion")
    def test_registered_ranged_units_react_before_arrival_in_both_directions(self):
        pair = converted.load("match", Path(os.environ["AOE2_TEST_PROFILES"]))

        def first_fire(kind, civ, reverse, enabled):
            face = -1 if reverse else 1

            def pos(x, y=16.5):
                return (48 - x if reverse else x, y)

            slots = [Slot(1, age=4, civ=civ, facing=face), Slot(2, age=4, civ=civ, facing=-face)]
            systems = dict(pair.options["systems"], posture={"return_fire": enabled})
            w = World(Grid.plain(48, 32), slots, hz=2, rules=pair.rules, systems=systems)
            w.spawn(1, "town_center", pos(5, 6))
            w.spawn(2, "town_center", pos(43, 24))
            actor = w.spawn(1, kind, pos(11.5))
            enemy = w.spawn(2, kind, pos(23.5))
            move = Order(actor, "move", point=pos(29.5))
            rows = w.issue({1: [move], 2: [Order(enemy, "stance", STAND)]})
            self.assertTrue(all(not r[2] for r in rows))
            for _ in range(50):
                w.step()
                if events(w, actor, "fire") or events(w, actor, "arrive"):
                    break
            audit(w)
            enter = events(w, enemy, "fire")[0]["tick"]
            if enabled:
                self.assertEqual(w.units[actor].order, move)
                self.assertFalse(events(w, actor, "arrive"))
                shot, = events(w, actor, "fire")
                self.assertEqual(shot["target"], enemy)
                self.assertEqual(events(w, actor, "move_return_fire")[0]["tick"], shot["tick"])
                self.assertLess(enter, shot["tick"])
                return enter, shot["tick"]
            self.assertFalse(events(w, actor, "fire"))
            return enter, events(w, actor, "arrive")[0]["tick"]

        for kind in ("id8", "id530", "skirmisher", "cavalry_archer"):
            civ = "mongols" if kind == "cavalry_archer" else "britons"
            with self.subTest(kind=kind):
                observed = []
                for reverse in (False, True):
                    control, arrive = first_fire(kind, civ, reverse, False)
                    incoming, reply = first_fire(kind, civ, reverse, True)
                    self.assertEqual(incoming, control)
                    self.assertLess(reply, arrive)
                    observed.append((control, arrive, reply))
                self.assertEqual(*observed)

    def field(self, *, unit="archer", goal=(29.5, 16.5), stance=None, source="archer"):
        w = World(Grid.plain(48, 32), [Slot(1), Slot(2)], hz=2,
                  systems={"posture": {"return_fire": True}, "timing": {}})
        self.addCleanup(audit, w)
        w.spawn(1, "town_center", (5, 6))
        w.spawn(2, "town_center", (43, 24))
        actor = w.spawn(1, unit, (17.5, 16.5))
        shooter = w.spawn(2, source, (20.0, 16.5) if source == "archer" else (27, 16))
        batch = {1: [Order(actor, "move", point=goal)]}
        if stance is not None:
            batch[1].append(Order(actor, "stance", stance))
        if source == "archer":
            batch[2] = [Order(shooter, "stance", STAND)]
        rows = w.issue(batch)
        self.assertTrue(all(not row[2] for row in rows))
        self.assertEqual(rows[0].serial, (1, 0))
        for _ in range(3):
            w.step()
            if events(w, shooter, "fire"):
                break
        self.assertEqual(events(w, shooter, "fire")[0]["target"], actor)
        return w, actor, shooter

    def test_one_release_preserves_path_serial_and_reload_across_fork(self):
        w, actor, source = self.field()
        handle = w.contact_id(1, source)
        self.assertEqual(w.systems.posture.replies, {actor: {handle}})
        self.assertNotEqual(handle, source)
        self.assertFalse(w.issue({2: [Order(source, "stance", PASSIVE)]})[0][2])
        a = w.units[actor]
        before = (a.order, a.path.copy(), a.path_goal, a.pos, w.commanded[actor])
        clone = w.fork()
        for game in (w, clone):
            for _ in range(2):
                game.step()
                u = game.units[actor]
                self.assertEqual((u.order, u.path, u.path_goal, u.pos, game.commanded[actor]), before)
            self.assertEqual(len(events(game, actor, "move_return_fire")), 1)
            self.assertEqual(events(game, actor, "fire")[0]["target"], source)
            self.assertGreater(u.ready, game.tick)
            self.assertFalse(game.systems.posture.replies)
            game.step()
            self.assertNotEqual(u.pos, before[3])
            self.assertEqual((u.focus, u.aiming, u.last_target), (0, 0, None))
            self.assertEqual(game.commanded[actor], (1, 0))
            for _ in range(45):
                game.step()
                if events(game, actor, "arrive"):
                    break
            self.assertEqual(u.pos, before[0].point)
            self.assertEqual(len(events(game, actor, "fire")), 1)
            self.assertTrue(events(game, actor, "damage"))
            audit(game)
        self.assertEqual(w.checksum(), clone.checksum())

    def test_retreat_passive_worker_melee_and_unseen_shooter(self):
        for kw in (dict(goal=(7.5, 16.5)), dict(stance=PASSIVE), dict(unit="villager"),
                   dict(unit="spearman"), dict(source="castle")):
            with self.subTest(**kw):
                w, actor, source = self.field(**kw)
                if kw.get("source") == "castle":
                    self.assertNotIn(source, w.players[1].visible)
                    self.assertFalse(w.systems.posture.replies)
                start = w.units[actor].pos
                for _ in range(2):
                    w.step()
                self.assertFalse(events(w, actor, "fire"))
                self.assertNotEqual(w.units[actor].pos, start)
                self.assertEqual(w.units[actor].order.verb, "move")

    def test_manual_replacement_passive_and_missing_source_cancel_windup(self):
        for changed in ("move", "passive", "retire"):
            w, actor, source = self.field()
            w.step()
            self.assertEqual(w.units[actor].aiming, source)
            if changed == "retire":
                batch = {2: [Order(source, "retire")]}
            elif changed == "passive":
                batch = {1: [Order(actor, "stance", PASSIVE)]}
            else:
                batch = {1: [Order(actor, "move", point=(5.5, 16.5))]}
            self.assertFalse(w.issue(batch)[0][2])
            for _ in range(3):
                w.step()
            self.assertFalse(events(w, actor, "fire"))
            self.assertFalse(w.systems.posture.replies)
            self.assertEqual(w.units[actor].focus, 0)

    def test_simultaneous_attackers_give_one_reply_then_movement(self):
        w = World(Grid.plain(48, 32), [Slot(1), Slot(2)], hz=2,
                  systems={"posture": {"return_fire": True}, "timing": {}})
        actor = w.spawn(1, "archer", (17.5, 16.5))
        near = w.spawn(2, "archer", (20.5, 16.5))
        far = w.spawn(2, "archer", (20, 18.5))
        move = Order(actor, "move", point=(29.5, 16.5))
        rows = w.issue({1: [move], 2: [Order(i, "stance", STAND) for i in (near, far)]})
        self.assertTrue(all(not r[2] for r in rows))
        for _ in range(2):
            w.step()
        self.assertEqual(w.systems.posture.replies, {actor: {w.contact_id(1, i) for i in (near, far)}})
        w.step()
        self.assertEqual(w.units[actor].aiming, near)
        w.step()
        self.assertFalse(w.systems.posture.replies)
        self.assertEqual([e["target"] for e in events(w, actor, "fire")], [near])
        before = w.units[actor].pos
        w.step()
        self.assertNotEqual(w.units[actor].pos, before)
        self.assertEqual(w.units[actor].order, move)
        self.assertEqual(w.commanded[actor], (1, 0))
        audit(w)

    def test_invalid_switch_and_cooldown(self):
        with self.assertRaises(ValueError):
            World(Grid.plain(32, 32), [Slot(1), Slot(2)], systems={"posture": {"return_fire": 1}})
        w, actor, source = self.field()
        a = w.units[actor]
        start = a.pos
        a.ready = w.tick + 8
        w.step()
        self.assertNotEqual(a.pos, start)
        self.assertFalse(events(w, actor, "fire"))
        self.assertFalse(w.systems.posture.replies)
