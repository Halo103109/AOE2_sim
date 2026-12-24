"""The reference policy reopens a lost drop-off with a loaded worker, and only then.

Every load here is really gathered. Referee state only builds and checks the fixtures.
"""
from __future__ import annotations

from copy import deepcopy
from math import cos, sin, tau
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.economy import audit
from sim.match import openings
from sim.run import run
from sim.settlement import Decisions, Governor

LOAD = 10
CAMP = (0, 100, 0, 0)


def events(w, name):
    return [e for e in w.events if e["event"] == name]


HOUSES = [("house", 4 + 3 * i, 35) for i in range(4)]


def foundations(w):
    return [w.units[e["actor"]].kind if e["actor"] in w.units else None for e in events(w, "foundation")]


class Scene:
    """One economy on either side of the map. ``crew`` maps a resource to its gatherers."""

    def __init__(self, crew, stock=(0, 111, 0, 0), *, seat=1, rules=None, age=4, civ="",
                 standing=(), amount=400, book=None, full=True, extra=0):
        self.rules = rules or Rules.load()
        self.grid, self.seat, self.foe = Grid.plain(64, 40), seat, 3 - seat
        self.facing = 1 if seat == 1 else -1
        slots = [Slot(n, stock=stock if n == seat else (0, 0, 0, 0), age=age, cap=60,
                      facing=1 if n == 1 else -1, civ=civ if n == seat else "") for n in (1, 2)]
        self.w = World(self.grid, slots, rules=self.rules, hz=2, trace=True, limit_s=2000)
        self.book = book or openings()
        self.home = self.at(16, 20)
        self.bot = self.governor()
        for kind, x, y in standing:
            self.w.spawn(seat, kind, self.at(x, y))
        self.w.spawn(self.foe, "house", self.at(60, 4))
        self.crew, tasks = {}, []
        spots = {"wood": (12.5, 12.5), "food": (22.5, 14.5), "gold": (12.5, 27.5), "stone": (22.5, 27.5)}
        for kind, count in crew.items():
            x, y = spots[kind]
            node = self.w.resource(kind, self.at(x, y), amount)
            # Around the site, already in reach, so nobody has to push past a parked worker.
            ring = [tau * i / count for i in range(count)]
            self.crew[kind] = [self.w.spawn(seat, "villager", self.at(x + .95 * cos(a), y + .95 * sin(a)))
                               for a in ring]
            tasks += [(u, node) for u in self.crew[kind]]
        self.idle = [self.w.spawn(seat, "villager", self.at(17.5 + i, 22.5)) for i in range(extra)]
        self.w.issue({seat: [Order(u, "gather", self.w.resource_handle(seat, n)) for u, n in tasks]})
        if full:
            while any(self.w.units[u].cargo < min(LOAD, amount) for u, _ in tasks):
                self.w.step()

    def at(self, x, y):
        return (x, y) if self.facing == 1 else (self.grid.width - x, y)

    def governor(self):
        return Governor(self.grid.rows, self.rules, self.book, "balanced", self.home,
                        [self.at(60, 4)], 60, self.facing)

    def orders(self):
        return self.bot(self.w.observe(self.seat))

    def run(self, seconds, interval=3, bot=None):
        return run(self.w, {self.seat: bot or self.bot}, interval=interval,
                   until=self.w.tick / self.w.hz + seconds)["players"][str(self.seat)]

    def until(self, done, seconds=200, interval=1):
        for _ in range(int(seconds / interval)):
            if done():
                return
            self.run(interval, interval)
        raise AssertionError("the expected state was never reached")

    @property
    def player(self):
        return self.w.players[self.seat]

    @property
    def workers(self):
        return [u for u in self.w.units.values() if u.owner == self.seat and u.kind == "villager"]


class DropoffRestoreTests(unittest.TestCase):
    def assert_clean(self, w):
        audit(w)
        self.assertEqual(events(w, "rejected"), [])

    def test_full_workers_recover_after_a_real_demolition_on_both_sides(self):
        reports = []
        for seat in (1, 2):
            with self.subTest(seat=seat):
                s = Scene({"food": 6, "wood": 2, "gold": 2}, (654, 111, 35, 0), seat=seat, full=False)
                w = s.w
                hall = w.spawn(seat, "town_center", s.home, hp=30)
                raider = w.spawn(s.foe, "knight", s.at(19.5, 20.5))
                target = next(c.id for c in w.observe(s.foe).visible if c.kind == "town_center")
                w.issue({s.foe: [Order(raider, "attack", target)]})
                while hall in w.units:
                    w.step()
                w.issue({s.foe: [Order(raider, "move", point=s.at(58, 6))]})
                while any(u.cargo < LOAD for u in s.workers):
                    w.step()
                w.advance(until=w.tick / w.hz + 20)
                self.assertEqual(sum(u.cargo for u in s.workers), 100)
                before, delivered = list(s.player.stock), w.counts["delivery"]

                order, = s.orders()
                self.assertEqual((order.verb, order.item), ("build", "lumber_camp"))
                s.run(3)
                self.assertEqual([a - b for a, b in zip(before, s.player.stock)], list(CAMP))
                self.assertEqual(w.units[order.actor].cargo, LOAD)
                s.until(lambda: events(w, "constructed"))
                self.assertEqual(foundations(w), ["lumber_camp"])
                self.assertEqual(sum(u.cargo for u in s.workers), 100)
                self.assertEqual(w.counts["delivery"], delivered)
                row = s.run(60)
                self.assertGreaterEqual(row["totals"]["delivered"][1], 40)
                self.assertNotIn("lost", row["totals"])
                self.assert_clean(w)
                reports.append((row["totals"], row["built"], w.counts))
        self.assertEqual(reports[0], reports[1])

    def test_restored_wood_income_pays_for_the_other_dropoffs(self):
        s = Scene({"food": 3, "wood": 3, "gold": 2}, standing=HOUSES)
        row = s.run(700)
        self.assertEqual((row["built"]["lumber_camp"], row["built"]["mill"], row["built"]["mining_camp"]),
                         (1, 1, 1))
        self.assertTrue(all(n > LOAD for n in row["totals"]["delivered"][:3]))
        self.assert_clean(s.w)

    def test_a_standing_dropoff_keeps_the_normal_trip(self):
        for kind in ("town_center", "lumber_camp"):
            with self.subTest(kind=kind):
                s = Scene({"wood": 3}, full=False, standing=[(kind, 16, 20)])
                laden = 0
                for _ in range(60):
                    view = s.w.observe(1)
                    decision = Decisions(s.bot, view)
                    self.assertFalse(decision.restore([]))
                    self.assertEqual(decision.sent, {})
                    laden += any(u.cargo == LOAD for u in view.own)
                    s.w.advance(until=s.w.tick / s.w.hz + 1)
                self.assertGreater(laden, 0)
                self.assertGreater(s.w.counts["delivery"], 0)
                self.assertFalse(s.bot.carriers)

    def test_an_unfinished_trip_is_not_interrupted(self):
        s = Scene({"wood": 2}, full=False)
        while not all(0 < u.cargo < LOAD for u in s.workers):
            s.w.step()
        self.assertEqual(s.orders(), [])

    def test_other_open_dropoffs_keep_working(self):
        s = Scene({"food": 2, "wood": 2}, standing=[("mill", 22, 18)], full=False)
        while any(s.w.units[u].cargo < LOAD for u in s.crew["wood"]):
            s.w.step()
        s.until(lambda: events(s.w, "constructed"))
        self.assertEqual(foundations(s.w), ["lumber_camp"])
        s.run(60)
        self.assertEqual({e["resource"] for e in events(s.w, "delivery")}, {"food", "wood"})
        self.assert_clean(s.w)

    def test_an_ordinary_builder_goes_first(self):
        s = Scene({"wood": 3}, extra=1)
        build = [o for o in s.orders() if o.verb in ("build", "move")]
        self.assertEqual([o.actor for o in build], s.idle)
        self.assertFalse(s.bot.carriers)

    def test_free_builders_keep_their_plan_while_wood_income_is_open(self):
        # The normal plan first restores the mill that farms need, then the gold can move.
        s = Scene({"gold": 2}, stock=(0, 260, 0, 0), standing=[*HOUSES, ("lumber_camp", 14, 16)], extra=1)
        self.assertFalse(Decisions(s.bot, s.w.observe(1)).restore([s.w.observe(1).own[-1]]))
        s.until(lambda: len(events(s.w, "constructed")) == 2)
        self.assertEqual(foundations(s.w), ["mill", "mining_camp"])
        self.assertEqual([e["builder"] for e in events(s.w, "foundation")][0], s.idle[0])
        s.run(30)
        self.assertGreater(s.player.totals["delivered"][2], 0)
        self.assert_clean(s.w)

    def test_blocked_recovery_stays_quiet_and_keeps_loads(self):
        def locked(**change):
            raw = Rules.load().export()
            raw["types"]["lumber_camp"].update(change)
            return Rules.from_dict(raw)

        cases = {
            "price": dict(stock=(0, 99, 0, 0)),
            "building": dict(rules=locked(requires=["barracks"])),
            "age": dict(rules=locked(age=3), age=2),
        }
        for name, options in cases.items():
            with self.subTest(blocked=name):
                s = Scene({"wood": 2}, **options)
                stock, accepted = list(s.player.stock), len(events(s.w, "accepted"))
                s.run(75)
                self.assertEqual(len(events(s.w, "accepted")), accepted)
                self.assertEqual(list(s.player.stock), stock)
                self.assertEqual([u.cargo for u in s.workers], [LOAD] * 2)
                self.assert_clean(s.w)

    def test_no_safe_site_means_no_order(self):
        s = Scene({"wood": 2})
        s.book["tactics"]["danger"] = 100
        s.w.spawn(2, "knight", s.at(14.5, 14.5))
        decision = Decisions(s.bot, s.w.observe(1))
        self.assertFalse(decision.restore([]))
        self.assertEqual((decision.sent, decision.budget[1]), ({}, 111))

    def test_a_paid_foundation_is_awaited_resumed_and_never_paid_twice(self):
        s = Scene({"wood": 3}, stock=(0, 250, 0, 0))
        order, = s.orders()
        s.run(6)
        self.assertEqual(s.orders(), [])
        s.w.kill(s.w.units[order.actor], 0)
        replacement, = s.orders()
        self.assertEqual((replacement.verb, s.w.units[replacement.target].kind), ("finish", "lumber_camp"))
        s.until(lambda: events(s.w, "constructed"))
        self.assertEqual(s.player.totals["spent"], list(CAMP))
        self.assertEqual(sum(s.player.totals["lost"]), LOAD)
        s.run(20)
        self.assertGreater(s.player.totals["delivered"][1], 0)
        self.assert_clean(s.w)

    def test_a_destroyed_foundation_is_replaced_only_with_real_stock(self):
        for wood, orders in ((250, 1), (150, 0)):
            with self.subTest(wood=wood):
                s = Scene({"wood": 1}, stock=(0, wood, 0, 0), standing=HOUSES)
                s.run(6)
                s.w.kill(s.w.units[events(s.w, "foundation")[0]["actor"]], 0)
                s.w.step()
                s.run(60)
                self.assertEqual(len(events(s.w, "foundation")), 1 + orders)
                self.assertEqual(s.player.totals["spent"][1], 100 * (1 + orders))
                self.assert_clean(s.w)

    def test_a_rejected_site_costs_nothing_and_another_one_is_tried(self):
        clear, s = Scene({"wood": 2}), Scene({"wood": 2})
        first, = clear.orders()
        # Not observed yet: the policy must not react to it before the refusal.
        view = s.w.observe(1)
        s.w.spawn(2, "house", first.point)
        self.assertEqual(s.bot(view), [first])
        s.w.issue({1: [first]})
        self.assertEqual([e["reason"] for e in events(s.w, "rejected")], ["occupied"])
        self.assertEqual((s.player.stock[1], s.w.units[first.actor].cargo), (111, LOAD))
        s.w.step()
        second, = s.orders()
        self.assertNotEqual(second.point, first.point)
        s.until(lambda: events(s.w, "constructed"))
        self.assertEqual((s.w.counts["rejected"], s.player.totals["spent"][1]), (1, 100))

    def test_hidden_enemies_do_not_change_the_choice(self):
        plain, other = Scene({"wood": 2, "gold": 1}), Scene({"wood": 2, "gold": 1})
        other.w.spawn(2, "castle" if "castle" in other.rules.types else "stable", other.at(40, 20))
        self.assertEqual(plain.w.observe(1), other.w.observe(1))
        self.assertEqual(plain.orders(), other.orders())

    def test_saved_recovery_continues_identically(self):
        s = Scene({"food": 2, "wood": 2, "gold": 1})
        s.run(9)
        w, bot = deepcopy((s.w, s.bot))
        self.assertEqual(bot.carriers, s.bot.carriers)
        self.assertTrue(bot.carriers)
        s.run(150)
        run(w, {1: bot}, interval=3, until=s.w.tick / s.w.hz)
        self.assertEqual((w.checksum(), w.events), (s.w.checksum(), s.w.events))
        self.assertEqual(bot.carriers, s.bot.carriers)

    def test_choice_follows_loads_prices_and_civilization(self):
        raw = Rules.load().export()
        raw["types"]["sawmill"] = dict(raw["types"]["lumber_camp"], cost=[0, 80, 0, 0])
        raw["civilizations"] = {"sawyers": {"replacements": {"lumber_camp": "sawmill"}}}
        civs = Rules.from_dict(raw)
        cases = (
            ({"food": 3}, {}, "mill"),
            ({"gold": 2}, {}, "mining_camp"),
            ({"stone": 2}, {}, "mining_camp"),
            ({"food": 4, "wood": 1}, {}, "lumber_camp"),
            ({"gold": 1, "food": 3}, {}, "mill"),
            ({"food": 2, "wood": 1}, dict(stock=(0, 275, 0, 100)), "town_center"),
            ({"wood": 2}, dict(rules=civs, civ="sawyers", stock=(0, 80, 0, 0)), "sawmill"),
        )
        for crew, options, expected in cases:
            with self.subTest(crew=crew, expected=expected):
                s = Scene(crew, **options)
                s.until(lambda: events(s.w, "foundation"), seconds=60)
                self.assertEqual(foundations(s.w), [expected])
                self.assertEqual(s.player.totals["spent"], list(s.rules.types[expected].cost))
                self.assert_clean(s.w)

    def test_the_price_is_held_while_the_builder_walks(self):
        book = openings()
        book["upgrades"] = []
        book["labor"][-1] = [0, 100, 0, 0]  # No farm reserve that would hide the hold.
        book["plans"]["balanced"]["army"] = [["spearman"]] * 4
        s = Scene({"wood": 1}, stock=(500, 110, 0, 0), book=book,
                  standing=[*HOUSES, ("barracks", 20.5, 20.5)])
        u = s.workers[0]
        u.x, u.y = s.at(30.5, 20.5)
        walk = s.orders()[0]
        self.assertEqual((walk.actor, walk.verb), (u.id, "move"))
        s.until(lambda: events(s.w, "constructed"))
        self.assertEqual(foundations(s.w), ["lumber_camp"])
        # The barracks could have spent this wood on a spearman at once.
        self.assertEqual(s.player.totals["spent"][1], 100)
        self.assert_clean(s.w)

    def test_the_last_load_is_returned_when_no_site_is_left(self):
        s = Scene({"wood": 1}, amount=LOAD)
        s.until(lambda: s.w.counts["delivery"], seconds=120)
        self.assertEqual(s.player.totals["delivered"], [0, LOAD, 0, 0])
        s.run(3)
        self.assertFalse(s.bot.carriers)
        self.assert_clean(s.w)


if __name__ == "__main__":
    unittest.main()
