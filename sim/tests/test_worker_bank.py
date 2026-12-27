"""Visible routing tests for the opt-in worker bank experiments."""
from copy import deepcopy
import os
from types import SimpleNamespace
from unittest import skipUnless, TestCase

from sim import Grid, Order, Slot, World
from sim.economy import audit
from sim.match import Match, openings
from sim.native import use_native
from sim.per import Seat, host_snapshot
from sim.per.host_controller import HostController
from sim.per.host_match import Package, ScriptMatch
from sim.per.language import ScriptError
from sim.per.sources import MappingSource
from sim.session import ReplayError
from sim.shore import bank_point, water_target
from sim.studio import branch
from sim.studio.battle import Battle
from sim.tests import test_host_water_move as base
from sim.tests.test_host_vm import script


def pond():
    return Grid(["".join("~" if 13 <= x < 25 and 8 <= y < 18 and
                         not (20 <= x < 22 and 11 <= y < 13) else "."
                         for x in range(40)) for y in range(28)])


POS = (11.5, 15.5)
GOAL = (21.5, 11.5)
BANK = (21.5, 7.5)
LIB = os.environ.get("SIM_NATIVE_TEST_LIBRARY")


class WorkerBankTests(TestCase):
    def scene(self, enabled=True, kind="villager", grid=None):
        w = World(grid or pond(), [Slot(1), Slot(2)], hz=2, trace=True,
                  systems={"arrival": {"worker_shore": enabled}})
        w.spawn(1, "town_center", (7, 14))
        w.spawn(2, "town_center", (33, 22))
        uid = w.spawn(1, kind, POS)
        self.addCleanup(audit, w)
        return w, uid

    def test_separation_is_by_open_water_not_by_buildings_cliffs_or_shallows(self):
        self.assertEqual(water_target(pond(), POS, GOAL), "island")
        self.assertEqual(water_target(pond(), POS, (14, 10)), "water")
        for barrier, expected in (("#", None), ("=", None), ("~", "island")):
            g = Grid(["..." + barrier + "..."] * 8)
            self.assertEqual(water_target(g, (1, 4), (5, 4)), expected)
            self.assertEqual(water_target(g, (1, 4), (3, 4)), "water" if barrier == "~" else None)
        g = Grid.plain(15, 10)
        g.solid = {(7, y): 99 for y in range(10)}
        self.assertIsNone(water_target(g, (3., 2.), (11., 2.)))
        self.assertIsNone(water_target(g, (3., 2.), (15., 2.)))

    def test_direct_point_reaches_own_bank_without_rewriting_the_original_order(self):
        for goal, end in ((GOAL, BANK), ((16.5, 14.5), (12.5, 14.5))):
            w, uid = self.scene()
            u = w.units[uid]
            order = Order(uid, "move", point=goal)
            self.assertEqual(w.issue({1: [order]}), ((1, uid, ""),))
            w.step()
            self.assertEqual(u.order, order)
            twin = deepcopy(w)
            for other in (w, twin):
                while other.tick < 65:
                    other.step()
                    self.assertTrue(other.grid.allows(other.units[uid].pos, "land"))
                self.assertEqual(other.units[uid].pos, end)
                self.assertEqual(other.units[uid].order.verb, "idle")
                self.assertEqual(other.systems.arrival.state(),
                                 dict(crowded=0, perimeter=0, shore_arrivals=1, shore_failures=0))
            self.assertEqual(w.checksum(), twin.checksum())
            self.assertEqual(w.events, twin.events)

    def test_direct_legacy_and_military_keep_exact_move(self):
        for worker, active in (("villager", False), ("archer", True)):
            w, uid = self.scene(active, worker)
            order = Order(uid, "move", point=GOAL)
            w.step({1: [order]})
            w.advance(until=12)
            self.assertEqual((w.units[uid].pos, w.units[uid].order), (POS, order))
            self.assertTrue(w.units[uid].blocked)
            if not active:
                self.assertEqual(w.systems.arrival.state(), dict(crowded=0, perimeter=0))
        with self.assertRaisesRegex(ValueError, "worker_shore"):
            self.scene(1)

    def test_direct_no_bank_has_one_failure_and_no_false_arrival(self):
        g = Grid(["." * 13 + "~" * 16 + "." * 11] * 28)
        w, uid = self.scene(grid=g)
        w.step({1: [Order(uid, "move", point=(21., 10.))]})
        w.advance(until=20)
        self.assertEqual(w.units[uid].pos, POS)
        self.assertEqual(w.units[uid].order.verb, "idle")
        self.assertEqual(w.systems.arrival.shore_failures, 1)
        relevant = [e["event"] for e in w.events if e.get("actor") == uid]
        self.assertNotIn("arrive", relevant)
        self.assertEqual(relevant.count("blocked"), 1)

    def test_occupied_bank_replans_and_mirrors(self):
        g = pond()
        g.solid[(21, 7)] = 100
        self.assertNotEqual(bank_point(g, POS, GOAL, 1, previous=BANK), BANK)
        flipped = Grid([r[::-1] for r in pond().rows])
        self.assertEqual(bank_point(flipped, (28.5, POS[1]), (18.5, GOAL[1]), -1), (18.5, BANK[1]))

    def test_script_passes_a_reachable_point_or_fails_strictly(self):
        for strict in (True, False):
            w, ai, uid = base.WaterMoveTests.scene(self, base.move(21, 11), grid=pond(), pos=POS,
                                                   approx=not strict)
            if strict:
                with self.assertRaisesRegex(ScriptError, "worker-island-move"):
                    ai(w.observe(1))
                self.assertEqual((ai.state.passes, ai.orders), (0, ()))
            else:
                orders = base.WaterMoveTests.scan(self, w, ai)
                self.assertEqual(orders, (Order(uid, "move", point=BANK),))
                self.assertIn("order:worker-island-move", ai.state.approximations)
                w.advance(until=65)
                self.assertEqual((w.units[uid].pos, w.units[uid].blocked), (BANK, 0))
                self.assertEqual(base.WaterMoveTests.scan(self, w, ai), ())

    def test_explicit_retask_still_delivers_with_resource_balance(self):
        w, uid = self.scene()
        tree = w.resource("wood", (10.5, 18.5), 150, blocks=True)
        w.step({1: [Order(uid, "move", point=GOAL)]})
        w.advance(until=60)
        self.assertEqual(w.units[uid].pos, BANK)
        before = w.players[1].stock[1]
        w.step({1: [Order(uid, "gather", tree)]})
        w.advance(until=240)
        amounts = [ev["amount"] for ev in w.events if ev["event"] == "delivery" and ev["actor"] == uid]
        self.assertTrue(amounts)
        self.assertEqual(sum(amounts), w.players[1].stock[1] - before)

    def test_studio_refuses_mixed_flags_and_retains_in_progress_routes(self):
        def battle(enabled):
            w, uid = self.scene(enabled)
            return Battle(SimpleNamespace(world=w, controllers={}, periods={})), uid
        for enabled in (False, True):
            b, uid = battle(enabled)
            b.world.step({1: [Order(uid, "move", point=GOAL)]})
            point = branch.freeze(b)
            other, _ = battle(not enabled)
            with self.assertRaisesRegex(ReplayError, "worker_shore"):
                branch.restore(point, other)
            self.assertEqual(other.world.tick, 0)
            fresh, _ = battle(enabled)
            restored = branch.restore(point, fresh)
            for game in (b.world, restored.world):
                game.advance(until=65)
                audit(game)
            self.assertEqual(b.world.checksum(), restored.world.checksum())
            self.assertEqual(b.world.events, restored.world.events)

    def test_direct_option_cannot_bypass_script_diagnostics(self):
        seat = Seat(1, pond().rows, {1: (7, 14), 2: (33, 22)})
        program = script(f"(defrule (true) => {base.move(21, 11)})")
        for approx in (False, True):
            book = openings() | {"systems": {"arrival": {"worker_shore": True}}}
            with self.assertRaisesRegex(ValueError, "worker_shore"):
                HostController(program, seat, book=book, allow_approximate=approx)

    def test_per_snapshot_cannot_inject_world_projection(self):
        def match():
            package = Package(MappingSource({"test.per": b"(defrule (true) => (disable-self))"}), "test.per")
            book = openings() | {"systems": {"arrival": {"worker_shore": False}}}
            return ScriptMatch(Match(), {1: package}, idle=(2,), book=book)
        fresh, game = match(), match()
        saved = host_snapshot.dumps(game)
        self.assertEqual(host_snapshot.dumps(host_snapshot.loads(fresh, saved)), saved)
        game._game._world.systems.arrival.worker_shore = True
        with self.assertRaisesRegex(ReplayError, "worker_shore"):
            host_snapshot.loads(fresh, host_snapshot.dumps(game))

    @skipUnless(LIB, "native route library required")
    def test_python_and_native_route_to_the_same_bank(self):
        def run():
            w, uid = self.scene()
            w.step({1: [Order(uid, "move", point=GOAL)]})
            w.advance(until=60)
            return w.units[uid].pos, w.checksum(), w.events

        expected = run()
        with use_native(LIB):
            self.assertEqual(run(), expected)
