"""Simultaneous batches, public handles, policy state, game modes and controller parity."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import FrozenInstanceError
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from sim import Order, Rules
from sim import arena, match
from sim.run import run
from sim.session import Limits, ReplayError, Session


def duel(*, hidden=False, fatal=False):
    data = dict(
        schema="sim.scenario.v1", map=dict(width=56, height=28), seed=187,
        slots=[dict(id=2), dict(id=7)], hz=4, limit_s=24,
        victory="last_standing" if fatal else "sandbox",
        units=[dict(label="ours", kind="knight", owner=2, pos=[8.5, 8.5], hp=8 if fatal else 100),
               dict(label="theirs", kind="knight", owner=7, pos=[9.5 if fatal else 12.5, 8.5],
                    hp=8 if fatal else 100)],
        nodes=[dict(label="near", kind="wood", pos=[10, 7], amount=100)],
    )
    if hidden:
        data["units"].insert(0, dict(label="hidden", owner=7, kind="barracks", pos=[45.5, 22.5]))
        data["nodes"].insert(0, dict(label="remote", kind="gold", pos=[41, 19], amount=800))
    return data


def attack(view):
    return [Order(view.own[0].id, "attack", view.visible[0].id)]


class CounterPolicy:
    def __init__(self, n=0):
        self.calls = n

    def __call__(self, view):
        self.calls += 1
        return [Order(view.own[0].id, "move", point=(5.5+self.calls, 5.5))]


class SessionControl(unittest.TestCase):
    def test_fractional_interval_rounding_uses_world_tick_boundaries(self):
        cfg = dict(duel(), hz=100)
        game = Session.scenario(cfg, interval=.29)
        self.assertEqual(game.interval_ticks, 29)
        self.assertEqual(game.step({2: [], 7: []}).tick, 29)
        self.assertEqual(game.dumps(), Session.loads(game.dumps()).dumps())
        with self.assertRaisesRegex(ReplayError, "align with ticks"):
            Session.scenario(cfg, interval=.295)

    def test_two_attacks_are_simultaneous_even_with_reversed_submission_order(self):
        game = Session.scenario(duel(fatal=True))
        self.assertEqual(game.required, (2, 7))
        self.assertEqual(game.interval_ticks, game.hz)
        step = game.step({k: attack(game.observe(k)) for k in (7, 2)}, ticks=40)
        self.assertLess(step.tick, 40)
        self.assertEqual((step.status, step.winners, game.active), ("draw", (), ()))
        for k in game.seats:
            self.assertTrue(game.receipts(k)[0].accepted)
        with self.assertRaises(ValueError):
            game.step({})
        restored = Session.loads(game.dumps(), expected=game.checksum)
        self.assertEqual(restored.referee_events(), game.referee_events())
        self.assertEqual(restored.turn, step)

    def test_no_hidden_identity_or_raw_target_in_frames(self):
        a, b = (Session.scenario(duel(hidden=h), manual=[2]) for h in (False, True))
        self.assertEqual(a.frame(2), b.frame(2))
        v = b.observe(2)
        self.assertNotEqual(v.visible[0].id, b.observe(7).own[-1].id)
        with self.assertRaises(FrozenInstanceError):
            v.visible[0].hp = 1
        raw = b.observe(7).own[-1].id
        for order in (Order(v.own[0].id, "attack", raw),
                      Order(v.own[0].id, "gather", -2),
                      Order(v.own[0].id, "board", raw), Order(raw, "guard")):
            with self.assertRaises(ValueError):
                b.step({2: [order]})
        self.assertEqual(b.tick, 0)
        for game in (a, b):
            game.step({2: attack(game.observe(2))})
        self.assertEqual(a.frame(2), b.frame(2))
        self.assertEqual(b.frame(2).orders[0].target, v.visible[0].id)
        self.assertNotEqual(a.referee_events(), b.referee_events())
        with self.assertRaises(ValueError):
            b.observe(1)

    def test_three_seats_and_rejected_batch_leave_state_unchanged(self):
        game = Session.match(match.Match(teams=(6, 6, 4)), manual=[3, 1],
                             policies={2: CounterPolicy()})
        initial = game.checksum
        actor = game.observe(1).own[0].id
        for batch in ({1: []}, {1: [], 3: [], 2: []}, {True: [], 3: []},
                      {1: [Order(actor, "move")], 3: []},
                      {1: [Order(actor, "move", point=[1, float("nan")])], 3: []}):
            with self.assertRaises(ValueError):
                game.step(batch)
            self.assertEqual(initial, game.checksum)
        with self.assertRaises(ValueError):
            game.control(manual=[1, 1])
        with self.assertRaises(ValueError):
            game.control(manual=[1], policies={1: CounterPolicy()})
        self.assertEqual(game.required, (1, 3))
        game.step({3: [], 1: []}, ticks=1)
        self.assertEqual(game.frame(2).orders[0].point, (6.5, 5.5))
        self.assertEqual(game.tick, 1)

    def test_engine_conflict_and_queue_errors_are_reported_to_the_issuing_seat(self):
        cfg = duel()
        cfg["units"].append(dict(owner=2, label="base", kind="town_center", pos=[6, 18]))
        s = Session.scenario(cfg)
        knight, base = s.observe(2).own
        s.step({2: [Order(knight.id, "idle"), Order(knight.id, "guard"),
                    Order(base.id, "train", item="villager")], 7: []})
        self.assertEqual([r.reason for r in s.receipts(2)], ["conflict", "conflict", "resources"])
        self.assertFalse(any(r.accepted for r in s.receipts(2)))
        self.assertEqual(s.receipts(7), ())
        self.assertEqual(Session.loads(s.dumps()).frame(2), s.frame(2))

    def test_failure_after_physics_rolls_back_callbacks_events_stock_and_ids(self):
        cfg = duel()
        cfg["units"][0] = dict(label="worker", kind="villager", owner=2, pos=[8.5, 8.5])
        cfg["slots"][0].update(stock=[500]*4)
        # Two players, two units and one resource. One foundation would exceed the limit.
        s = Session.scenario(cfg, policies={7: CounterPolicy()}, limits=Limits(entities=5))
        before = (s.dumps(), s.frame(2), s.referee_events())
        order = Order(s.observe(2).own[0].id, "build", point=(6, 8), item="house")
        with self.assertRaisesRegex(ReplayError, "entity budget"):
            s.step({2: [order]}, ticks=1)
        self.assertEqual((s.dumps(), s.frame(2), s.referee_events()), before)
        s.step({2: []}, ticks=1)
        self.assertEqual(s.frame(7).orders[0].point, (6.5, 5.5))
        self.assertEqual(s.dumps(), Session.loads(s.dumps()).dumps())

    def test_no_callback_invocation_on_load_stateful_fork_and_handoff(self):
        policy = CounterPolicy()
        s = Session.scenario(duel(), policies={7: policy}, manual=[2])
        s.step({2: []})
        self.assertEqual(policy.calls, 0)
        child = s.fork()
        child.step({2: []})
        self.assertEqual(child.frame(7).orders[0].point, (7.5, 5.5))
        original = s.dumps()
        default = Session.loads(original)
        self.assertEqual(default.manual, (2, 7))
        resumed = Session.loads(original, policies={7: CounterPolicy(1)})
        resumed.step({2: []})
        self.assertEqual(resumed.dumps(), child.dumps())
        s.step({2: []})
        self.assertEqual(s.dumps(), child.dumps())
        child.control(manual=[7])
        child.step({7: [Order(child.observe(7).own[0].id, "idle")]})
        self.assertNotEqual(s.turn, child.turn)
        loaded = Session.loads(child.dumps())
        self.assertEqual(loaded.required, (7,))
        self.assertEqual(loaded.dumps(), child.dumps())

    def test_stateful_closure_and_cross_seat_addresses_are_rejected(self):
        captured = []
        with self.assertRaises(TypeError):
            Session.scenario(duel(), policies={2: lambda v: captured.append(v)})
        game = Session.scenario(duel(), policies={2: CounterPolicy()})
        initial = game.checksum
        with self.assertRaises(ValueError):
            game.step({7: attack(game.observe(2))})
        self.assertEqual(initial, game.checksum)
        game.step({7: []})
        self.assertEqual(game.frame(2).orders[0].point, (6.5, 5.5))

    def test_defeated_seat_stops_requiring_batches_while_allies_remain(self):
        cfg = duel()
        cfg["victory"] = "last_standing"
        cfg["slots"][0]["team"] = 8
        cfg["slots"].append(dict(id=44, team=8))
        s = Session.scenario(cfg)
        self.assertEqual(s.manual, (2, 7, 44))
        s.step({k: [] for k in s.manual}, ticks=1)
        self.assertFalse(s.done)
        self.assertEqual(s.required, (2, 7))
        self.assertFalse(s.frame(44).active)
        s.step({2: [], 7: []})
        self.assertEqual(Session.loads(s.dumps()).dumps(), s.dumps())

    def test_in_flight_orders_preserve_points_and_private_queue_state(self):
        cfg = duel()
        cfg["slots"][0]["stock"] = [500, 500, 300, 300]
        cfg["limit_s"] = 42
        cfg["units"].append(dict(owner=2, label="base", kind="town_center", pos=[6, 18]))
        s = Session.scenario(cfg, manual=[2])
        knight, tc = s.observe(2).own
        point = [40.5, 21.5]
        s.step({2: [dict(actor=knight.id, verb="move", point=point),
                    Order(tc.id, "train", item="villager")]}, ticks=3)
        point[0] = 2
        self.assertEqual(s.frame(2).orders[0].point, (40.5, 21.5))
        self.assertEqual(s.observe(2).own[1].queue, ("villager",))
        loaded = Session.loads(s.dumps())
        for game in (s, loaded):
            game.step({2: []}, ticks=140)
        self.assertEqual(s.dumps(), loaded.dumps())
        self.assertEqual(loaded.referee_report()["players"]["2"]["produced"]["villager"], 1)


class ModeParity(unittest.TestCase):
    def test_game_matches_native_loop_with_custom_openings_and_islands(self):
        for terrain in ("open", "coast", "islands"):
            with self.subTest(terrain=terrain):
                cfg = match.Match(terrain=terrain, limit_s=39, teams=(5, 1, 5),
                                  strategies=("boom", "balanced", "rush"))
                book = match.openings()
                book["site_variation"] = .03125
                original = deepcopy(book)
                game = Session.match(cfg, reverse=True, seed=319, book=book)
                book.clear()
                w, policies = match.setup(cfg, seed=319, reverse=True, trace=True, book=original)
                expected = run(w, policies, interval=cfg.interval)
                for _ in range(5):
                    game.step()
                loaded = Session.loads(game.dumps())
                while not loaded.done:
                    loaded.step()
                self.assertEqual(expected, loaded.referee_report())
                self.assertEqual(w.events, list(loaded.referee_events()))
                self.assertEqual(loaded.turn.status, "timeout")
                self.assertEqual(loaded.turn.winners, ())

    def test_arena_replay_uses_embedded_custom_rules_not_source_paths(self):
        cfg = arena.Arena(arena.Army("knight:3", "focus"), arena.Army("pikeman:5"),
                          distance=5, jitter=.125, limit_s=16)
        data = Rules.load().export()
        data["label"] = "custom test"
        data["types"]["knight"]["hp"] = 79
        rules = Rules.from_dict(data)
        w, bots = arena.setup(cfg, seed=18, rules=rules, trace=True)
        expected = run(w, bots, interval=cfg.interval)
        game = Session.arena(cfg, rules=rules, seed=18)
        for _ in range(3):
            game.step()
        with TemporaryDirectory() as temp:
            path = Path(temp) / "resume.json"
            signature = game.save(path)
            with self.assertRaises(FileExistsError):
                game.save(path)
            self.assertEqual(Session.verify(path, expected=signature), game.turn)
            loaded = Session.load(path)
            stream = Session.replay(path, 1)
            self.assertEqual(len(stream), 4)
            self.assertEqual(stream[0].view.own[0].hp, 79)
            self.assertEqual(stream[-1], game.frame(1))
            earlier = Session.load(path, at=1)
            self.assertEqual(earlier.frame(1), stream[1])
        for current in (loaded, earlier):
            while not current.done:
                current.step()
            self.assertEqual(expected, current.referee_report())
            self.assertEqual(w.events, list(current.referee_events()))

    def test_initial_labeled_scenario_is_embedded(self):
        filename = Path(__file__).resolve().parents[1] / "examples/shore.json"
        game = Session.scenario(filename)
        self.assertEqual(game.seats, (2, 7))
        self.assertEqual(game.observe(2).own[0].order.verb, "attack")
        self.assertNotIn(str(filename).encode(), game.dumps())
        game.step({2: [], 7: []})
        self.assertEqual(Session.loads(game.dumps()).dumps(), game.dumps())


if __name__ == "__main__":
    unittest.main()
