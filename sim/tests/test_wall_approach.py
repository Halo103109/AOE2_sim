"""One-cell walls: the terminal point, the actual work check and admission."""
from math import dist, floor
from unittest import TestCase

from sim import Grid, Order, Rules, Slot, World
from sim.combat import separation
from sim.economy import audit
from sim.reach import wall_access_reason, wall_accessible


def rules_for_test():
    data = Rules.load().export()
    data["types"]["villager"]["radius"] = .2
    data["types"]["palisade"] = dict(data["types"]["wall"], seconds=4, cost={"wood": 2})
    return Rules.from_dict(data)


RULES = rules_for_test()
CENTER = (9.5, 9.5)


def arena(enabled, *, facing=1):
    config = {} if enabled is None else {"require_wall_access": enabled}
    return World(Grid.plain(22, 20), [Slot(1, stock=(0, 20, 0, 20), age=2, facing=facing), Slot(2)],
                 hz=2, systems={"construction": config}, rules=RULES)


def surround(w, target, depth=1, gaps=()):
    for x in range(-depth, depth + 1):
        for y in range(-depth, depth + 1):
            if (x or y) and (x, y) not in gaps:
                w.spawn(1, "wall", (target[0] + x, target[1] + y))


def charge(w):
    return tuple(w.players[1].totals.get("spent", (0, 0, 0, 0)))


class WallApproach(TestCase):
    def test_both_axes_both_materials_and_guard_off_or_on(self):
        for enabled in (None, True):
            for item, due, ticks in (("wall", (0, 0, 0, 5), 16), ("palisade", (0, 2, 0, 0), 8)):
                offsets = []
                for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    with self.subTest(mode=enabled, item=item, direction=(dx, dy)):
                        w = arena(enabled, facing=dx or dy)
                        surround(w, CENTER)
                        start = (9.5 + 1.75 * dx, 9.5 + 1.75 * dy)
                        actor = w.spawn(1, "villager", start)
                        self.assertTrue(wall_accessible(w.grid.rows, RULES, w.observe(1).own,
                                                        CENTER, actor=actor))
                        result, = w.issue({1: [Order(actor, "build", point=CENTER, item=item)]})
                        self.assertEqual((result[2], result.serial, charge(w)), ("", (1, 0), due))
                        u = w.units[actor]
                        site = w.units[u.order.target]
                        w.step()
                        self.assertEqual(site.builders_needed, ticks)  # No work before arrival.
                        self.assertTrue(w.grid.allows(u.pos, "land"))
                        self.assertTrue(w.grid.straight(start, u.pos, "land"))
                        self.assertLessEqual(dist(start, u.pos), w.spec(u).speed / w.hz)
                        offset = dist(u.pos, CENTER)
                        self.assertGreater(offset, 1.5)
                        self.assertLess(offset, 1.500002)
                        self.assertLessEqual(separation(u, site, w.spec(u), w.spec(site)), .9)
                        offsets.append(offset)
                        resume = w.fork()
                        for _ in range(ticks):
                            w.step()
                            resume.step()
                            self.assertEqual(w.checksum(), resume.checksum())
                        self.assertEqual([e["tick"] for e in w.events if e["event"] == "constructed"],
                                         [ticks + 1])
                        self.assertFalse(w.counts["blocked"])
                        self.assertEqual(charge(w), due)
                        audit(w)
                self.assertEqual(len(set(offsets)), 1)

    def test_separation_is_still_the_work_gate(self):
        for distance, remaining in ((1.5999, 7), (1.6001, 8)):
            w = arena(False)
            surround(w, CENTER)
            actor = w.spawn(1, "villager", (9.5 + distance, 9.5))
            w.step({1: [Order(actor, "build", point=CENTER, item="palisade")]})
            self.assertEqual(w.units[w.units[actor].order.target].builders_needed, remaining)
            audit(w)

    def test_exact_contact_rounds_the_same_across_the_map(self):
        # Reflection across a binary exponent boundary changes the rounding
        # direction of the subtracted coordinates. No tile-size tolerance.
        for excess in (-1e-10, 0., 1e-10):
            remaining = []
            for face in (1, -1):
                cx = 20.5 if face == 1 else 75.5
                w = World(Grid.plain(96, 20), [Slot(1, stock=(0, 4, 0, 0), age=2, facing=face)],
                          hz=2, rules=RULES)
                worker = w.spawn(1, "villager", (cx + face * (1.6 + excess), 9.5))
                w.step({1: [Order(worker, "build", point=(cx, 9.5), item="palisade")]})
                remaining.append(w.units[w.units[worker].order.target].builders_needed)
                audit(w)
            self.assertEqual(remaining, [8, 8] if excess > 0 else [7, 7])

    def test_turn_to_reach_an_edge_but_keep_a_working_detour(self):
        for gap in (False, True):
            w = arena(True)
            surround(w, CENTER, gaps=((0, 1),) if gap else ())
            actor = w.spawn(1, "villager", (12.5, 10.5))
            result, = w.issue({1: [Order(actor, "build", point=CENTER, item="wall")]})
            self.assertFalse(result[2])
            w.observe(1)
            u = w.units[actor]
            ordinary = w.routes[1].route(u.pos, CENTER, "land", 1.5)
            self.assertEqual(bool(ordinary), gap)
            for _ in range(42):
                last = u.pos
                w.step()
                if w.tick == 1 and gap:
                    self.assertEqual(u.path, ordinary)
                self.assertTrue(w.grid.straight(last, u.pos, "land"))
                self.assertTrue(w.grid.allows(u.pos, "land"))
            self.assertFalse(w.counts["blocked"])
            self.assertEqual(w.constructed[1, "wall"], 1)
            audit(w)


def corridor(*, enabled=True, mirror=False, bypass=False, helper=False):
    facing = -1 if mirror else 1
    w = arena(enabled, facing=facing)
    cx, cy = (12.5 if mirror else 9.5), 9.5
    openings = [(facing, 0), (2 * facing, 0)]
    if bypass:
        openings.extend(((facing, -1), (2 * facing, -1)))
    surround(w, (cx, cy), 2, openings)
    first = w.spawn(1, "villager", (cx + 4 * facing, cy))
    second = w.spawn(1, "villager", (cx + 3 * facing, cy + 1))
    closer = w.spawn(1, "villager", (cx + facing, cy)) if helper else None
    return (w, Order(first, "build", point=(cx, cy), item="palisade"),
            Order(second, "build", point=(cx + 2 * facing, cy), item="wall"), closer)


class WallPlacement(TestCase):
    def test_last_opening_is_checked_in_the_actual_submission_order(self):
        for mirror in (False, True):
            for delay in (0, 2):
                with self.subTest(mirror=mirror, delay=delay):
                    w, first, second, _ = corridor(mirror=mirror)
                    prior = Order(second.actor, "guard")
                    self.assertEqual(w.issue({1: [prior]})[0].serial, (1, 0))
                    before = w.observe(1)
                    self.assertFalse(wall_access_reason(w.grid.rows, RULES, before.own, second.point,
                                                        placing=True))
                    if delay:
                        accepted, = w.issue({1: [first]})
                        for _ in range(delay):
                            w.step()
                        view = w.observe(1)
                        self.assertTrue(wall_accessible(w.grid.rows, RULES, view.own, second.point))
                        self.assertEqual(wall_access_reason(w.grid.rows, RULES, view.own, second.point,
                                                            placing=True), "wall_blocks_site")
                        refused, = w.issue({1: [second]})
                    else:
                        accepted, refused = w.issue({1: [first, second]})
                    self.assertEqual(accepted.serial, (1, 0))
                    self.assertEqual((refused[2], refused.serial), ("wall_blocks_site", None))
                    self.assertEqual(w.commanded[second.actor], (1, 0))
                    self.assertEqual(w.units[second.actor].order, prior)
                    self.assertEqual(charge(w), (0, 2, 0, 0))
                    self.assertEqual(w.counts["foundation"], 1)
                    for _ in range(25):
                        w.step()
                    self.assertEqual(w.constructed[1, "palisade"], 1)
                    self.assertEqual(charge(w), (0, 2, 0, 0))
                    audit(w)

    def test_order_reversal_protects_the_accepted_site(self):
        w, first, second, _ = corridor()
        accepted, refused = w.issue({1: [second, first]})
        self.assertEqual(accepted.serial, (1, 0))
        self.assertEqual((refused[2], refused.serial), ("wall_unreachable", None))
        self.assertEqual(charge(w), (0, 0, 0, 5))
        for _ in range(24):
            w.step()
        self.assertEqual(w.constructed[1, "wall"], 1)
        audit(w)

    def test_protection_is_opt_in_and_never_repays_a_site(self):
        for flag in (None, False):
            w, a, b, _ = corridor(enabled=flag)
            self.assertFalse(w.construction.require_wall_access)
            self.assertEqual([q[2] for q in w.issue({1: [a, b]})], ["", ""])
            for _ in range(28):
                w.step()
            self.assertTrue(w.units[w.units[a.actor].order.target].builders_needed)
            self.assertEqual(w.constructed[1, "wall"], 1)
            self.assertEqual(charge(w), (0, 2, 0, 5))
            audit(w)

    def test_helper_or_second_corridor_allows_both(self):
        for helper in (False, True):
            w, first, second, local = corridor(bypass=not helper, helper=helper)
            self.assertEqual([q[2] for q in w.issue({1: [first, second]})], ["", ""])
            if helper:
                target = w.units[first.actor].order.target
                self.assertFalse(w.issue({1: [Order(local, "finish", target)]})[0][2])
            for _ in range(38):
                w.step()
            self.assertEqual([w.constructed[1, k] for k in ("palisade", "wall")], [1, 1])
            self.assertEqual(charge(w), (0, 2, 0, 5))
            audit(w)

    def test_existing_inaccessible_site_is_not_a_global_veto(self):
        w = arena(True)
        surround(w, CENTER, depth=2)
        old = w.spawn(1, "wall", CENTER, foundation=True)
        worker = w.spawn(1, "villager", (13.5, 9.5))
        self.assertFalse(wall_accessible(w.grid.rows, RULES, w.observe(1).own, CENTER))
        order = Order(worker, "build", point=(14.5, 9.5), item="palisade")
        self.assertEqual(w.issue({1: [order]})[0][2], "")
        for _ in range(10):
            w.step()
        self.assertTrue(w.units[old].builders_needed)
        self.assertEqual(w.constructed[1, "palisade"], 1)
        audit(w)

    def test_after_completion_worker_must_vacate_the_next_tile(self):
        w, a, b, _ = corridor()
        self.assertFalse(w.issue({1: [a]})[0][2])
        for _ in range(20):
            w.step()
        builder = w.units[a.actor]
        self.assertEqual(w.constructed[1, "palisade"], 1)
        self.assertEqual(tuple(map(floor, builder.pos)), tuple(map(floor, b.point)))
        refused, = w.issue({1: [b]})
        self.assertEqual((refused[2], refused.serial), ("occupied", None))
        self.assertEqual(charge(w), (0, 2, 0, 0))
        self.assertFalse(w.issue({1: [Order(a.actor, "move", point=(13.5, 9.5))]})[0][2])
        for _ in range(9):
            w.step()
        self.assertFalse(w.issue({1: [b]})[0][2])
        for _ in range(24):
            w.step()
        self.assertEqual(w.constructed[1, "wall"], 1)
        self.assertEqual(charge(w), (0, 2, 0, 5))
        audit(w)
