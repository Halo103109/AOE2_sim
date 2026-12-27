"""View-only compatibility for explicit, scripted land-worker moves to water."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from sim import Grid, Order, Slot, World
from sim.economy import audit
from sim.match import Match, openings, setup
from sim.per import Seat, host_snapshot
from sim.per.host_controller import HostController
from sim.per.host_match import Package, Schedule, ScriptMatch
from sim.per.language import ScriptError
from sim.per.sources import MappingSource
from sim.session import ReplayError
from sim.studio import branch
from sim.studio.battle import Battle
from sim.tests.test_host_vm import script


TAG = "order:worker-water-move"


def move(x=15, y=14, *, action=1, unit=83, adjust=5):
    return f"""(set-strategic-number 292 {adjust})
        (set-goal 50 {x}) (set-goal 51 {y})
        (up-full-reset-search) (up-find-local c: {unit} c: 1)
        (up-target-point 50 {action} -1 -1)"""


class WaterMoveTests(TestCase):
    def scene(self, body=None, *, grid=None, pos=(13.5, 6.5), kind="villager",
              enabled=True, approx=True, facing=1, labor=False, rules=None):
        grid = grid or Grid.plain(36, 28, water_y=14)
        w = World(grid, [Slot(1, facing=facing), Slot(2, facing=-facing)], hz=2, trace=True)
        starts = {1: (5, 6), 2: (30, 7)}
        for owner, home in starts.items():
            w.spawn(owner, "town_center", home)
        uid = w.spawn(1, kind, pos)
        self.addCleanup(audit, w)
        seat = Seat(1, grid.rows, starts, facing=facing)
        book = openings()
        if enabled is not None:
            book["script_water_move"] = enabled
        program = script(rules or f"(defrule (true) => {body or move()})")
        ai = HostController(program, seat, book=book, rules=w.rules, allow_approximate=approx,
                            auto_gather=labor)
        return w, ai, uid

    def scan(self, w, ai):
        orders = ai(w.observe(1))
        receipts = w.issue({1: orders})
        self.assertFalse(any(reason for _, _, reason in receipts))
        ai.acknowledge(w.tick, receipts)
        return orders

    def test_opt_in_moves_to_shore_and_repeated_request_does_not_oscillate(self):
        for setting in (None, False, True):
            with self.subTest(setting=setting):
                w, ai, uid = self.scene(enabled=setting)
                dest = (15.5, 13.5 if setting else 14.5)
                self.assertEqual(self.scan(w, ai), (Order(uid, "move", point=dest),))
                self.assertEqual(TAG in ai.state.approximations, bool(setting))
                w.advance(until=60)
                u = w.units[uid]
                if setting:
                    self.assertEqual((u.pos, u.order.verb, u.blocked), (dest, "idle", 0))
                    self.assertEqual(self.scan(w, ai), ())
                else:
                    self.assertEqual((u.pos, u.blocked), ((13.5, 6.5), w.tick))

    def test_strict_fails_transactionally_and_invalid_options_are_rejected(self):
        w, ai, _ = self.scene(approx=False)
        with self.assertRaisesRegex(ScriptError, TAG) as err:
            ai(w.observe(1))
        self.assertEqual(err.exception.kind, "approximate")
        self.assertEqual(err.exception.operation, "up-target-point")
        self.assertEqual((ai.state.passes, ai.orders), (0, ()))
        for bad in (1, "false", {}):
            with self.assertRaisesRegex(ValueError, "script_water_move"):
                self.scene(enabled=bad)

    def test_public_obstacles_only(self):
        clear, a, uid = self.scene()
        w, ai, other = self.scene()
        self.assertEqual(uid, other)
        w.spawn(2, "house", (16, 13))
        self.assertEqual(clear.observe(1), w.observe(1))
        self.assertEqual(a(clear.observe(1)), ai(w.observe(1)))
        self.assertEqual(ai.orders[0].point, (15.5, 13.5))
        self.assertFalse(w.grid.allows(ai.orders[0].point, "land"))
        observer = w.spawn(1, "archer", (18.5, 10.5))
        w.step()
        self.assertTrue(any(c.kind == "house" for c in w.observe(1).visible))
        self.assertEqual(ai(w.observe(1))[0].point, (14.5, 13.5))
        w.kill(w.units[observer], 0)
        w.step()
        self.assertTrue(any(c.kind == "house" for c in w.observe(1).memory))
        self.assertEqual(ai(w.observe(1))[0].point, (14.5, 13.5))
        wood, bot, _ = self.scene(pos=(13.5, 11.5))
        wood.resource("wood", (15.5, 13.5), 100, blocks=True)
        self.assertEqual(bot(wood.observe(1))[0].point, (14.5, 13.5))

    def test_route_must_exist_and_probes_are_bounded(self):
        def divided(x):
            return Grid(["." * x + "#" + "." * (35-x)] * 14 + ["~" * 36] * 14)

        w, ai, uid = self.scene(move(17), grid=divided(16))
        self.assertEqual(self.scan(w, ai), (Order(uid, "move", point=(15.5, 13.5)),))
        w.advance(until=60)
        self.assertEqual(w.units[uid].pos, (15.5, 13.5))
        w, ai, uid = self.scene(move(18), grid=divided(11), pos=(9.5, 6.5))
        with patch.object(Grid, "route", autospec=True, side_effect=Grid.route) as route:
            self.assertEqual(ai(w.observe(1)), ())
            self.assertEqual(route.call_count, 8)
        self.assertTrue(ai.blocked)
        self.assertEqual(w.units[uid].order.verb, "idle")

    def test_no_shore_preserves_prior_task_and_does_not_reserve_worker(self):
        w, ai, uid = self.scene(move(y=23))
        task = Order(uid, "move", point=(8.5, 9.5))
        w.step({1: (task,)})
        self.assertEqual(self.scan(w, ai), ())
        self.assertEqual(w.units[uid].order, task)
        w, ai, uid = self.scene(move(y=23) + move(y=10))
        self.assertEqual(self.scan(w, ai), (Order(uid, "move", point=(15.5, 10.5)),))
        w, ai, uid = self.scene(move(y=10) + move())
        self.assertEqual(self.scan(w, ai), (Order(uid, "move", point=(15.5, 10.5)),))
        self.assertNotIn(TAG, ai.state.approximations)

    def test_only_still_owned_stalled_water_order_can_be_released(self):
        rules = f"""(defrule (game-time < 1) => {move(action=0)})
                    (defrule (game-time >= 1) => {move(y=23)})"""
        for reissue in (False, True):
            with self.subTest(reissue=reissue):
                w, ai, uid = self.scene(rules=rules, labor="shares")
                old = self.scan(w, ai)
                self.assertEqual(old, (Order(uid, "move", point=(15.5, 14.5)),))
                w.step()
                w.step({1: old} if reissue else None)
                self.assertGreater(w.units[uid].blocked, 0)
                expected = () if reissue else (Order(uid, "idle"),)
                self.assertEqual(self.scan(w, ai), expected)
                self.assertEqual(w.units[uid].order.verb, "move" if reissue else "idle")

    def test_shallows_nonworkers_manual_and_other_actions_stay_exact(self):
        crossing = Grid(["." * 36] * 14 + ["=" * 36] + ["~" * 36] * 13)
        for options in (dict(grid=crossing), dict(kind="archer", body=move(unit=4)),
                        dict(kind="transport", body=move(unit=545), pos=(14.5, 17.5)),
                        dict(body=move(action=0))):
            with self.subTest(actor=options.get("kind")):
                w, ai, uid = self.scene(approx=False, **options)
                self.assertEqual(self.scan(w, ai), (Order(uid, "move", point=(15.5, 14.5)),))
                self.assertNotIn(TAG, ai.state.approximations)
        w, ai, uid = self.scene()
        raw = Order(uid, "move", point=(15.5, 14.5))
        w.step({1: (raw,)})
        self.assertEqual(w.units[uid].order, raw)
        self.assertGreater(w.units[uid].blocked, 0)

    def test_repeated_deep_water_requests_leave_worker_available_to_deliver(self):
        body = "(set-strategic-number sn-wood-gatherer-percentage 100)" + move(y=23)
        w, ai, uid = self.scene(body, labor="shares", pos=(8.5, 6.5))
        w.resource("wood", (10.5, 7.5), 200, blocks=True)
        issued = []
        for _ in range(90):
            issued.extend(self.scan(w, ai))
            w.step()
            w.step()
        self.assertEqual([(o.actor, o.verb) for o in issued], [(uid, "gather")])
        wood = w.players[1].totals["delivered"][1]
        self.assertGreater(wood, 0)
        self.assertEqual(w.players[1].stock[1], wood)

    def test_object_move_to_visible_ship_and_unsupported_actions_are_unchanged(self):
        body = """(set-strategic-number sn-focus-player-number 2) (up-full-reset-search)
                  (up-find-local c: 83 c: 1) (up-find-remote c: 539 c: 1)
                  (up-target-objects 0 1 -1 -1)"""
        w, ai, uid = self.scene(body, approx=False, pos=(15.5, 12.5))
        w.spawn(2, "galley", (15.5, 14.5))
        self.assertEqual(self.scan(w, ai), (Order(uid, "move", point=(15.5, 14.5)),))
        self.assertNotIn(TAG, ai.state.approximations)
        w, ai, _ = self.scene(move(action=99))
        with self.assertRaisesRegex(ScriptError, "unsupported direct action"):
            ai(w.observe(1))
        self.assertEqual(ai.state.passes, 0)

    def test_integer_boundary_uses_travel_facing(self):
        grid = Grid(["." * 16 + "~" * 8 + "." * 12] * 28)
        for facing in (-1, 1):
            w, ai, uid = self.scene(move(16, 8, adjust=0), grid=grid, facing=facing)
            dest = (16, 8) if facing == -1 else (15.5, 7.5)
            self.assertEqual(self.scan(w, ai), (Order(uid, "move", point=dest),))
            self.assertEqual(TAG in ai.state.approximations, facing == 1)

    def test_same_book_snapshot_round_trip_and_other_book_refused(self):
        cfg = Match(terrain="coast", limit_s=120)
        world, _ = setup(cfg, seed=7)
        x, y = next((x, y) for y, row in enumerate(world.grid.rows) for x, key in enumerate(row)
                    if key == "~" and world.grid.around((x + .5, y + .5), 2, "land"))
        source = f"(defrule (true) => {move(x, y)})"
        package = Package(MappingSource({"p.per": source.encode()}), "p.per")

        def match(enabled):
            book = openings()
            if enabled:
                book["script_water_move"] = True
            return ScriptMatch(cfg, {1: package}, schedule=Schedule(allow_approximate=True),
                               idle=(2,), book=book, seed=7)

        game = match(True)
        game.run(4)
        self.assertIn(TAG, game._policy(1).ai.state.approximations)
        data = host_snapshot.dumps(game)
        restored = host_snapshot.loads(match(True), data)
        with self.assertRaises(ReplayError):
            host_snapshot.loads(match(False), data)
        game.run(12)
        restored.run(12)
        self.assertEqual(game.report(), restored.report())

    def test_memory_point_binds_script_water_move_before_install(self):
        def session(enabled):
            world, ai, _ = self.scene(enabled=enabled)
            return Battle(SimpleNamespace(world=world, controllers={1: ai}, periods={1: 2}))

        self.assertEqual(branch.bindings(session(False)), branch.bindings(session(None)))
        for enabled, other in ((True, False), (False, True)):
            source = session(enabled)
            point = branch.freeze(source)
            wrong = session(other)
            before = branch.freeze(wrong).state
            with self.assertRaisesRegex(ReplayError, "PER"):
                branch.restore(point, wrong)
            self.assertEqual(before, branch.freeze(wrong).state)
            fresh = branch.restore(point, session(enabled))
            self.assertEqual(fresh.s.controllers[1].support.book["script_water_move"], enabled)
