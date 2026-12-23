"""Paused referee changes: strict input, legal placement, untouched history, playable results."""
from __future__ import annotations

from copy import deepcopy
import json
from math import hypot, inf, nan
from pathlib import Path
import unittest
from unittest.mock import patch

from sim import Grid, Order, Rules, Slot, World
from sim.arena import Arena, Army
from sim.economy import audit
from sim.match import Match
from sim.run import report
from sim.session import Session
from sim.studio.intervention import MAX_UNITS, amend

REFERENCE = Path(__file__).resolve().parents[1] / "reference.json"


def extended_rules():
    data = json.loads(REFERENCE.read_text(encoding="utf8"))
    data["label"] = "intervention-test"
    data["types"]["trade_cart"] = dict(hp=70, speed=1.0, sight=7, radius=.3, group="trade", age=2,
                                       producer="market", cost=[0, 100, 50, 0], seconds=50)
    data["types"]["monk"] = dict(hp=30, speed=.7, sight=9, group="monk", age=1,
                                 cost=[0, 0, 100, 0], seconds=50)
    data["types"]["totem"] = dict(hp=30, speed=0, sight=4)
    return Rules.from_dict(data)


RULES = extended_rules()


def add(owner, kind, *points):
    return dict(op="add", owner=owner, kind=kind, points=[list(p) for p in points])


def move(*rows):
    return dict(op="move", units=[dict(owner=o, id=i, pos=list(p)) for o, i, p in rows])


def field(systems=None, grid=None, slots=None, **options):
    options = {"hz": 4, "rules": RULES, **options}
    return World(grid or Grid.plain(40, 30), slots or [Slot(1), Slot(2)], systems=systems, **options)


def numbers(value):
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list):
        return [n for v in value for n in numbers(v)]
    return [value] if type(value) in (int, float) else []


class Case(unittest.TestCase):
    def amend(self, w, change):
        """Every accepted change must be pure, repeatable, JSON clean and free of unit ids."""
        source, request = w.fork(), deepcopy(change)
        events, units = deepcopy(w.events), deepcopy(w.units)
        dirty = w._dirty
        new, summary = amend(w, change)
        self.assertIsNot(new, w)
        self.assertEqual((w.events, w.units, w._dirty, change), (events, units, dirty, request))
        self.assertEqual(new.events[:len(events)], events)
        self.assertEqual((new.tick, new.shots, new.nodes, new.limit),
                         (w.tick, w.shots, w.nodes, w.limit))
        self.assertEqual({k: r.getstate() for k, r in new.streams.items()},
                         {k: r.getstate() for k, r in w.streams.items()})
        again, copy = amend(source, change)
        self.assertEqual((again.checksum(), again.events, copy),
                         (new.checksum(), new.events, summary))
        self.assertEqual(w.checksum(), source.checksum())
        self.assertEqual(json.loads(json.dumps(summary, allow_nan=False)), summary)
        self.assertFalse(set(numbers(summary)) & set(new.units))
        audit(new)
        return new, summary

    def refuse(self, w, change, message=""):
        before, events, dirty = deepcopy(w.units), deepcopy(w.events), w._dirty
        with self.assertRaisesRegex(ValueError, message) as caught:
            amend(w, change)
        self.assertEqual((w.units, w.events, w._dirty), (before, events, dirty))
        for uid in w.units:
            self.assertNotIn(str(uid), str(caught.exception))


class AddTests(Case):
    def test_spawns_in_input_order_with_population_and_events(self):
        w = field()
        first = w.spawn(1, "knight", (5.5, 5.5))
        new, summary = self.amend(w, add(1, "archer", (8, 9), (6.5, 9.5)))
        self.assertEqual(summary, dict(op="add", tick=0, owner=1, kind="archer", count=2,
                                       points=[[8.0, 9.0], [6.5, 9.5]]))
        self.assertEqual([(u.id-first, u.kind, u.pos, u.order.verb) for u in new.units.values()],
                         [(0, "knight", (5.5, 5.5), "idle"), (1, "archer", (8, 9), "idle"),
                          (2, "archer", (6.5, 9.5), "idle")])
        self.assertTrue(all(type(v) is float for u in list(new.units.values())[1:] for v in u.pos))
        self.assertEqual((new.players[1].pop, new.peak_pop[1], w.players[1].pop), (3, 3, 1))
        self.assertEqual([e["event"] for e in new.events], ["spawn"] * 3)
        self.assertFalse(new.produced)

    def test_batch_limits(self):
        w = field()
        grid = [(1.5 + i % 20, 1.5 + i // 20) for i in range(MAX_UNITS + 1)]
        new, summary = self.amend(w, add(2, "militia", *grid[:MAX_UNITS]))
        self.assertEqual((len(new.units), summary["count"]), (100, 100))
        self.refuse(w, add(2, "militia", *grid), "1 to 100")
        self.refuse(w, add(2, "militia"), "1 to 100")

    def test_kind_must_be_mobile_and_available(self):
        w = field()
        for kind in ("town_center", "farm", "totem", "dragon", "", None, 3, ["knight"]):
            with self.subTest(kind=kind):
                self.refuse(w, add(1, kind, (5.5, 5.5)), "mobile unit")
        w.players[1].disabled = frozenset(("knight",))
        self.refuse(w, add(1, "knight", (5.5, 5.5)), "mobile unit")
        self.amend(w, add(2, "knight", (5.5, 5.5)))

    def test_upgraded_kind_uses_the_seat_profile(self):
        tech = next(t for t in RULES.techs.values() if t.upgrades and not t.new_age)
        old, current = tech.upgrades[0]
        w = field(slots=[Slot(1, age=4, techs=(tech.name,)), Slot(2)])
        new, summary = self.amend(w, add(1, old, (5.5, 5.5)))
        self.assertEqual(summary["kind"], current)
        unit, = new.units.values()
        self.assertEqual((unit.kind, unit.hp), (current, new.players[1].types[current].hp))

    def test_terrain(self):
        grid = Grid(["." * 12] * 5 + ["....##......"] + ["~" * 12] * 6)
        grid.set_forest([(2, 2)])
        w = field(grid=grid)
        w.spawn(1, "barracks", (8.5, 2.5))
        for kind, point in (("knight", (5.5, 5.5)), ("knight", (3.5, 8.5)), ("galley", (3.5, 3.5)),
                            ("knight", (2.5, 2.5)), ("knight", (8.5, 2.5))):
            with self.subTest(kind=kind, point=point):
                self.refuse(w, add(2, kind, point), "impassable")
        self.amend(w, add(2, "galley", (3.5, 8.5)))
        # A farm is a structure, but units walk over it.
        w.spawn(1, "farm", (4, 3) if w.rules.types["farm"].footprint % 2 == 0 else (4.5, 3.5))
        self.amend(w, add(2, "knight", (4.5, 3.5)))

    def test_collisions_with_units_and_inside_the_batch(self):
        w = field()
        w.spawn(2, "knight", (10.5, 10.5))
        reach = 2 * RULES.types["knight"].radius
        self.refuse(w, add(1, "knight", (10.5 + reach - .01, 10.5)), r"points\[0\] overlaps")
        self.refuse(w, add(1, "knight", (5.5, 5.5), (5.5, 5.5)), r"points\[1\] overlaps")
        self.amend(w, add(1, "knight", (10.5 + reach, 10.5), (10.5, 10.5 - reach)))

    def test_late_failure_is_atomic(self):
        w = field()
        w.spawn(1, "knight", (5.5, 5.5))
        real, calls = World.spawn, []

        def flaky(self, *args, **kw):
            calls.append(args)
            if len(calls) == 2:
                raise ValueError("late failure")
            return real(self, *args, **kw)

        before = w.checksum()
        with patch.object(World, "spawn", flaky), self.assertRaisesRegex(ValueError, "late"):
            amend(w, add(1, "knight", (8.5, 8.5), (10.5, 8.5)))
        self.assertEqual((w.checksum(), len(w.units), len(w.events)), (before, 1, 1))


class InputTests(Case):
    def setUp(self):
        self.w = field()
        self.mine = self.w.spawn(1, "knight", (5.5, 5.5))
        self.theirs = self.w.spawn(2, "knight", (9.5, 5.5))

    def test_unknown_missing_and_mistyped_fields(self):
        good = add(1, "knight", (8.5, 8.5))
        row = dict(owner=1, id=self.mine, pos=[8.5, 8.5])
        for change in (None, [], "add", {}, dict(op=1), dict(op=["add"]), dict(op="remove"),
                       dict(good, hp=5), dict(good, op="move"), dict(op="move"),
                       {k: v for k, v in good.items() if k != "owner"}, dict(good, points=()),
                       dict(good, points={"0": [8.5, 8.5]}), dict(op="move", units=[]),
                       dict(op="move", units=[row], tick=0), dict(op="move", units=[[1, 2, 3]]),
                       dict(op="move", units=[dict(row, kind="knight")]),
                       dict(op="move", units=[dict(owner=1, id=self.mine)]),
                       dict(op="move", units=[row] * 101)):
            with self.subTest(change=str(change)[:80]):
                self.refuse(self.w, change)
        with self.assertRaises(TypeError):
            amend(None, good)

    def test_points_must_be_finite_numbers_on_the_map(self):
        for point in ([nan, 5], [5, inf], [-inf, 5], [-.01, 5], [40, 5], [5, 30], [10**400, 5],
                      [True, 5], ["5", 5], [5], [5, 5, 5], (5, 5), None, {"x": 5}):
            with self.subTest(point=str(point)[:30]):
                self.refuse(self.w, dict(op="add", owner=1, kind="knight", points=[point]), "finite")
                self.refuse(self.w, dict(op="move", units=[dict(owner=1, id=self.mine, pos=point)]),
                            "finite")
        _, summary = self.amend(self.w, add(1, "knight", (-0.0, 0)))
        self.assertEqual(json.dumps(summary["points"]), "[[0.0, 0.0]]")

    def test_owners(self):
        for owner in (0, 3, -1, True, 1.0, "1", None, [1]):
            with self.subTest(owner=owner):
                self.refuse(self.w, add(owner, "knight", (8.5, 8.5)), "unknown owner")
                self.refuse(self.w, move((owner, self.mine, (8.5, 8.5))), "unknown owner")
        self.w.players[1].defeated = True
        self.refuse(self.w, add(1, "knight", (8.5, 8.5)), "defeated")
        self.refuse(self.w, move((1, self.mine, (8.5, 8.5))), "defeated")

    def test_ids_are_own_ids_only(self):
        handle = self.w.contact_id(1, self.theirs)
        self.assertIsNotNone(handle)
        for uid in (self.theirs, handle, 0, -1, float(self.mine), str(self.mine), True, None, [1]):
            with self.subTest(uid=uid):
                self.refuse(self.w, move((1, uid, (8.5, 8.5))), "not a unit of its owner")
        self.refuse(self.w, move((1, self.mine, (8.5, 8.5)), (1, self.mine, (12.5, 8.5))), "duplicate")

    def test_finished_game(self):
        w = field(victory="last_standing")
        uid = w.spawn(1, "knight", (5.5, 5.5))
        w.step()
        self.assertEqual(w.outcome["status"], "win")
        self.refuse(w, add(1, "knight", (8.5, 8.5)), "over")
        self.refuse(w, move((1, uid, (8.5, 8.5))), "over")

    def test_invariant_failure_hides_ids_from_the_message(self):
        self.w.units[self.theirs].hp = 1e6
        with self.assertRaises(RuntimeError) as caught:
            amend(self.w, add(1, "knight", (8.5, 8.5)))
        self.assertNotIn(str(self.theirs), str(caught.exception))
        self.assertIsInstance(caught.exception.__cause__, AssertionError)


class MoveTests(Case):
    def test_clears_old_travel_and_keeps_the_rest(self):
        w = field()
        a = w.spawn(1, "knight", (5.5, 5.5), hp=40)
        b = w.spawn(2, "scout", (30.5, 20.5))
        w.advance({1: [Order(a, "move", point=(20.5, 5.5))]}, until=1)
        w.units[a].ready = 77
        old = [float(v) for v in w.units[a].pos]
        new, summary = self.amend(w, move((1, a, (6, 20)), (2, b, (25.5, 20.5))))
        self.assertEqual(summary, dict(op="move", tick=4, count=2, units=[
            {"owner": 1, "kind": "knight", "from": old, "to": [6.0, 20.0]},
            {"owner": 2, "kind": "scout", "from": [30.5, 20.5], "to": [25.5, 20.5]}]))
        u = new.units[a]
        self.assertEqual((u.pos, u.order, u.path, u.path_goal, u.started, u.hp, u.ready),
                         ((6, 20), Order(a, "idle"), [], (), False, 40, 77))
        self.assertEqual([e["event"] for e in new.events[len(w.events):]], ["repositioned"] * 2)
        new.advance(until=5)
        self.assertEqual(new.units[a].pos, (6, 20))

    def test_final_layout_decides_collisions(self):
        w = field()
        a, b = w.spawn(1, "knight", (5.5, 5.5)), w.spawn(2, "knight", (8.5, 5.5))
        c = w.spawn(1, "knight", (12.5, 5.5))
        new, _ = self.amend(w, move((1, a, (8.5, 5.5)), (2, b, (5.5, 5.5))))
        self.assertEqual((new.units[a].pos, new.units[b].pos), ((8.5, 5.5), (5.5, 5.5)))
        self.amend(w, move((1, a, (5.6, 5.5))))     # its own old body is no obstacle
        self.refuse(w, move((1, a, (8.5, 5.5))), "overlaps")
        self.refuse(w, move((1, a, (20.5, 5.5)), (1, c, (20.6, 5.5))), r"units\[1\] overlaps")

    def test_terrain(self):
        w = field(grid=Grid.plain(20, 20, water_y=10))
        a, ship = w.spawn(1, "knight", (5.5, 5.5)), w.spawn(1, "galley", (5.5, 15.5))
        w.spawn(2, "barracks", (12.5, 5.5))
        self.refuse(w, move((1, ship, (8.5, 15.5)), (1, a, (5.5, 12.5))), r"units\[1\].*impassable")
        self.refuse(w, move((1, ship, (5.5, 7.5))), "impassable")
        self.refuse(w, move((1, a, (12.5, 5.5))), "impassable")
        self.amend(w, move((1, ship, (8.5, 15.5))))

    def test_structures_foundations_and_immobile_units(self):
        w = field()
        for kind, foundation in (("barracks", False), ("barracks", True), ("totem", False)):
            uid = w.spawn(1, kind, (5.5 + 6 * len(w.units), 5.5), foundation=foundation)
            with self.subTest(kind=kind, foundation=foundation):
                self.refuse(w, move((1, uid, (5.5, 20.5))), "mobile")

    def test_garrisoned_units_stay_with_their_host(self):
        w = field()
        tc = w.spawn(1, "town_center", (10, 10))
        worker = w.spawn(1, "villager", (12.5, 10.5))
        w.advance({1: [Order(worker, "board", tc)]}, until=1)
        self.assertEqual(w.units[worker].inside, tc)
        self.refuse(w, move((1, worker, (20.5, 20.5))), "garrisoned")
        # The hidden body does not block the ground.
        self.amend(w, add(1, "knight", (12.5, 10.5)))

    def test_transport_takes_its_passengers_along(self):
        w = field(grid=Grid.plain(24, 24, water_y=8))
        ship = w.spawn(1, "transport", (8.5, 8.5))
        rider = w.spawn(1, "knight", (8.5, 7.5))
        w.advance({1: [Order(rider, "board", ship)]}, until=1)
        self.assertEqual(w.units[rider].inside, ship)
        new, summary = self.amend(w, move((1, ship, (18.5, 8.5))))
        self.assertEqual(summary["count"], 1)
        self.assertEqual((new.units[rider].pos, new.units[rider].inside, new.units[ship].capacity_used),
                         ((18.5, 8.5), ship, 1))
        new.advance({1: [Order(ship, "unload")]}, until=2)
        self.assertEqual(new.units[rider].inside, 0)
        self.assertLess(hypot(new.units[rider].x - 18.5, new.units[rider].y - 8.5), 2)
        audit(new)

    def test_cargo_and_ledger_survive(self):
        w = field()
        w.spawn(1, "town_center", (10, 10))
        worker = w.spawn(1, "villager", (15.5, 10.5))
        node = w.resource("wood", (16.5, 10.5), 100)
        w.advance({1: [Order(worker, "gather", w.resource_handle(1, node))]}, until=12)
        load = w.units[worker].cargo
        self.assertGreater(load, 0)
        new, _ = self.amend(w, move((1, worker, (14.5, 14.5))))
        self.assertEqual((new.units[worker].cargo, new.units[worker].order.verb), (load, "idle"))
        new.advance({1: [Order(worker, "drop")]}, until=20)
        self.assertEqual((new.units[worker].cargo, new.players[1].stock[1]), (0, load))
        audit(new)

    def test_builder_is_no_longer_seen_at_work(self):
        w = field(slots=[Slot(1, stock=(500,) * 4), Slot(2)])
        worker = w.spawn(1, "villager", (10.5, 10.5))
        w.spawn(2, "scout", (13.5, 13.5))
        site = w.spawn(1, "barracks", (12.5, 10.5), hp=1, foundation=True)
        w.advance({1: [Order(worker, "finish", site)]}, until=1)
        self.assertTrue(w.observe(2).building_workers)
        new, _ = self.amend(w, move((1, worker, (10.5, 13.5))))
        self.assertFalse(new.observe(2).building_workers)
        remaining = new.units[site].builders_needed
        new.advance(until=2)
        self.assertEqual(new.units[site].builders_needed, remaining)

    def test_sight_is_recorded_before_and_after(self):
        def scene():
            w = field()
            a, b = w.spawn(1, "knight", (5.5, 5.5)), w.spawn(2, "knight", (8.5, 5.5))
            return w, a, b

        w, a, b = scene()
        seen = scene()[0]
        for k in seen.players:
            seen.observe(k)
        new, _ = self.amend(w, move((2, b, (35.5, 25.5))))
        other, _ = self.amend(seen, move((2, b, (35.5, 25.5))))
        self.assertEqual(new.checksum(), other.checksum())
        view = new.observe(1)
        self.assertEqual((view.visible, view.memory), ((), ()))
        self.assertIn(b, new.players[1].handles)
        back, _ = self.amend(new, move((2, b, (8.5, 5.5))))
        self.assertEqual([c.id for c in back.observe(1).visible], [new.players[1].handles[b]])

    def test_arrow_in_flight_misses_the_moved_target(self):
        w = field()
        a = w.spawn(1, "archer", (5.5, 5.5))
        b = w.spawn(2, "knight", (9.5, 5.5))
        w.observe(1)
        w.issue({1: [Order(a, "attack", w.contact_id(1, b))], 2: [Order(b, "move", point=(9.5, 5.5))]})
        while not w.shots:
            w.step()
        hp = w.units[b].hp
        new, _ = self.amend(w, move((2, b, (35.5, 25.5))))
        while new.shots:
            new.step()
        self.assertEqual(new.units[b].hp, hp)
        audit(new)


class SystemTests(Case):
    def test_trade_route_is_closed_with_its_ledger(self):
        w = field({"exchange": {"own_routes": True}}, slots=[Slot(1, age=3), Slot(2)])
        w.spawn(1, "market", (6, 6))
        other = w.spawn(1, "market", (30, 6))
        cart = w.spawn(1, "trade_cart", (9.5, 6.5))
        w.observe(1)
        self.assertEqual(w.issue({1: [Order(cart, "trade", other)]})[0][2], "")
        while w.systems.exchange.routes[cart]["phase"] != "back":
            w.step()
        value = w.systems.exchange.routes[cart]["cargo"]
        self.assertGreater(value, 0)
        new, _ = self.amend(w, move((1, cart, (15.5, 20.5))))
        self.assertIn(cart, w.systems.exchange.routes)
        self.assertEqual((new.systems.exchange.routes, new.units[cart].order.verb), ({}, "idle"))
        self.assertEqual(new.systems.exchange.metrics[1]["route_lost"][2], value)
        new.advance(until=new.time + 2)
        audit(new)

    def test_patrol_and_defensive_post_are_forgotten_but_stance_is_kept(self):
        w = field({"posture": {}})
        a, b = w.spawn(1, "knight", (5.5, 5.5)), w.spawn(1, "knight", (5.5, 9.5))
        w.advance({1: [Order(a, "stance", 1), Order(a, "patrol", point=(12.5, 5.5)),
                       Order(b, "stance", 1)]}, until=1)
        w.systems.posture.anchors[b] = (5.5, 12.5)     # idle, returning from a pursuit
        new, _ = self.amend(w, move((1, a, (20.5, 20.5)), (1, b, (24.5, 20.5))))
        module = new.systems.posture
        self.assertEqual((module.routes, module.anchors, module.stances), ({}, {}, {a: 1, b: 1}))
        new.advance(until=5)
        self.assertEqual((new.units[a].pos, new.units[b].pos), ((20.5, 20.5), (24.5, 20.5)))

    def test_relic_travels_with_its_carrier(self):
        w = field({"objectives": {"relics": [{"id": 1, "pos": [8.5, 6.5]}, {"id": 2, "pos": [30.5, 6.5]}],
                                  "relic_rules": {"carriers": ["monk"], "depositories": ["barracks"]}}},
                  victory="conquest")
        monk, seeker = w.spawn(1, "monk", (8.5, 7.5)), w.spawn(1, "monk", (26.5, 6.5))
        w.spawn(2, "knight", (35.5, 25.5))
        w.observe(1)
        for uid, relic in ((monk, 1), (seeker, 2)):
            self.assertEqual(w.issue({1: [Order(uid, "take_relic", relic)]})[0][2], "")
        w.step()
        goals = w.systems.objectives
        self.assertEqual((goals._relics[1].carrier, set(goals._aim)), (monk, {seeker}))
        new, _ = self.amend(w, move((1, monk, (15.5, 20.5)), (1, seeker, (20.5, 20.5))))
        moved = new.systems.objectives
        self.assertEqual((moved._relics[1].state, moved._relics[1].pos, moved._aim),
                         ("carried", (15.5, 20.5), {}))
        state = new.checksum()
        for k in new.players:
            new.observe(k)
        self.assertEqual(new.checksum(), state)
        new.advance(until=2)
        self.assertEqual(new.units[seeker].pos, (20.5, 20.5))
        audit(new)


class EncounterTests(Case):
    def test_reinforcements_change_the_result_of_a_paused_battle(self):
        fight = Session.arena(Arena(Army("knight:3"), Army("pikeman:6"), distance=8, limit_s=120), seed=8)
        for _ in range(3):
            fight.step()
        w = fight._world
        baseline = fight.fork()
        while not baseline.done:
            baseline.step()
        self.assertEqual(baseline.turn.winners, (2,))
        side = min(u.x for u in w.units.values() if u.owner == 1)
        bodies = [u.pos for u in w.units.values()]
        points = [(side + dx, 1.5 + y) for dx in (-2, -1) for y in range(w.grid.height - 3)
                  if all(hypot(side + dx - a, 1.5 + y - b) > 1 for a, b in bodies)][:20]
        new, summary = self.amend(w, add(1, "knight", *points))
        self.assertEqual(summary["count"], 20)
        fight._world = new
        fight._views = {k: new.observe(k) for k in fight.seats}
        while not fight.done:
            fight.step()
        self.assertEqual(fight.turn.winners, (1,))
        self.assertGreater(new.tick, 0)
        json.dumps(report(fight._world), allow_nan=False)

    def test_two_moved_armies_meet_and_fight(self):
        w = field(victory="last_standing", limit_s=120)
        left = [w.spawn(1, "knight", (3.5, 3.5 + 2*i)) for i in range(5)]
        right = [w.spawn(2, "archer", (36.5, 3.5 + 2*i)) for i in range(5)]
        w.advance(until=2)
        self.assertFalse(w.losses)
        new, _ = self.amend(w, move(*[(1, u, (18.5, 10.5 + i)) for i, u in enumerate(left)],
                                    *[(2, u, (21.5, 10.5 + i)) for i, u in enumerate(right)]))
        self.assertEqual(len(new.observe(1).visible), 5)
        new.advance({1: [Order(u, "assault", point=(21.5, 12.5)) for u in left],
                     2: [Order(u, "assault", point=(18.5, 12.5)) for u in right]}, until=120)
        self.assertEqual(new.outcome["status"], "win")
        self.assertTrue(new.losses)
        self.assertFalse(w.losses)
        audit(new)

    def test_ordinary_match_continues_under_native_and_manual_control(self):
        game = Session.match(Match(strategies=("rush", "balanced")), manual=[1], seed=42)
        for _ in range(20):
            game.step({1: []})
        own = game.observe(1).own
        scout = next(u for u in own if u.kind == "scout")
        w = game._world
        home = next(u.pos for u in own if u.kind == "town_center")
        inward = 1 if home[0] < w.grid.width / 2 else -1
        x, y = home[0] + inward * 10.5, home[1] + .5
        new, _ = self.amend(w, move((1, scout.id, (x, y))))
        new, _ = self.amend(new, add(1, "spearman", (x, y + 2), (x, y + 3)))
        enemy = next(u.pos for u in new.units.values() if u.owner == 2 and u.kind == "town_center")
        new, _ = self.amend(new, add(2, "knight", (enemy[0] + 5.5 * inward, enemy[1] + 4.5)))
        self.assertEqual(new.events[:len(w.events)], w.events)
        game._world = new
        game._views = {k: new.observe(k) for k in game.seats}
        spears = [u.id for u in game.observe(1).own if u.kind == "spearman"]
        self.assertEqual(len(spears), 2)
        turn = game.step({1: [Order(u, "assault", point=(x + 3 * inward, y + 2)) for u in spears]})
        self.assertTrue(all(r.accepted for r in game.receipts(1)))
        for _ in range(40):
            if game.done:
                break
            game.step({1: []})
        self.assertGreater(game.tick, turn.tick)
        audit(game._world)


if __name__ == "__main__":
    unittest.main()
