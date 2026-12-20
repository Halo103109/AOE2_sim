"""Regression tests for order-independent initial objective sight sync at tick 0."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict
import json
from pathlib import Path
import tempfile
import unittest

from sim import Grid, Order, Rules, Slot, World, acceptance, match, reset
from sim.objectives import Objectives
from sim.rules import digest
from sim.run import run
from sim.session import Session

RULES = Rules.load()

MIXED_OBJECTIVES = {
    "sites": [
        {"id": 1, "pos": [6.0, 6.0], "radius": 2.0},
        {"id": 2, "pos": [34.0, 6.0], "radius": 2.0},
        {"id": 3, "pos": [20.0, 22.0], "radius": 2.0},
    ],
    "site_rules": {"capture_s": 2.0, "hold_s": 5.0, "required": 1},
    "relics": [
        {"id": 11, "pos": [6.5, 6.0]},
        {"id": 12, "pos": [33.5, 6.0]},
        {"id": 13, "pos": [20.5, 22.5]},
    ],
    "relic_rules": {
        "carriers": ["villager"],
        "depositories": ["town_center"],
        "required": 1,
        "hold_s": 5.0,
    },
}


def cross_seat_world():
    w = World(
        Grid.plain(40, 26),
        [Slot(2, team=1), Slot(5, team=2), Slot(9, team=3)],
        rules=RULES,
        hz=4,
        victory="conquest",
        limit_s=60,
        systems={"objectives": deepcopy(MIXED_OBJECTIVES)},
    )
    tcs = {
        2: w.spawn(2, "town_center", (4, 18)),
        5: w.spawn(5, "town_center", (36, 18)),
        9: w.spawn(9, "town_center", (20, 4)),
    }
    # Seat 2 sees site 1 & relic 11 at sight edge (sight=5); seat 5 sees site 2 & relic 12;
    # site 3 & relic 13 are hidden from all seats.
    v2 = w.spawn(2, "villager", (6.0, 10.9))
    v5 = w.spawn(5, "villager", (34.0, 10.5))
    v9 = w.spawn(9, "villager", (20.5, 8.5))
    return w, tcs, {2: v2, 5: v5, 9: v9}


class InitialObjectiveSightTests(unittest.TestCase):
    def test_acceptance_skirmish_initial_checksum_independent_of_observe_order(self):
        opts = acceptance.inputs()
        cfg = next(acceptance.skirmishes(24))

        w_fwd, ctrl_fwd = match.setup(cfg, seed=17, trace=True, **opts)
        c0 = w_fwd.checksum()
        mem = w_fwd.systems.state()["state"]["objectives"]["memory"]
        self.assertEqual(mem, {"1": {"sites": {}, "relics": {}}, "2": {"sites": {}, "relics": {}}})
        w_fwd.observe(1)
        self.assertEqual(w_fwd.checksum(), c0)
        w_fwd.observe(2)
        self.assertEqual(w_fwd.checksum(), c0)

        w_rev, ctrl_rev = match.setup(cfg, seed=17, trace=True, **opts)
        w_rev.observe(2)
        self.assertEqual(w_rev.checksum(), c0)
        w_rev.observe(1)
        self.assertEqual(w_rev.checksum(), c0)

        w_raw, ctrl_raw = match.setup(cfg, seed=17, trace=True, **opts)
        for w, ctrl in ((w_raw, ctrl_raw), (w_fwd, ctrl_fwd), (w_rev, ctrl_rev)):
            run(w, ctrl, interval=cfg.interval, until=6)
        self.assertEqual(w_raw.checksum(), w_fwd.checksum())
        self.assertEqual(w_raw.checksum(), w_rev.checksum())
        self.assertEqual(w_raw.events, w_fwd.events)
        self.assertEqual(w_raw.events, w_rev.events)

    def test_legacy_and_non_objective_worlds_unchanged(self):
        def build(systems):
            w = World(Grid.plain(24, 16), [Slot(1), Slot(2)], rules=RULES, hz=4, systems=systems)
            w.spawn(1, "town_center", (4, 8))
            w.spawn(2, "town_center", (20, 8))
            w.spawn(1, "scout", (7.5, 8.5))
            w.spawn(2, "scout", (16.5, 8.5))
            return w

        for systems in (None, {}, {"exchange": {}, "endgame": {}}):
            with self.subTest(systems=systems):
                w1, w2 = build(systems), build(systems)
                self.assertIsNone(w1.objectives)
                base = w1.checksum()
                w1.observe(1)
                self.assertEqual(w1.checksum(), base)
                w1.observe(2)
                self.assertEqual(w1.checksum(), base)
                w2.observe(2)
                self.assertEqual(w2.checksum(), base)
                w2.observe(1)
                self.assertEqual(w2.checksum(), base)
                w1.advance(until=2)
                w2.advance(until=2)
                self.assertEqual(w1.checksum(), w2.checksum())

        self.assertEqual(build(None).checksum(), build({}).checksum())
        # Reassigning w.objectives on a legacy world must never hook into _refresh.
        legacy = build(None)
        legacy.objectives = {"external": True}
        self.assertEqual(legacy.checksum(), build(None).checksum())

    def test_visible_and_hidden_objectives_cross_seat_and_run_parity(self):
        w_raw, _, actors_raw = cross_seat_world()
        w_fwd, _, actors_fwd = cross_seat_world()
        w_rev, _, actors_rev = cross_seat_world()
        w_rep, _, actors_rep = cross_seat_world()

        c0 = w_fwd.checksum()
        for seat in (2, 5, 9):
            w_fwd.observe(seat)
            self.assertEqual(w_fwd.checksum(), c0)
        for seat in (9, 5, 2):
            w_rev.observe(seat)
            self.assertEqual(w_rev.checksum(), c0)
        for _ in range(3):
            for seat in (5, 9, 2):
                w_rep.observe(seat)
        self.assertEqual(w_rep.checksum(), c0)

        # Verify strict fog isolation: no unseen sites or relics leak across seats.
        v2 = w_fwd.observe(2).objectives
        v5 = w_fwd.observe(5).objectives
        v9 = w_fwd.observe(9).objectives
        self.assertEqual(v2, w_rev.observe(2).objectives)
        self.assertEqual(v5, w_rev.observe(5).objectives)
        self.assertEqual(v9, w_rev.observe(9).objectives)

        self.assertEqual([(s.id, s.visible, s.status, s.tick) for s in v2.sites],
                         [(1, True, "neutral", 0), (2, False, "unknown", -1), (3, False, "unknown", -1)])
        self.assertEqual([r.id for r in v2.relics], [11])
        self.assertEqual(v2.relic_memory, ())

        self.assertEqual([(s.id, s.visible, s.status, s.tick) for s in v5.sites],
                         [(1, False, "unknown", -1), (2, True, "neutral", 0), (3, False, "unknown", -1)])
        self.assertEqual([r.id for r in v5.relics], [12])
        self.assertEqual(v5.relic_memory, ())

        self.assertEqual([(s.id, s.visible, s.status, s.tick) for s in v9.sites],
                         [(1, False, "unknown", -1), (2, False, "unknown", -1), (3, False, "unknown", -1)])
        self.assertEqual(v9.relics, ())
        self.assertEqual(v9.relic_memory, ())

        # Unseen relic cannot be ordered even though seat 5 saw relic 12.
        probe, _, p_actors = cross_seat_world()
        self.assertEqual(
            [r for _, _, r in probe.issue({2: [Order(p_actors[2], "take_relic", 12)],
                                           9: [Order(p_actors[9], "take_relic", 13)]})],
            ["unknown_relic", "unknown_relic"],
        )

        # Move seat 2's unit out of sight on tick 1 so site 1 & relic 11 enter fog immediately.
        # Unobserved-at-tick-0 run must retain the exact same tick-0 memory as observed runs.
        for w, actors, read_every_tick in (
            (w_raw, actors_raw, False),
            (w_fwd, actors_fwd, False),
            (w_rev, actors_rev, False),
            (w_rep, actors_rep, True),
        ):
            w.step({2: [Order(actors[2], "move", point=(6.0, 16.0))]})
            if read_every_tick:
                for seat in (9, 2, 5):
                    w.observe(seat)
            for _ in range(7):
                w.step()
                if read_every_tick:
                    for seat in (9, 2, 5):
                        w.observe(seat)

        for other in (w_fwd, w_rev, w_rep):
            self.assertEqual(w_raw.checksum(), other.checksum())
            self.assertEqual(w_raw.events, other.events)
            for seat in (2, 5, 9):
                self.assertEqual(w_raw.observe(seat), other.observe(seat))

        after2 = w_raw.observe(2).objectives
        site1 = next(s for s in after2.sites if s.id == 1)
        self.assertFalse(site1.visible)
        self.assertEqual((site1.status, site1.tick), ("neutral", 0))
        self.assertEqual([(r.id, r.tick) for r in after2.relic_memory], [(11, 0)])

    def test_no_recursion_no_repeated_visibility_and_non_initial_timing(self):
        w, _, _ = cross_seat_world()
        vis_calls = 0
        sync_calls = 0
        real_vis = w._visibility
        real_sync = w.systems.objectives.sync

        def counted_vis():
            nonlocal vis_calls
            vis_calls += 1
            return real_vis()

        def counted_sync(world):
            nonlocal sync_calls
            sync_calls += 1
            return real_sync(world)

        w._visibility = counted_vis
        w.systems.objectives.sync = counted_sync

        c0 = w.checksum()
        self.assertEqual((vis_calls, sync_calls), (1, 1))
        for _ in range(5):
            for seat in (2, 5, 9):
                w.observe(seat)
        self.assertEqual(w.checksum(), c0)
        self.assertEqual((vis_calls, sync_calls), (1, 1))

        # Spawning a new unit at tick 0 marks dirty and triggers one clean re-sync.
        w.spawn(9, "scout", (20.5, 21.5))
        c1 = w.checksum()
        self.assertNotEqual(c1, c0)
        self.assertEqual((vis_calls, sync_calls), (2, 2))
        self.assertEqual([r.id for r in w.observe(9).objectives.relics], [13])
        self.assertEqual(w.checksum(), c1)
        self.assertEqual((vis_calls, sync_calls), (2, 2))

        # Direct objectives.sync(w) on a dirty tick-0 world must neither recurse nor double-sync.
        w_direct, _, _ = cross_seat_world()
        direct_vis = 0
        sight_seats = []
        rv = w_direct._visibility
        rs = w_direct.systems.objectives._sync_sight

        def cv():
            nonlocal direct_vis
            direct_vis += 1
            return rv()

        def cs(world, owner):
            sight_seats.append(owner)
            return rs(world, owner)

        w_direct._visibility = cv
        w_direct.systems.objectives._sync_sight = cs
        w_direct.objectives.sync(w_direct)
        self.assertEqual(direct_vis, 1)
        self.assertEqual(sight_seats, [2, 5, 9])

        # Non-initial ticks keep Systems.finish timing: _refresh itself does not call sync().
        w.step()
        sync_after_step = sync_calls
        w._dirty = True
        w._refresh()
        self.assertEqual(sync_calls, sync_after_step)

    def test_mirror_match_initial_sight_and_parity(self):
        opts = acceptance.inputs()
        cfg = next(acceptance.skirmishes(12))
        rows = []
        for reverse in (False, True):
            w_a, ctrl_a = match.setup(cfg, seed=17, reverse=reverse, trace=True, **opts)
            w_b, ctrl_b = match.setup(cfg, seed=17, reverse=reverse, trace=True, **opts)
            c0 = w_a.checksum()
            w_a.observe(1)
            self.assertEqual(w_a.checksum(), c0)
            w_a.observe(2)
            self.assertEqual(w_a.checksum(), c0)
            w_b.observe(2)
            self.assertEqual(w_b.checksum(), c0)
            w_b.observe(1)
            self.assertEqual(w_b.checksum(), c0)
            row = acceptance.settle(w_a, ctrl_a, cfg.interval)
            run(w_b, ctrl_b, interval=cfg.interval)
            self.assertEqual(w_a.checksum(), w_b.checksum())
            rows.append(dict(mode="match", config=asdict(cfg), reverse=reverse, **row))
        pair, = acceptance.pairs(rows)
        self.assertTrue(pair["equal"], pair["changed"])

    def test_session_serialization_and_replay_with_visible_and_hidden_objectives(self):
        scenario = {
            "schema": "sim.scenario.v1",
            "map": {"width": 40, "height": 26},
            "hz": 4,
            "victory": "conquest",
            "limit_s": 60,
            "systems": {"objectives": deepcopy(MIXED_OBJECTIVES)},
            "slots": [{"id": 2, "team": 1}, {"id": 5, "team": 2}, {"id": 9, "team": 3}],
            "units": [
                {"label": "tc2", "owner": 2, "kind": "town_center", "pos": [4, 18]},
                {"label": "tc5", "owner": 5, "kind": "town_center", "pos": [36, 18]},
                {"label": "tc9", "owner": 9, "kind": "town_center", "pos": [20, 4]},
                {"label": "v2", "owner": 2, "kind": "villager", "pos": [6.0, 10.9]},
                {"label": "v5", "owner": 5, "kind": "villager", "pos": [34.0, 10.5]},
                {"label": "v9", "owner": 9, "kind": "villager", "pos": [20.5, 8.5]},
            ],
        }
        raw = reset(scenario, rules=RULES)
        raw_checksum = raw.checksum()
        # Objectives.state / from_state serialization interface stays intact.
        state = raw.objectives.state()
        self.assertEqual(Objectives.from_state(json.loads(json.dumps(state))).state(), state)

        s = Session.scenario(scenario, rules=RULES.export(), manual=[2, 5, 9])
        self.assertEqual(s._world.checksum(), raw_checksum)
        v2_id = next(u.id for u in s.observe(2).own if u.kind == "villager")
        s.step({2: [Order(v2_id, "take_relic", 11)], 5: [], 9: []})
        self.assertEqual([r.accepted for r in s.receipts(2)], [True])
        for _ in range(4):
            s.step({2: [], 5: [], 9: []})
        # Seat 9 still never saw relic 11 or hidden relic 13.
        self.assertEqual(s.observe(9).objectives.relics, ())
        self.assertEqual(s.observe(9).objectives.relic_memory, ())

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "initial_sight.session.json"
            saved_digest = s.save(path)
            loaded = Session.load(path, expected=saved_digest)
            self.assertEqual(loaded.checksum, s.checksum)
            self.assertEqual(loaded.dumps(), s.dumps())
            for seat in (2, 5, 9):
                self.assertEqual(loaded.observe(seat), s.observe(seat))
                frames = Session.replay(path, seat, expected=saved_digest)
                self.assertEqual(frames[-1].view, s.observe(seat))
                self.assertEqual(digest(asdict(frames[0].view)),
                                 digest(asdict(raw.observe(seat))))
            fork = loaded.fork()
            fork.step({2: [], 5: [], 9: []})
            loaded.step({2: [], 5: [], 9: []})
            self.assertEqual(fork.checksum, loaded.checksum)


if __name__ == "__main__":
    unittest.main()
