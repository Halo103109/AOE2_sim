"""World-level acceptance for garrison entry/exit and volley fire linkage.

All boarding, unloading, and combat run through real World.issue/step calls.
"""
from __future__ import annotations

import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.economy import audit
from sim.projectiles import Flight

RULES = Rules.load()


def events(w, kind, *, actor=None):
    return [e for e in w.events if e["event"] == kind and (actor is None or e["actor"] == actor)]


def ok(w, owner, *orders):
    for seat, _, reason in w.issue({owner: list(orders)}):
        assert seat == owner and reason == "", (seat, reason)


def step_until(w, pred, limit=40):
    for _ in range(limit):
        if pred():
            return
        w.step()
    raise AssertionError("condition not reached within tick budget")


def fire_n(w, actor, n):
    step_until(w, lambda: len(events(w, "fire", actor=actor)) == n)
    return events(w, "fire", actor=actor)[-1]["shots"]


def reconcile(tc, w, shooter, target, hp0, *, missiles=False):
    step_until(w, lambda: not w.shots)
    fires = events(w, "fire", actor=shooter)
    fired = sum(e["shots"] for e in fires)
    damages, misses = events(w, "damage", actor=shooter), events(w, "miss", actor=shooter)
    tc.assertEqual(fired, len(damages) + len(misses))
    if shooter in w.units:
        tc.assertEqual(w.units[shooter].shot_no, fired)
    hp_now = w.units[target].hp if target in w.units else 0
    tc.assertEqual(sum(e["damage"] for e in damages if e["target"] == target), hp0 - hp_now)
    if missiles:
        launches, impacts = events(w, "launch", actor=shooter), events(w, "impact", actor=shooter)
        tc.assertEqual((len(launches), len(impacts)), (fired, fired))
        tc.assertEqual({e["missile"] for e in launches}, {e["missile"] for e in impacts})
        tc.assertEqual(sum(1 for e in impacts if e["result"] == "hit"), len(damages))
    audit(w)
    return [e["shots"] for e in fires]


class VolleyWorldTests(unittest.TestCase):
    def test_composition_weights_cap_and_midflight_freeze(self):
        cfg = {"volley": {"weapons": {"tower": {
            "every": 2, "max_extra": 2,
            "weights": {"archer": 2, "villager": 1}, "anonymous": 1,
        }}}}
        w = World(Grid.plain(32, 24), [Slot(3, age=3), Slot(8, age=3)],
                  rules=RULES, hz=4, seed=11, systems=cfg)
        tower, ram = w.spawn(3, "tower", (10, 10)), w.spawn(8, "ram", (16.5, 10))
        hp0 = w.units[ram].hp
        mil, vil = w.spawn(3, "militia", (8.5, 10)), w.spawn(3, "villager", (8.5, 11))
        a1, a2, a3 = (w.spawn(3, "archer", p) for p in ((10, 8.5), (11.5, 8.5), (10, 11.5)))

        def midflight(n, expected_shots, orders, cap, dmg_after):
            self.assertEqual(fire_n(w, tower, n), expected_shots)
            ok(w, 3, *orders)
            if any(o.verb == "board" for o in orders):
                w.step()
            self.assertEqual((w.units[tower].capacity_used, len(w.shots)), (cap, expected_shots))
            step_until(w, lambda: not w.shots)
            self.assertEqual(len(events(w, "damage", actor=tower)), dmg_after)

        # V1 empty(1)->board militia(0)+villager(1); V2(1)->board archer(2); V3(2)->board 2 archers;
        # V4 capped at max_extra=2(3)->unload mid-flight; V5 empty again(1).
        midflight(1, 1, (Order(mil, "board", tower), Order(vil, "board", tower)), 2, 1)
        midflight(2, 1, (Order(a1, "board", tower),), 3, 2)
        midflight(3, 2, (Order(a2, "board", tower), Order(a3, "board", tower)), 5, 4)
        midflight(4, 3, (Order(tower, "unload"),), 0, 7)
        self.assertEqual(fire_n(w, tower, 5), 1)
        self.assertEqual(reconcile(self, w, tower, ram, hp0), [1, 1, 2, 3, 1])

    def test_mixed_anonymous_and_real_with_projectiles_and_replay(self):
        cfg = {"volley": {"weapons": {"tower": {
                   "every": 2, "max_extra": 4,
                   "weights": {"archer": 2, "villager": 1}, "anonymous": 1}}},
               "projectiles": {"weapons": {"tower": {"mode": "line"}}}, "timing": {}}
        slots = [Slot(4, 1, age=3), Slot(7, 1, age=3), Slot(11, 2, age=3)]
        w = World(Grid.plain(32, 24), slots, rules=RULES, hz=4, seed=19, systems=cfg)
        tower, ram = w.spawn(4, "tower", (10, 10), garrison=2), w.spawn(11, "ram", (16.5, 10))
        hp0 = w.units[ram].hp
        a1, a2 = w.spawn(4, "archer", (8.5, 10)), w.spawn(4, "archer", (8.5, 11))

        # V1: 2 anonymous*1//2 -> 2 flights; board 2 archers mid-flight (no double count).
        self.assertEqual(fire_n(w, tower, 1), 2)
        self.assertTrue(len(w.shots) == 2 and all(isinstance(s, Flight) for s in w.shots))
        ok(w, 4, Order(a1, "board", tower), Order(a2, "board", tower))
        w.step()
        self.assertEqual((w.units[tower].capacity_used, len(w.shots)), (4, 2))
        step_until(w, lambda: not w.shots)
        self.assertEqual(len(events(w, "impact", actor=tower)), 2)

        # V2: 2 anon(2) + 2 archers(4) = 6//2 -> 4 flights; fork & unload mid-flight.
        self.assertEqual(fire_n(w, tower, 2), 4)
        fork = w.fork()
        for ww in (w, fork):
            ok(ww, 4, Order(tower, "unload"))
            self.assertEqual((ww.units[tower].capacity_used, len(ww.shots)), (2, 4))
            self.assertEqual(ww.issue({4: [Order(tower, "unload")]}), ((4, tower, "no_landing"),))
            self.assertEqual(fire_n(ww, tower, 3), 2)
        self.assertEqual(reconcile(self, w, tower, ram, hp0, missiles=True), [2, 4, 2])
        self.assertEqual(reconcile(self, fork, tower, ram, hp0, missiles=True), [2, 4, 2])
        self.assertEqual((w.checksum(), w.events, w.streams), (fork.checksum(), fork.events, {}))

    def test_multiplayer_teammate_boundaries_and_default_weights(self):
        cfg = {"volley": {"weapons": {"tower": {"every": 1, "max_extra": 2}}},
               "projectiles": {"weapons": {"tower": {"mode": "line"}}}}
        slots = [Slot(2, 1, age=3), Slot(5, 1, age=3), Slot(9, 2, age=3), Slot(13, 3, age=3)]
        w = World(Grid.plain(36, 24), slots, rules=RULES, hz=4, seed=5, systems=cfg)
        t2, t13 = w.spawn(2, "tower", (10, 10)), w.spawn(13, "tower", (24, 10), garrison=2)
        own = [w.spawn(2, k, (8.5, 9 + i)) for i, k in enumerate(("militia", "villager", "archer"))]
        ally, ram9 = w.spawn(5, "archer", (13, 10)), w.spawn(9, "ram", (17, 10))
        hp9 = w.units[ram9].hp

        # Teammates and enemies cannot board or unload another seat's building.
        self.assertEqual(w.issue({5: [Order(ally, "board", t2)]}), ((5, ally, "unavailable"),))
        self.assertEqual(w.issue({5: [Order(t2, "unload")]}), ((5, t2, "unavailable"),))
        self.assertEqual(w.issue({9: [Order(ram9, "board", t2)]}), ((9, ram9, "unavailable"),))
        self.assertEqual(w.units[t2].capacity_used, 0)

        # Default weights=None -> weight 1 per occupant, capped at max_extra=2 -> 1+2=3 shots.
        ok(w, 2, *(Order(u, "board", t2) for u in own))
        step_until(w, lambda: events(w, "fire", actor=t2) and events(w, "fire", actor=t13))
        step_until(w, lambda: not w.shots)
        self.assertEqual((events(w, "fire", actor=t2)[0]["shots"],
                          events(w, "fire", actor=t13)[0]["shots"]), (3, 3))
        self.assertEqual(w.units[ally].hp, RULES.types["archer"].hp)
        self.assertFalse([e for e in events(w, "damage") if e["target"] == ally])
        self.assertEqual(sum(e["damage"] for e in events(w, "damage") if e["target"] == ram9),
                         hp9 - w.units[ram9].hp)
        audit(w)

    def test_naval_dock_needs_crew_midflight_unload_and_miss_reconcile(self):
        cfg = {"volley": {"weapons": {"dock": {
                   "every": 2, "max_extra": 3,
                   "weights": {"galley": 3, "fishing_ship": 1}, "anonymous": 1}}},
               "projectiles": {"weapons": {"dock": {"mode": "line"}}}}
        w = World(Grid.plain(32, 24, water_y=10), [Slot(4, age=3), Slot(9, age=3)],
                  rules=RULES, hz=4, seed=23, systems=cfg)
        dock = w.spawn(4, "dock", (10.5, 11.5))
        fisher, galley = w.spawn(4, "fishing_ship", (8.5, 11.5)), w.spawn(4, "galley", (10.5, 13.5))
        shore, enemy = w.spawn(4, "archer", (10.5, 8.5)), w.spawn(9, "galley", (17.5, 11.5))
        hp0 = w.units[enemy].hp

        self.assertEqual(w.issue({4: [Order(shore, "board", dock)]}), ((4, shore, "cannot_board"),))
        self.assertEqual(w.issue({4: [Order(dock, "unload")]}), ((4, dock, "no_landing"),))
        w.advance(until=w.time + 2.5)
        self.assertFalse(events(w, "fire", actor=dock))

        # Board fisher (weight 1 -> 1 shot); board galley (+3) mid-flight.
        ok(w, 4, Order(fisher, "board", dock))
        self.assertEqual(fire_n(w, dock, 1), 1)
        ok(w, 4, Order(galley, "board", dock))
        w.step()
        self.assertEqual((w.units[dock].capacity_used, len(w.shots)), (2, 1))
        step_until(w, lambda: not w.shots)

        # V2: 1+3=4//2 -> 3 flights; unload mid-flight & enemy dodges -> 3 misses reconciled.
        self.assertEqual(fire_n(w, dock, 2), 3)
        ok(w, 4, Order(dock, "unload"))
        ok(w, 9, Order(enemy, "move", point=(17.5, 22.5)))
        self.assertEqual((w.units[dock].capacity_used, len(w.shots)), (0, 3))
        self.assertEqual((w.units[fisher].inside, w.units[galley].inside), (0, 0))
        self.assertEqual(reconcile(self, w, dock, enemy, hp0, missiles=True), [1, 3])
        self.assertEqual(len(events(w, "miss", actor=dock)), 3)
        w.advance(until=w.time + 3.0)
        self.assertEqual(len(events(w, "fire", actor=dock)), 2)

    def test_degradation_failures_unconfigured_and_legacy_defaults(self):
        def legacy(systems):
            w = World(Grid.plain(28, 20), [Slot(5, age=3), Slot(9, age=3)],
                      rules=RULES, hz=4, seed=7, systems=systems)
            t, _ = w.spawn(5, "tower", (10, 10)), w.spawn(9, "ram", (16.5, 10))
            ok(w, 5, Order(w.spawn(5, "villager", (8.5, 10)), "board", t),
               Order(w.spawn(5, "villager", (8.5, 11)), "board", t))
            self.assertEqual(fire_n(w, t, 1), 2)                       # old rule: 1 + 2//2
            step_until(w, lambda: not w.shots)
            return w

        w_none, w_empty = legacy(None), legacy({})
        self.assertEqual((w_none.checksum(), w_none.events, w_none.streams),
                         (w_empty.checksum(), w_empty.events, w_empty.streams))

        cfg = {"volley": {"weapons": {"tower": {
            "base": 0, "every": 2, "max_extra": 2, "weights": {"archer": 2, "villager": 1}}}}}
        w = World(Grid.plain(36, 24), [Slot(6, age=3), Slot(10, age=3)],
                  rules=RULES, hz=4, seed=3, systems=cfg)
        t, castle = w.spawn(6, "tower", (10, 10)), w.spawn(6, "castle", (10, 17), garrison=4)
        found, house = w.spawn(6, "tower", (5, 10), foundation=True), w.spawn(6, "house", (5, 16))
        full = w.spawn(6, "tower", (5, 5), garrison=4)
        ram, ram_c = w.spawn(10, "ram", (16.5, 10)), w.spawn(10, "ram", (17, 17))
        vil, arc = w.spawn(6, "villager", (8.5, 10)), w.spawn(6, "archer", (8.5, 11))
        r1, r2 = w.spawn(6, "villager", (3.5, 5)), w.spawn(6, "villager", (3.5, 6))

        self.assertEqual(w.issue({6: [Order(vil, "board", found)]}), ((6, vil, "cannot_board"),))
        self.assertEqual(w.issue({6: [Order(house, "unload")]}), ((6, house, "not_a_carrier"),))
        self.assertEqual(w.issue({6: [Order(t, "unload", point=(20, 20))]}), ((6, t, "too_far"),))
        ok(w, 6, Order(r1, "board", full), Order(r2, "board", full), Order(vil, "board", t))
        w.step()
        self.assertEqual((w.units[full].capacity_used, len(events(w, "full"))), (5, 1))
        extra = r2 if w.units[r2].inside == 0 else r1
        self.assertEqual(w.issue({6: [Order(extra, "board", full)]}), ((6, extra, "cannot_board"),))

        w.advance(until=w.time + 2.5)
        self.assertFalse(events(w, "fire", actor=t))                   # base=0, weight 1 < 2
        self.assertEqual(events(w, "fire", actor=castle)[0]["shots"], 7)  # unconfigured 5 + 4//2

        ok(w, 6, Order(arc, "board", t))
        self.assertEqual(fire_n(w, t, 1), 1)
        w.kill(w.units[t], ram)                                        # destroyed mid-flight
        self.assertEqual((w.units[vil].inside, w.units[arc].inside), (0, 0))
        self.assertEqual(reconcile(self, w, t, ram, RULES.types["ram"].hp), [1])
        self.assertGreater(RULES.types["ram"].hp, w.units[ram_c].hp)

        for bad in ({"weapons": {"ghost": {"every": 1, "max_extra": 1}}},
                    {"weapons": {"tower": {"every": 1, "max_extra": 1, "weights": {"ghost": 1}}}}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                World(Grid.plain(16, 16), [Slot(1), Slot(2)], rules=RULES, systems={"volley": bad})


if __name__ == "__main__":
    unittest.main()
