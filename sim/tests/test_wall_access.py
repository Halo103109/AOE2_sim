"""Own-wall isolation, admission and payment. These worlds use the public rules."""
from math import dist, floor
from unittest import TestCase

from sim import Grid, Order, Slot, World
from sim.combat import separation
from sim.economy import audit
from sim.native.command import CommandAPI
from sim.reach import wall_accessible


def enclosed(*, enabled=True, opening=False, mirror=False, hidden=False, position=(8.25, 9.25),
             beyond=False):
    config = {} if enabled is None else {"require_wall_access": enabled}
    world = World(Grid.plain(24, 22), [Slot(1, stock=(100, 100, 100, 10), age=2,
                                           facing=-1 if mirror else 1), Slot(2)],
                  hz=2, systems={"construction": config})

    def pos(x, y):
        return (24 - x if mirror else x, y)

    worker = world.spawn(1, "villager", pos(*position))
    for x, y in ((9, 9), (8, 8), (8, 10), (7, 9)):
        if not (opening and x == 7):
            world.spawn(1, "wall", pos(x+.5, y+.5))
    world.spawn(2, "villager", pos(21.5, 18.5))
    if hidden:
        world.spawn(2, "wall", pos(20.5, 19.5))
    # The original target is reachable within the isolated tile. One tile
    # farther west even the nearest corner is sqrt(2) - .25 away (> .9).
    return world, worker, Order(worker, "build", point=pos(6.5 if beyond else 7.5, 7.5), item="wall")


class WallAccess(TestCase):
    def admission(self, world, order):
        view = world.observe(1)
        return wall_accessible(world.grid.rows, world.rules, view.own, order.point, actor=order.actor)

    def test_old_behavior_reproduces_payment_then_block(self):
        def trace(flag):
            w, actor, order = enclosed(enabled=flag, beyond=True)
            self.assertFalse(self.admission(w, order))
            self.assertFalse(CommandAPI._outside(w, order))
            self.assertEqual(w.issue({1: [order]})[0][2], "")
            site = w.units[w.units[actor].order.target]
            before = site.builders_needed
            for _ in range(5):
                w.step()
            self.assertEqual(site.builders_needed, before)
            self.assertEqual(sum(e["event"] == "blocked" for e in w.events), 1)
            self.assertEqual(w.players[1].stock[3], 5)
            audit(w)
            return w
        implicit, explicit = trace(None), trace(False)
        # The raw settings remain part of the checksum, including an explicit False.
        self.assertNotEqual(implicit.checksum(), explicit.checksum())
        self.assertEqual(implicit.construction.state(), explicit.construction.state())
        self.assertEqual(implicit.events, explicit.events)
        self.assertEqual(implicit.units, explicit.units)
        for k in (1, 2):
            self.assertEqual(implicit.observe(k), explicit.observe(k))

    def test_known_enclosure_cannot_spend_or_replace_previous_order(self):
        for mirror in (False, True):
            w, worker, build = enclosed(mirror=mirror, beyond=True)
            self.assertFalse(self.admission(w, build))
            prior = Order(worker, "guard")
            self.assertEqual(w.issue({1: [prior]})[0][2], "")
            view = w.observe(1)
            self.assertEqual(CommandAPI._outside(w, build), "wall_access")
            result, = w.issue({1: [build]})
            self.assertEqual(result[2], "wall_unreachable")
            self.assertIsNone(result.serial)
            self.assertEqual(w.observe(1).commands, view.commands)
            self.assertEqual(w.units[worker].order, prior)
            self.assertEqual(w.observe(1).stock, view.stock)
            self.assertFalse(any(e["event"] == "foundation" for e in w.events))
            audit(w)

    def test_trapped_issuer_can_place_if_a_helper_can_build(self):
        w, worker, build = enclosed(beyond=True)
        helper = w.spawn(1, "villager", (7.5, 6.5))
        self.assertFalse(self.admission(w, build))
        self.assertTrue(wall_accessible(w.grid.rows, w.rules, w.observe(1).own, build.point))
        self.assertEqual(w.issue({1: [build]})[0][2], "")
        target = w.units[worker].order.target
        self.assertEqual(w.issue({1: [Order(helper, "finish", target)]})[0][2], "")
        for _ in range(w.units[target].builders_needed + 2):
            w.step()
        self.assertFalse(w.units[target].builders_needed)
        self.assertEqual(tuple(w.players[1].totals["spent"]), (0, 0, 0, 5))
        audit(w)

    def test_no_remaining_worker_can_finish_keeps_site_and_prior_order(self):
        w, worker, build = enclosed(beyond=True)
        helper = w.spawn(1, "villager", (7.5, 6.5))
        self.assertEqual(w.issue({1: [Order(helper, "build", point=build.point, item="wall")]})[0][2], "")
        target = w.units[helper].order.target
        w.kill(w.units[helper], 0)
        order = Order(worker, "finish", target)
        self.assertEqual(CommandAPI._outside(w, order), "wall_access")
        prior = w.observe(1)
        result, = w.issue({1: [order]})
        self.assertEqual(result[2], "wall_unreachable")
        self.assertIsNone(result.serial)
        self.assertEqual(w.observe(1), prior)
        self.assertEqual(w.observe(1).commands, prior.commands)
        self.assertEqual(w.players[1].stock[3], 5)
        self.assertGreater(w.units[target].builders_needed, 0)
        audit(w)

    def test_isolated_tile_has_a_reachable_corner_for_build_and_finish(self):
        # In the original enclosure, a manual move inside the very same
        # tile and a finish order work even with the old routing algorithm.
        for mirror in (False, True):
            for enabled in (False, True):
                for mode in ("manual", "build", "finish"):
                    with self.subTest(mirror=mirror, guard=enabled, mode=mode):
                        w, worker, order = enclosed(enabled=enabled, mirror=mirror)
                        self.assertTrue(self.admission(w, order))
                        u = w.units[worker]
                        start = u.pos
                        spec = w.spec(u)
                        self.assertEqual(w.issue({1: [order]})[0][2], "")
                        site = w.units[u.order.target]
                        self.assertFalse(w.grid.route(start, site.pos, "land", 1.3 + spec.radius))
                        self.assertGreater(separation(u, site, spec, w.spec(site)), .9)
                        finish = Order(worker, "finish", site.id)
                        if mode == "manual":
                            point = (15.95 if mirror else 8.05, 9.05)
                            move = Order(worker, "move", point=point)
                            self.assertEqual(w.issue({1: [move]})[0][2], "")
                        elif mode == "finish":
                            self.assertEqual(w.issue({1: [finish]})[0][2], "")
                        w.step()
                        self.assertEqual(site.builders_needed, 16)
                        self.assertEqual(tuple(map(floor, start)), tuple(map(floor, u.pos)))
                        self.assertTrue(w.grid.straight(start, u.pos, "land"))
                        self.assertLessEqual(dist(start, u.pos), spec.speed / w.hz)
                        self.assertLessEqual(separation(u, site, spec, w.spec(site)), .9)
                        if mode == "manual":
                            self.assertEqual(w.issue({1: [finish]})[0][2], "")
                        resume = w.fork()
                        for _ in range(16):
                            w.step()
                            resume.step()
                            self.assertEqual(w.checksum(), resume.checksum())
                        self.assertEqual([e["tick"] for e in w.events if e["event"] == "constructed"],
                                         [17])
                        self.assertEqual(tuple(w.players[1].totals["spent"]), (0, 0, 0, 5))
                        self.assertFalse(w.counts["blocked"])
                        audit(w)

    def test_worker_in_contact_needs_no_route_to_center(self):
        # The closest point in this isolated tile is outside the route's
        # stop circle. The worker is already in range of the square hit box.
        w, worker, build = enclosed(position=(8.02, 9.02))
        self.assertTrue(self.admission(w, build))
        self.assertEqual(w.issue({1: [build]})[0][2], "")
        target = w.units[worker].order.target
        for _ in range(w.units[target].builders_needed + 2):
            w.step()
        self.assertFalse(w.units[target].builders_needed)
        self.assertEqual(w.units[worker].pos, (8.02, 9.02))
        audit(w)

    def test_open_face_same_charge_completion_and_restore(self):
        for mirror in (False, True):
            w, worker, order = enclosed(opening=True, mirror=mirror)
            self.assertTrue(self.admission(w, order))
            self.assertEqual(w.issue({1: [order]})[0][2], "")
            target = w.units[worker].order.target
            w.step()
            other = w.fork()
            for _ in range(30):
                w.step()
                other.step()
                self.assertEqual(w.checksum(), other.checksum())
            self.assertEqual(w.players[1].stock[3], 5)
            self.assertFalse(w.units[target].builders_needed)
            self.assertEqual(sum(e["event"] == "constructed" for e in w.events), 1)
            audit(w)

    def test_hidden_structure_cannot_change_the_precheck(self):
        for opening, beyond in ((False, False), (False, True), (True, False)):
            left, _, a = enclosed(opening=opening, beyond=beyond)
            right, _, b = enclosed(opening=opening, beyond=beyond, hidden=True)
            self.assertEqual(left.observe(1), right.observe(1))
            self.assertEqual(self.admission(left, a), self.admission(right, b))
            self.assertEqual(left.issue({1: [a]}), right.issue({1: [b]}))
            self.assertEqual(left.observe(1), right.observe(1))

    def test_boolean_only_and_no_silent_default(self):
        with self.assertRaisesRegex(ValueError, "require_wall_access"):
            enclosed(enabled=1)
        on = enclosed()[0]
        off = enclosed(enabled=False)[0]
        self.assertNotEqual(on.checksum(), off.checksum())
