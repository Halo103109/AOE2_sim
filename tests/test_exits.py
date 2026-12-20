"""Use only public occupancy and own sight to change a decision."""
from dataclasses import replace
import unittest

from sim import Grid, Order, Slot, World
from sim.match import openings
from sim.settlement import Governor, Decisions


def policy(w, **flags):
    return Governor(
        w.grid.rows, w.rules, dict(openings(), siting=flags), "balanced", (16, 16), [(30, 30)], 100
    )


def crowded(*, jam=True, enabled=True):
    w = World(Grid.plain(40, 40), [Slot(1), Slot(2)], hz=2, trace=True)
    host = w.spawn(1, "town_center", (16, 16))
    group = [w.spawn(1, "villager", (13.5, y)) for y in (15.5, 16.5)]
    w.step({1: [Order(u, "board", host) for u in group]})
    if jam:
        for point in w.grid.around((16, 16), 1.75 + w.spec(w.units[host]).footprint / 2, "land"):
            w.spawn(1, "villager", point)
    return w, policy(w, clear_exits=enabled), host, group


def survey(*, hidden, enabled):
    w = World(Grid.plain(40, 40), [Slot(1, stock=(1000, 1000, 1000, 1000)), Slot(2)], trace=True)
    w.spawn(1, "villager", (11.5, 16.5))
    if hidden:
        w.resource("wood", (16.5, 15.5), 500)
    return w, policy(w, survey_building=enabled)


class SitingTests(unittest.TestCase):
    def test_two_openings_require_movement_and_the_next_observation(self):
        w, bot, host, crew = crowded()
        self.assertEqual(w.units[host].capacity_used, 2)
        batch = bot(w.observe(1))
        self.assertEqual([o.verb for o in batch], ["move", "move"])
        self.assertEqual(len(set(o.point for o in batch)), 2)
        self.assertTrue(all(o.actor not in crew for o in batch))
        self.assertEqual(w.units[host].capacity_used, 2)
        w.advance({1: batch}, until=w.time + 3)
        self.assertEqual(w.units[host].capacity_used, 2)
        self.assertEqual(bot(w.observe(1)), [Order(host, "unload")])
        w.advance({1: [Order(host, "unload")]}, until=w.time + 3)
        self.assertEqual(w.units[host].capacity_used, 0)
        self.assertTrue(all(not w.units[unit].inside for unit in crew))
        self.assertEqual(w.counts["rejected"], 0)

    def test_open_exit_immediate_and_disabled_control_has_original_behavior(self):
        for jam, enabled in ((False, True), (True, False)):
            w, bot, host, _ = crowded(jam=jam, enabled=enabled)
            batch = bot(w.observe(1))
            self.assertEqual(batch, [Order(host, "unload")])
            w.step({1: batch})
            self.assertEqual(w.counts["rejected"], int(jam))

    def test_never_reassign_cargo_or_workers_in_a_task(self):
        w, bot, host, crew = crowded()
        v = w.observe(1)
        own = []
        for u in v.own:
            if u.id == host or u.inside:
                own.append(u)
            elif u.id % 2:
                own.append(replace(u, cargo=1, cargo_kind="wood"))
            else:
                own.append(replace(u, order=Order(u.id, "gather", -1)))
        decision = Decisions(bot, replace(v, own=tuple(own)))
        decision.shelter()
        self.assertFalse(decision.sent)
        self.assertTrue(all(w.units[uid].inside for uid in crew))

    def test_danger_takes_priority_and_no_virtual_passenger(self):
        w, b, host, _ = crowded()
        w.spawn(2, "knight", (20.5, 16.5))
        self.assertFalse(any(o.verb in ("move", "unload") for o in b(w.observe(1))))
        other = World(Grid.plain(40, 40), [Slot(1), Slot(2)])
        other.spawn(1, "town_center", (16, 16), garrison=2)
        self.assertFalse(policy(other, clear_exits=True)(other.observe(1)))

    def test_unknown_tree_at_site_edge_cannot_affect_the_first_intent(self):
        worlds = [survey(hidden=h, enabled=True) for h in (False, True)]
        self.assertEqual(worlds[0][0].observe(1), worlds[1][0].observe(1))
        first = [b(w.observe(1)) for w, b in worlds]
        self.assertEqual(first[0], first[1])
        self.assertEqual(first[0][0].verb, "move")
        sites = []
        for (w, b), actions in zip(worlds, first):
            funds = w.observe(1).stock
            w.advance({1: actions}, until=3)
            self.assertEqual(w.observe(1).stock, funds)
            second = b(w.observe(1))
            self.assertEqual(second[0].verb, "build")
            sites.append(second[0].point)
            w.step({1: second})
            self.assertEqual(w.counts["foundation"], 1)
            self.assertEqual(w.counts["rejected"], 0)
        self.assertNotEqual(*sites)
        w, b = survey(hidden=True, enabled=False)
        w.step({1: b(w.observe(1))})
        self.assertEqual(w.counts["rejected"], 1)

    def test_validate_flags(self):
        w, _ = survey(hidden=False, enabled=False)
        for key in ("clear_exits", "survey_building"):
            self.assertRaises(ValueError, policy, w, **{key: 1})
