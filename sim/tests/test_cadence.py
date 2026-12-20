"""Tests for per-seat command cadence, reaction delay, rate limits and execution measurement."""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim import arena, match
from sim.cadence import (
    CadenceConfig,
    CadencePolicy,
    UNLIMITED,
    measure_trace,
    wrap_controllers,
)
from sim.rules import digest
from sim.run import run
from sim.session import Limits, ReplayError, Session


def _trajectory_digest(world):
    stream = sha256()

    def sample(w):
        state = [(u.id, u.kind, u.x, u.y, u.hp, u.inside, u.cargo) for u in w.units.values()]
        stream.update(bytes.fromhex(digest([w.tick, state, w.events])))

    return stream, sample


def _duel_scenario(*, hidden=False, hz=4, limit_s=30, enemy_pos=None, enemy_hp=100,
                   victory="sandbox"):
    data = dict(
        schema="sim.scenario.v1",
        map=dict(width=48, height=24),
        seed=91,
        slots=[dict(id=2, stock=[500, 500, 200, 200]), dict(id=7, stock=[500, 500, 200, 200])],
        hz=hz,
        limit_s=limit_s,
        victory=victory,
        units=[
            dict(label="k1", kind="knight", owner=2, pos=[8.5, 10.5], hp=100),
            dict(label="k2", kind="knight", owner=2, pos=[8.5, 12.5], hp=100),
            dict(label="e1", kind="knight", owner=7, pos=enemy_pos or [12.5, 10.5], hp=enemy_hp),
        ],
        nodes=[dict(label="wood1", kind="wood", pos=[10.5, 8.5], amount=100)],
    )
    if hidden:
        data["units"].insert(0, dict(label="h_bar", kind="barracks", owner=7, pos=[40.5, 18.5]))
        data["units"].insert(1, dict(label="h_arc", kind="archer", owner=7, pos=[38.5, 18.5]))
        data["nodes"].insert(0, dict(label="h_gold", kind="gold", pos=[39.5, 14.5], amount=800))
    return data


class ScriptedPolicy:
    """Stateful deepcopyable policy emitting scripted orders by call index or tick."""

    def __init__(self, script=None):
        self.script = list(script or ())
        self.calls = 0
        self.seen_ticks = []

    def __call__(self, view):
        self.calls += 1
        self.seen_ticks.append(view.tick)
        if not self.script:
            return ()
        fn = self.script[min(self.calls - 1, len(self.script) - 1)]
        return fn(view) if callable(fn) else fn


class ConfigAndBindingTests(unittest.TestCase):
    def test_config_defaults_and_validation(self):
        self.assertFalse(UNLIMITED.enabled)
        self.assertFalse(CadenceConfig().enabled)
        self.assertTrue(CadenceConfig(min_decision_interval_s=0.5).enabled)
        self.assertTrue(CadenceConfig(reaction_delay_s=0.25).enabled)
        self.assertTrue(CadenceConfig(orders_per_minute=20).enabled)
        self.assertTrue(CadenceConfig(burst_limit=3, burst_window_s=2.0).enabled)
        self.assertFalse(CadenceConfig(orders_per_minute=5, reaction_delay_s=2.0, enabled=False).enabled)

        for bad in (
            dict(enabled="yes"),
            dict(min_decision_interval_s=-0.1),
            dict(reaction_delay_s=float("nan")),
            dict(burst_limit=3),
            dict(burst_window_s=2.0),
            dict(burst_limit=3, burst_window_s=0.0),
            dict(burst_limit=-1, burst_window_s=2.0),
            dict(orders_per_minute=-5),
            dict(reaction_delay_s=1.0, order_ttl_s=0.5),
            dict(overflow="reject"),
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    CadenceConfig(**bad)

        with self.assertRaises(TypeError):
            CadencePolicy("not_callable")
        with self.assertRaises(TypeError):
            CadencePolicy(lambda v: (), "bad_config")

    def test_wrapper_rejects_cross_seat_cross_hz_and_non_advancing_tick(self):
        w_a = World(Grid.plain(24, 16), [Slot(2), Slot(7)], hz=4, seed=1)
        w_a.spawn(2, "knight", (5.5, 5.5))
        w_a.spawn(7, "knight", (15.5, 5.5))
        w_b = World(Grid.plain(24, 16), [Slot(2)], hz=2, seed=1)
        w_b.spawn(2, "knight", (5.5, 5.5))

        wrapped = CadencePolicy(lambda v: (), CadenceConfig(enabled=True))
        wrapped(w_a.observe(2))
        with self.assertRaisesRegex(ValueError, "seat"):
            wrapped(w_a.observe(7))
        with self.assertRaisesRegex(ValueError, "tick"):
            wrapped(w_a.observe(2))
        w_b.step()
        with self.assertRaisesRegex(ValueError, "hz"):
            wrapped(w_b.observe(2))


class TransparentDisabledTests(unittest.TestCase):
    def test_disabled_wrapper_matches_raw_run_trajectory_digest_exactly(self):
        cfg = match.Match(
            teams=(1, 2),
            strategies=("rush", "balanced"),
            terrain="open",
            limit_s=45,
            hz=2,
            interval=3,
        )
        w_raw, bots_raw = match.setup(cfg, seed=101, trace=True)
        h_raw, sample_raw = _trajectory_digest(w_raw)
        res_raw = run(w_raw, bots_raw, interval=cfg.interval, sample=sample_raw)

        for label, cad_cfg in (
            ("default_unlimited", UNLIMITED),
            ("explicit_disabled", CadenceConfig(
                enabled=False, min_decision_interval_s=9.0, reaction_delay_s=3.0,
                burst_limit=1, burst_window_s=10.0, orders_per_minute=2,
            )),
        ):
            with self.subTest(label=label):
                w_wrap, bots_wrap = match.setup(cfg, seed=101, trace=True)
                wrapped = wrap_controllers(bots_wrap, cad_cfg)
                h_wrap, sample_wrap = _trajectory_digest(w_wrap)
                res_wrap = run(w_wrap, wrapped, interval=cfg.interval, sample=sample_wrap)

                self.assertEqual(h_raw.hexdigest(), h_wrap.hexdigest())
                self.assertEqual(w_raw.checksum(), w_wrap.checksum())
                self.assertEqual(w_raw.events, w_wrap.events)
                self.assertEqual(res_raw, res_wrap)
                for seat in (1, 2):
                    rep = wrapped[seat].report(duration_ticks=w_wrap.tick)
                    self.assertFalse(rep["enabled"])
                    self.assertEqual(rep["seat"], seat)
                    self.assertEqual(rep["hz"], 2)
                    self.assertEqual(rep["skipped_decisions"], 0)
                    self.assertGreater(rep["effective_orders"], 0)

    def test_disabled_wrapper_matches_raw_session_exactly(self):
        cfg = arena.Arena(
            arena.Army("knight:3", "focus"),
            arena.Army("pikeman:4", "charge"),
            distance=8,
            limit_s=18,
            hz=4,
            interval=1.0,
        )
        raw_session = Session.arena(cfg, seed=17)
        while not raw_session.done:
            raw_session.step()

        # Reconstruct identical controllers via arena.setup and wrap them disabled in Session.
        _, bots = arena.setup(cfg, seed=17)
        wrapped_session = Session.arena(
            cfg,
            seed=17,
            manual=(),
            policies=wrap_controllers(bots, UNLIMITED),
        )
        while not wrapped_session.done:
            wrapped_session.step()

        self.assertEqual(raw_session.referee_events(), wrapped_session.referee_events())
        self.assertEqual(raw_session.referee_report(), wrapped_session.referee_report())
        for seat in (1, 2):
            self.assertEqual(raw_session.frame(seat), wrapped_session.frame(seat))


class CadenceTimingAndWindowTests(unittest.TestCase):
    def test_min_decision_interval_and_reaction_delay_scale_with_hz(self):
        for hz in (2, 4, 10):
            with self.subTest(hz=hz):
                w = World(Grid.plain(32, 16), [Slot(5), Slot(11)], hz=hz, seed=3)
                u = w.spawn(5, "knight", (4.5, 8.5))
                w.spawn(11, "knight", (26.5, 8.5))

                inner = ScriptedPolicy([
                    lambda v: [Order(u, "move", point=(6.0 + v.tick / v.hz, 8.5))],
                ])
                cfg = CadenceConfig(min_decision_interval_s=1.5, reaction_delay_s=0.5)
                wrapped = CadencePolicy(inner, cfg)

                dispatched_at = []
                # Step 1 tick at a time for 4.0 game seconds.
                for _ in range(4 * hz + 1):
                    out = wrapped(w.observe(5))
                    if out:
                        dispatched_at.append((w.tick, out[0].point))
                    w.advance({5: out}, until=(w.tick + 1) / hz)

                interval_ticks = round(1.5 * hz)
                delay_ticks = round(0.5 * hz)
                expected_decisions = list(range(0, 4 * hz + 1, interval_ticks))
                self.assertEqual(inner.seen_ticks, expected_decisions)
                expected_dispatches = [
                    t + delay_ticks for t in expected_decisions if t + delay_ticks <= 4 * hz
                ]
                self.assertEqual([t for t, _ in dispatched_at], expected_dispatches)

                rep = wrapped.report(duration_ticks=w.tick)
                self.assertEqual(rep["hz"], hz)
                self.assertAlmostEqual(rep["mean_reaction_delay_s"], 0.5, places=6)
                self.assertAlmostEqual(rep["max_reaction_delay_s"], 0.5, places=6)
                self.assertEqual(rep["decisions"], len(expected_decisions))
                self.assertEqual(rep["skipped_decisions"], (4 * hz + 1) - len(expected_decisions))

    def test_burst_and_opm_windows_enforced_without_token_bucket_overshoot(self):
        # 5 mobile units issuing distinct moves every 1 second for 90 seconds at hz=2.
        w = World(Grid.plain(40, 24), [Slot(3), Slot(9)], hz=2, limit_s=100, seed=5)
        units = [w.spawn(3, "knight", (4.5, 4.5 + i * 2)) for i in range(5)]
        w.spawn(9, "knight", (34.5, 10.5))

        def spam_distinct(view):
            dx = 10.0 + (view.tick % 17) * 0.5
            return [Order(uid, "move", point=(dx, 4.5 + i * 2)) for i, uid in enumerate(units)]

        cfg = CadenceConfig(burst_limit=3, burst_window_s=5.0, orders_per_minute=10, overflow="drop")
        wrapped = CadencePolicy(spam_distinct, cfg)
        run(w, {3: wrapped}, interval=1.0, until=90)

        rep = wrapped.report(duration_ticks=w.tick)
        trace_stats = measure_trace(w.events, hz=w.hz, duration_ticks=w.tick, burst_window_s=5.0)
        seat3 = trace_stats["seats"][3]

        self.assertLessEqual(rep["peak_burst_orders"], 3)
        self.assertLessEqual(rep["peak_orders_per_minute"], 10)
        self.assertLessEqual(seat3["peak_submitted_burst"], 3)
        self.assertLessEqual(seat3["peak_effective_burst"], 3)
        self.assertLessEqual(seat3["peak_submitted_per_minute"], 10)
        self.assertLessEqual(seat3["peak_effective_per_minute"], 10)
        self.assertGreater(rep["rate_limited_orders"], 0)
        self.assertGreater(seat3["accepted_effective_orders"], 10)  # >1 min elapsed, so >10 total allowed
        self.assertLessEqual(seat3["accepted_effective_orders"], 20)  # <=2 windows in 90s

    def test_overflow_defer_and_order_ttl_expiration(self):
        w = World(Grid.plain(32, 16), [Slot(2), Slot(7)], hz=4, seed=7)
        u1 = w.spawn(2, "knight", (4.5, 6.5))
        u2 = w.spawn(2, "knight", (4.5, 9.5))
        u3 = w.spawn(2, "knight", (4.5, 12.5))
        w.spawn(7, "knight", (26.5, 8.5))

        # Emit 3 orders once at tick 0; burst allows 1 every 1.0s (4 ticks); TTL is 1.5s (6 ticks).
        # Reaction delay is 0.5s (2 ticks):
        # - tick 2: u1 dispatches (lag 0.5s); u2, u3 deferred.
        # - tick 6: burst window clears (6 - 2 = 4 >= 4), u2 dispatches (lag 1.5s, <= TTL 1.5s); u3 deferred.
        # - tick 7: u3 exceeds expires_tick=6 -> expires!
        inner = ScriptedPolicy([
            [
                Order(u1, "move", point=(12.5, 6.5)),
                Order(u2, "move", point=(12.5, 9.5)),
                Order(u3, "move", point=(12.5, 12.5)),
            ],
            (),
        ])
        cfg = CadenceConfig(
            reaction_delay_s=0.5,
            burst_limit=1,
            burst_window_s=1.0,
            order_ttl_s=1.5,
            overflow="defer",
        )
        wrapped = CadencePolicy(inner, cfg)

        sent = {}
        for _ in range(10):
            out = wrapped(w.observe(2))
            if out:
                sent[w.tick] = out
            w.advance({2: out}, until=(w.tick + 1) / 4)

        self.assertEqual(list(sent.keys()), [2, 6])
        self.assertEqual(sent[2][0].actor, u1)
        self.assertEqual(sent[6][0].actor, u2)
        rep = wrapped.report(duration_ticks=w.tick)
        self.assertEqual(rep["dispatched_orders"], 2)
        self.assertEqual(rep["expired_orders"], 1)
        self.assertEqual(rep["dropped_by_reason"]["expired"], 1)
        self.assertEqual(rep["pending_orders"], 0)


class DuplicateReceiptAndExecutionTests(unittest.TestCase):
    def test_duplicate_orders_do_not_masquerade_as_effective_or_started(self):
        for enabled in (False, True):
            with self.subTest(enabled=enabled):
                s = Session.scenario(_duel_scenario(hz=4, limit_s=12), manual=[2])
                k1 = s.observe(2).own[0].id
                # Spam the exact same move order every step for 6 steps.
                spam = ScriptedPolicy([
                    lambda v: [Order(k1, "move", point=(30.5, 10.5))],
                ])
                cfg = CadenceConfig(enabled=enabled, orders_per_minute=2 if enabled else None)
                wrapped = CadencePolicy(spam, cfg)

                for _ in range(6):
                    orders = wrapped(s.observe(2))
                    s.step({2: orders}, ticks=1)
                    wrapped.record_receipts(s.receipts(2), view=s.observe(2))

                rep = wrapped.report(duration_ticks=s.tick)
                tr = measure_trace(s.referee_events(), hz=s.hz, duration_ticks=s.tick)[
                    "seats"
                ][2]

                self.assertEqual(rep["submitted_orders"], 6)
                self.assertEqual(rep["effective_orders"], 1)
                self.assertEqual(rep["duplicate_orders"], 5)
                self.assertEqual(rep["accepted_orders"], 1)
                self.assertEqual(rep["started_orders"], 1)
                if enabled:
                    self.assertEqual(rep["dispatched_orders"], 1)
                    self.assertEqual(rep["accepted_duplicate_orders"], 0)
                    self.assertEqual(tr["accepted_duplicate_orders"], 0)
                else:
                    self.assertEqual(rep["dispatched_orders"], 6)
                    self.assertEqual(rep["accepted_duplicate_orders"], 5)
                    self.assertEqual(tr["accepted_duplicate_orders"], 5)
                self.assertEqual(tr["accepted_effective_orders"], 1)
                self.assertEqual(tr["started_orders"], 1)

    def test_repeating_delayed_order_does_not_starve_due_tick(self):
        w = World(Grid.plain(32, 16), [Slot(2), Slot(7)], hz=4, seed=4)
        u = w.spawn(2, "knight", (5.5, 8.5))
        w.spawn(7, "knight", (25.5, 8.5))
        repeat = ScriptedPolicy([lambda v: [Order(u, "move", point=(20.5, 8.5))]])
        wrapped = CadencePolicy(repeat, CadenceConfig(reaction_delay_s=0.75))  # 3 ticks

        dispatched_ticks = []
        for _ in range(6):
            out = wrapped(w.observe(2))
            if out:
                dispatched_ticks.append(w.tick)
            w.advance({2: out}, until=(w.tick + 1) / 4)

        self.assertEqual(dispatched_ticks, [3])
        rep = wrapped.report(duration_ticks=w.tick)
        self.assertEqual(rep["dispatched_orders"], 1)
        self.assertGreaterEqual(rep["duplicate_orders"], 2)

    def test_accepted_rejected_and_actually_started_reported_separately(self):
        # Unit 1: free knight moves -> accepted & started.
        # Unit 2: knight boxed in by walls -> move accepted, NOT started (blocked!).
        # Unit 3: town_center tries to train villager with 0 food -> rejected ("resources").
        # Unit 4: barracks trains militia with enough stock -> accepted & started ("queued").
        cfg = dict(
            schema="sim.scenario.v1",
            map=dict(width=30, height=22),
            seed=22,
            slots=[dict(id=2, stock=[60, 0, 20, 0]), dict(id=7)],
            hz=4,
            limit_s=10,
            units=[
                dict(label="free_k", kind="knight", owner=2, pos=[5.5, 5.5]),
                dict(label="trapped_k", kind="knight", owner=2, pos=[12.5, 12.5]),
                dict(label="tc", kind="town_center", owner=2, pos=[5.0, 16.0]),
                dict(label="bar", kind="barracks", owner=2, pos=[20.5, 16.5]),
                dict(label="opp", kind="knight", owner=7, pos=[26.5, 5.5]),
                # 8 walls completely boxing in trapped_k at (12.5, 12.5).
                *[
                    dict(label=f"w_{dx}_{dy}", kind="wall", owner=2, pos=[12.5 + dx, 12.5 + dy])
                    for dx in (-1, 0, 1)
                    for dy in (-1, 0, 1)
                    if not (dx == 0 and dy == 0)
                ],
            ],
        )
        s = Session.scenario(cfg, manual=[2])
        by_kind = {}
        for u in s.observe(2).own:
            by_kind.setdefault(u.kind, []).append(u)
        free_k = min(by_kind["knight"], key=lambda u: u.pos[0]).id
        trapped_k = max(by_kind["knight"], key=lambda u: u.pos[0]).id
        tc_id = by_kind["town_center"][0].id
        bar_id = by_kind["barracks"][0].id

        # militia costs (60 food, 0 wood, 20 gold), leaving (0, 0, 0, 0) so villager (50 food) rejects!
        plan = ScriptedPolicy([
            [
                Order(free_k, "move", point=(9.5, 5.5)),
                Order(trapped_k, "move", point=(20.5, 12.5)),
                Order(bar_id, "train", item="militia"),
                Order(tc_id, "train", item="villager"),
            ],
            (),
        ])
        wrapped = CadencePolicy(plan, CadenceConfig(enabled=True))

        for _ in range(4):
            orders = wrapped(s.observe(2))
            s.step({2: orders}, ticks=1)
            wrapped.record_receipts(s.receipts(2), view=s.observe(2))

        rep = wrapped.report(duration_ticks=s.tick)
        tr = measure_trace(s.referee_events(), hz=s.hz, duration_ticks=s.tick)["seats"][2]

        self.assertEqual(rep["dispatched_orders"], 4)
        self.assertEqual(rep["accepted_orders"], 3)
        self.assertEqual(rep["rejected_orders"], 1)
        self.assertEqual(rep["rejected_by_reason"], {"resources": 1})
        self.assertEqual(rep["started_orders"], 2)  # free_k moved + barracks queued militia
        self.assertEqual(rep["accepted_not_started_orders"], 1)  # trapped_k accepted, never started

        self.assertEqual(tr["submitted_orders"], 4)
        self.assertEqual(tr["accepted_effective_orders"], 3)
        self.assertEqual(tr["rejected_orders"], 1)
        self.assertEqual(tr["rejected_by_reason"], {"resources": 1})
        self.assertEqual(tr["started_orders"], 2)
        self.assertEqual(tr["accepted_not_started_orders"], 1)

        # Also verify pure view-based reconciliation (without record_receipts) matches counts!
        w_view = World(Grid.plain(30, 22), [Slot(2, stock=(60, 0, 20, 0)), Slot(7)], hz=4, seed=22)
        fk = w_view.spawn(2, "knight", (5.5, 5.5))
        tk = w_view.spawn(2, "knight", (12.5, 12.5))
        tc = w_view.spawn(2, "town_center", (5.0, 16.0))
        bar = w_view.spawn(2, "barracks", (20.5, 16.5))
        w_view.spawn(7, "knight", (26.5, 5.5))
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                if dx or dy:
                    w_view.spawn(2, "wall", (12.5 + dx, 12.5 + dy))
        view_plan = ScriptedPolicy([
            [
                Order(fk, "move", point=(9.5, 5.5)),
                Order(tk, "move", point=(20.5, 12.5)),
                Order(bar, "train", item="militia"),
                Order(tc, "train", item="villager"),
            ],
            (),
        ])
        view_wrapped = CadencePolicy(view_plan, CadenceConfig(enabled=True))
        run(w_view, {2: view_wrapped}, interval=0.25, until=1.25)
        vrep = view_wrapped.report(duration_ticks=w_view.tick)
        self.assertEqual(vrep["accepted_orders"], 3)
        self.assertEqual(vrep["rejected_orders"], 1)
        self.assertEqual(vrep["started_orders"], 2)
        self.assertEqual(vrep["accepted_not_started_orders"], 1)


class QueueSafetyAndInformationIsolationTests(unittest.TestCase):
    def test_delay_queue_cancellation_supersede_and_vanished_targets(self):
        w = World(Grid.plain(48, 24), [Slot(2, stock=(500, 500, 200, 200)), Slot(7)], hz=4, seed=9)
        k1 = w.spawn(2, "knight", (8.5, 8.5))
        k2 = w.spawn(2, "knight", (8.5, 10.5))
        v1 = w.spawn(2, "villager", (8.5, 12.5))
        site = w.spawn(2, "house", (11.0, 12.0), hp=1, foundation=True)
        wood = w.resource("wood", (10.5, 14.5), 50)
        enemy = w.spawn(7, "archer", (12.5, 8.5))

        res_handle = w.resource_handle(2, wood)
        enemy_handle = w.contact_id(2, enemy)

        # Tick 0: queue attack(enemy), move(k2), finish(site), gather(wood) with 1.0s (4 ticks) delay.
        # Tick 1: supersede k2 with idle (its current order -> cancels pending move without emitting),
        #         and manually cancel nothing yet; kill enemy, finish site, deplete wood before tick 4.
        inner = ScriptedPolicy([
            [
                Order(k1, "attack", enemy_handle),
                Order(k2, "move", point=(20.5, 10.5)),
                Order(v1, "finish", site),
            ],
            [Order(k2, "idle")],
            (),
        ])
        wrapped = CadencePolicy(inner, CadenceConfig(reaction_delay_s=1.0))

        self.assertEqual(wrapped(w.observe(2)), ())
        self.assertEqual(len(wrapped.pending), 3)
        w.step()

        # Supersede k2's pending move back to idle.
        self.assertEqual(wrapped(w.observe(2)), ())
        self.assertEqual(len(wrapped.pending), 2)
        w.step()

        # Enemy dies and foundation completes while delayed orders are still in queue.
        w.kill(w.units[enemy], 0)
        w.units[site].builders_needed = 0
        w.units[site].hp = w.spec(w.units[site]).hp
        w._dirty = True
        self.assertEqual(wrapped(w.observe(2)), ())
        self.assertEqual(len(wrapped.pending), 0)

        # Now test resource depletion and explicit cancel_pending().
        w.step()
        gather_policy = ScriptedPolicy([
            [Order(v1, "gather", res_handle), Order(k1, "move", point=(20.5, 8.5))],
            (),
        ])
        w2 = CadencePolicy(gather_policy, CadenceConfig(reaction_delay_s=1.0))
        self.assertEqual(w2(w.observe(2)), ())
        self.assertEqual(len(w2.pending), 2)
        self.assertEqual(w2.cancel_pending(actor=k1), 1)
        self.assertEqual(len(w2.pending), 1)
        w.nodes[wood].amount = 0
        w._dirty = True
        w.step()
        self.assertEqual(w2(w.observe(2)), ())
        self.assertEqual(len(w2.pending), 0)

        rep1 = wrapped.report(duration_ticks=w.tick)
        self.assertEqual(rep1["cancelled_orders"], 1)
        self.assertEqual(rep1["dropped_invalid"], 2)
        self.assertEqual(rep1["dropped_by_reason"]["target_not_visible"], 1)
        self.assertEqual(rep1["dropped_by_reason"]["target_finished"], 1)
        self.assertEqual(rep1["dispatched_orders"], 0)

        rep2 = w2.report(duration_ticks=w.tick)
        self.assertEqual(rep2["cancelled_orders"], 1)
        self.assertEqual(rep2["dropped_invalid"], 1)
        self.assertEqual(rep2["dropped_by_reason"]["resource_depleted"], 1)
        self.assertEqual(rep2["dispatched_orders"], 0)

    def test_no_information_leak_from_hidden_enemy_or_fog_death(self):
        # Paired worlds A (no hidden enemy) and B (hidden barracks, archer, gold outside sight).
        sa = Session.scenario(_duel_scenario(hidden=False, hz=4, limit_s=12), manual=[2])
        sb = Session.scenario(_duel_scenario(hidden=True, hz=4, limit_s=12), manual=[2])

        def attack_first(view):
            enemies = [c for c in view.visible if c.owner not in view.allies]
            if not enemies:
                return ()
            return [Order(view.own[0].id, "attack", enemies[0].id)]

        cfg = CadenceConfig(
            min_decision_interval_s=0.5,
            reaction_delay_s=0.5,
            burst_limit=2,
            burst_window_s=3.0,
            orders_per_minute=12,
        )
        pa = CadencePolicy(attack_first, cfg)
        pb = CadencePolicy(attack_first, cfg)

        for _ in range(10):
            oa = pa(sa.observe(2))
            ob = pb(sb.observe(2))
            self.assertEqual(oa, ob)
            sa.step({2: oa}, ticks=1)
            sb.step({2: ob}, ticks=1)
            pa.record_receipts(sa.receipts(2), view=sa.observe(2))
            pb.record_receipts(sb.receipts(2), view=sb.observe(2))
            self.assertEqual(sa.frame(2), sb.frame(2))

        self.assertEqual(pa.report(duration_ticks=sa.tick), pb.report(duration_ticks=sb.tick))
        self.assertEqual(pa.pending, pb.pending)
        self.assertNotEqual(sa.referee_events(), sb.referee_events())

        # Paired fog test: enemy walks into fog (alive) vs enemy dies in fog -> identical drop reason!
        wa = World(Grid.plain(48, 24), [Slot(2), Slot(7)], hz=4, seed=13)
        k = wa.spawn(2, "knight", (8.5, 10.5))
        e = wa.spawn(7, "archer", (15.2, 10.5))  # inside knight sight (7 tiles), exits within 0.5s
        wb = wa.fork()

        def attack_once(view):
            if view.tick == 0 and view.visible:
                return [Order(k, "attack", view.visible[0].id)]
            return ()

        ca = CadencePolicy(attack_once, CadenceConfig(reaction_delay_s=0.75))
        cb = CadencePolicy(attack_once, CadenceConfig(reaction_delay_s=0.75))
        self.assertEqual(ca(wa.observe(2)), ())
        self.assertEqual(cb(wb.observe(2)), ())
        # World A: enemy walks out of sight (still alive in fog).
        wa.advance({7: [Order(e, "move", point=(30.5, 10.5))]}, until=0.75)
        # World B: enemy dies while out of sight (first moves out, then killed).
        wb.advance({7: [Order(e, "move", point=(30.5, 10.5))]}, until=0.5)
        wb.kill(wb.units[e], 0)
        wb.advance(until=0.75)

        self.assertEqual(wa.observe(2), wb.observe(2))
        self.assertEqual(ca(wa.observe(2)), ())
        self.assertEqual(cb(wb.observe(2)), ())
        self.assertEqual(ca.report(duration_ticks=wa.tick), cb.report(duration_ticks=wb.tick))
        self.assertEqual(ca.report()["dropped_by_reason"], {"target_not_visible": 1})


class MultiSeatConflictAndForkIsolationTests(unittest.TestCase):
    def test_non_contiguous_seats_conflicts_and_session_fork_isolation(self):
        cfg = dict(
            schema="sim.scenario.v1",
            map=dict(width=44, height=24),
            seed=55,
            slots=[
                dict(id=2, team=10, stock=[500, 500, 200, 200]),
                dict(id=7, team=20, stock=[500, 500, 200, 200]),
                dict(id=44, team=10, stock=[500, 500, 200, 200]),
            ],
            hz=4,
            limit_s=20,
            units=[
                dict(label="u2a", kind="knight", owner=2, pos=[6.5, 6.5]),
                dict(label="u2b", kind="knight", owner=2, pos=[6.5, 10.5]),
                dict(label="tc2", kind="town_center", owner=2, pos=[4.0, 16.0]),
                dict(label="u7", kind="knight", owner=7, pos=[36.5, 10.5]),
                dict(label="u44", kind="knight", owner=44, pos=[6.5, 18.5]),
            ],
        )

        # Seat 2 emits a same-batch conflict on u2a, a valid move on u2b, and two sequential trains.
        class Seat2Policy:
            def __init__(self):
                self.step_no = 0

            def __call__(self, view):
                self.step_no += 1
                knights = sorted((u.id for u in view.own if u.kind == "knight"))
                tc = next(u.id for u in view.own if u.kind == "town_center")
                if self.step_no == 1:
                    return [
                        Order(knights[0], "idle"),
                        Order(knights[0], "guard"),  # conflicts with idle on knights[0]!
                        Order(knights[1], "move", point=(16.5, 10.5)),
                        Order(tc, "train", item="villager"),
                    ]
                if self.step_no == 2:
                    return [Order(tc, "train", item="villager")]
                return [Order(knights[1], "move", point=(16.5 + self.step_no, 10.5))]

        class SeatMovePolicy:
            def __init__(self, target_x):
                self.target_x = target_x
                self.n = 0

            def __call__(self, view):
                self.n += 1
                return [Order(view.own[0].id, "move", point=(self.target_x + self.n * 0.5, view.own[0].pos[1]))]

        policies = {
            2: CadencePolicy(Seat2Policy(), CadenceConfig(reaction_delay_s=0.5, orders_per_minute=12)),
            7: CadencePolicy(SeatMovePolicy(20.0), CadenceConfig(burst_limit=1, burst_window_s=2.0)),
            44: CadencePolicy(SeatMovePolicy(14.0), UNLIMITED),
        }

        parent = Session.scenario(cfg, manual=(), policies=policies)
        twin = Session.scenario(cfg, manual=(), policies=policies)

        # Step 1 tick: seat 2's orders are now sitting inside its delay queue (due at tick 2)!
        parent.step(ticks=1)
        twin.step(ticks=1)
        self.assertEqual(parent.frame(2).orders, ())
        self.assertEqual(len(parent.frame(7).orders), 1)
        self.assertEqual(len(parent.frame(44).orders), 1)

        # Fork while delayed orders and rolling window timestamps are active in memory.
        child = parent.fork()
        # Diverge child by taking over seat 2 manually and advancing.
        child.control(manual=[2], policies={7: CadencePolicy(SeatMovePolicy(10.0), UNLIMITED)})
        child.step({2: []}, ticks=2)
        child.step({2: []}, ticks=2)

        # Parent must match untouched twin identically, including delayed queue execution!
        for _ in range(6):
            parent.step(ticks=1)
            twin.step(ticks=1)

        self.assertEqual(parent.checksum, twin.checksum)
        self.assertEqual(parent.referee_events(), twin.referee_events())
        self.assertNotEqual(parent.checksum, child.checksum)

        # Verify seat 2's conflict did not break u2b or tc, and both trains queued without conflict.
        tr = measure_trace(
            parent.referee_events(),
            hz=parent.hz,
            duration_ticks=parent.tick,
            burst_window_s=2.0,
        )
        s2 = tr["seats"][2]
        self.assertEqual(s2["rejected_orders"], 0)
        self.assertEqual(s2["effective_by_verb"].get("train"), 2)
        self.assertEqual(s2["started_orders"], s2["accepted_effective_orders"])
        self.assertEqual(tr["seats"][7]["peak_effective_burst"], 1)
        # Session recording round-trips cleanly through dumps/loads verification.
        restored = Session.loads(parent.dumps(), expected=parent.checksum)
        self.assertEqual(restored.referee_events(), parent.referee_events())

    def test_failed_session_step_rolls_back_cadence_wrapper_state(self):
        cfg = _duel_scenario(hz=4, limit_s=10)
        cfg["units"][0] = dict(label="worker", kind="villager", owner=2, pos=[8.5, 8.5])
        # 2 players + 3 units + 1 resource = 6 entities. Building a house adds 1 -> exceeds limit=6.
        p7 = CadencePolicy(
            ScriptedPolicy([lambda v: [Order(v.own[0].id, "move", point=(14.5 + v.tick, 10.5))]]),
            CadenceConfig(reaction_delay_s=0.25),
        )
        s = Session.scenario(cfg, manual=[2], policies={7: p7}, limits=Limits(entities=6))
        before = s.dumps()
        worker_id = s.observe(2).own[0].id
        with self.assertRaisesRegex(ReplayError, "entity budget"):
            s.step({2: [Order(worker_id, "build", point=(6.0, 8.0), item="house")]}, ticks=1)
        self.assertEqual(s.dumps(), before)
        # Next valid step executes tick 0 cleanly: delayed order queues at tick 0, emits at tick 1.
        s.step({2: []}, ticks=1)
        self.assertEqual(s.frame(7).orders, ())
        s.step({2: []}, ticks=1)
        self.assertEqual(len(s.frame(7).orders), 1)
        self.assertEqual(s.frame(7).orders[0].point, (14.5, 10.5))

    def test_deepcopy_isolates_wrapper_and_inner_policy_state(self):
        w = World(Grid.plain(32, 16), [Slot(2), Slot(7)], hz=4, seed=19)
        u = w.spawn(2, "knight", (5.5, 8.5))
        w.spawn(7, "knight", (25.5, 8.5))

        orig = CadencePolicy(
            ScriptedPolicy([lambda v: [Order(u, "move", point=(10.5 + v.tick, 8.5))]]),
            CadenceConfig(reaction_delay_s=0.5, burst_limit=2, burst_window_s=4.0),
        )
        orig(w.observe(2))  # enqueues order due at tick 2
        clone = deepcopy(orig)

        self.assertIsNot(clone, orig)
        self.assertIsNot(clone.policy, orig.policy)
        self.assertEqual(clone.cancel_pending(), 1)
        self.assertEqual(len(orig.pending), 1)
        self.assertEqual(len(clone.pending), 0)

        w.advance(until=0.5)
        self.assertEqual(len(orig(w.observe(2))), 1)
        self.assertEqual(clone(w.observe(2)), ())

    def test_interleaved_different_hz_worlds_and_queued_train_no_conflict(self):
        # Interleave two worlds with hz=2 and hz=10 using the same CadenceConfig.
        shared_cfg = CadenceConfig(
            min_decision_interval_s=0.5,
            reaction_delay_s=0.5,
            burst_limit=2,
            burst_window_s=2.0,
        )
        w2 = World(Grid.plain(32, 16), [Slot(3, stock=(500, 500, 200, 200)), Slot(19)], hz=2, seed=31)
        w10 = World(Grid.plain(32, 16), [Slot(3, stock=(500, 500, 200, 200)), Slot(19)], hz=10, seed=31)
        tc2 = w2.spawn(3, "town_center", (6.0, 8.0))
        w2.spawn(19, "knight", (26.5, 8.5))
        u10 = w10.spawn(3, "knight", (6.5, 8.5))
        w10.spawn(19, "knight", (26.5, 8.5))

        p2 = CadencePolicy(
            ScriptedPolicy([
                [Order(tc2, "train", item="villager")],
                [Order(tc2, "train", item="villager")],
                (),
            ]),
            CadenceConfig(reaction_delay_s=0.5),
        )
        p10 = CadencePolicy(
            ScriptedPolicy([lambda v: [Order(u10, "move", point=(12.5 + v.tick * 0.2, 8.5))]]),
            shared_cfg,
        )

        # Interleave ticks across both worlds; on w2 jump past both due ticks so two trains
        # become due together and verify they serialize across ticks without engine conflict.
        self.assertEqual(p2(w2.observe(3)), ())  # enqueues train #1 due tick 1
        self.assertEqual(p10(w10.observe(3)), ())  # enqueues move due tick 5
        w2.step()
        w10.step()
        # At tick 1 on w2: train #1 dispatches, train #2 enqueues due tick 2.
        out_w2_t1 = p2(w2.observe(3))
        self.assertEqual(len(out_w2_t1), 1)
        w2.advance({3: out_w2_t1}, until=1.0)  # tick 2
        out_w2_t2 = p2(w2.observe(3))
        self.assertEqual(len(out_w2_t2), 1)
        w2.advance({3: out_w2_t2}, until=1.5)

        # Advance w10 to tick 5 (0.5s) where delayed move dispatches.
        for _ in range(4):
            self.assertEqual(p10(w10.observe(3)), ())
            w10.step()
        out_w10_t5 = p10(w10.observe(3))
        self.assertEqual(len(out_w10_t5), 1)
        w10.advance({3: out_w10_t5}, until=0.6)

        self.assertEqual(p2.hz, 2)
        self.assertEqual(p10.hz, 10)
        self.assertEqual(p2.report(duration_ticks=w2.tick)["rejected_orders"], 0)
        self.assertAlmostEqual(p10.report(duration_ticks=w10.tick)["mean_reaction_delay_s"], 0.5)

        # Explicitly test two due trains arriving on the same tick never emit an engine conflict.
        w_same = World(Grid.plain(32, 16), [Slot(4, stock=(500, 500, 200, 200)), Slot(12)], hz=4, seed=33)
        tc = w_same.spawn(4, "town_center", (6.0, 8.0))
        w_same.spawn(12, "knight", (26.5, 8.5))
        p_same = CadencePolicy(
            ScriptedPolicy([
                [Order(tc, "train", item="villager")],
                [Order(tc, "train", item="villager")],
                (),
            ]),
            CadenceConfig(reaction_delay_s=0.5),
        )
        self.assertEqual(p_same(w_same.observe(4)), ())  # tick 0 -> due tick 2
        w_same.step()
        self.assertEqual(p_same(w_same.observe(4)), ())  # tick 1 -> due tick 3
        w_same.advance(until=1.0)  # jump straight to tick 4: BOTH trains are due!
        batch_t4 = p_same(w_same.observe(4))
        self.assertEqual(len(batch_t4), 1)  # only 1 emitted on tick 4 to avoid conflict
        self.assertEqual(len(p_same.pending), 1)
        w_same.advance({4: batch_t4}, until=1.25)  # tick 5
        batch_t5 = p_same(w_same.observe(4))
        self.assertEqual(len(batch_t5), 1)  # second train emits cleanly on tick 5
        w_same.advance({4: batch_t5}, until=1.5)
        tr_same = measure_trace(w_same.events, hz=4, duration_ticks=w_same.tick)["seats"][4]
        self.assertEqual(tr_same["rejected_orders"], 0)
        self.assertEqual(tr_same["accepted_effective_orders"], 2)
        self.assertEqual(tr_same["started_orders"], 2)

    def test_measure_trace_handles_build_cancel_fire_rules_and_empty_trace(self):
        empty = measure_trace([], hz=4, seats=(2, 7), burst_window_s=5.0)
        self.assertEqual(empty["duration_ticks"], 0)
        self.assertEqual(empty["seats"][2]["effective_opm"], 0.0)
        self.assertEqual(empty["seats"][7]["peak_effective_burst"], 0)

        rules = Rules.load()
        w = World(Grid.plain(32, 20), [Slot(2, stock=(500, 500, 200, 200)), Slot(7)], hz=4, seed=41, rules=rules)
        vill = w.spawn(2, "villager", (8.5, 8.5))
        tc = w.spawn(2, "town_center", (6.0, 14.0))
        arc = w.spawn(2, "archer", (14.5, 8.5))
        enemy = w.spawn(7, "militia", (17.5, 8.5))  # already inside archer range (4)
        e_handle = w.contact_id(2, enemy)

        # Tick 0: redundant idle on fresh villager (detected when rules is passed) + build house + train + stationary attack.
        w.advance({2: [Order(vill, "idle")]}, until=0.25)
        w.advance({2: [
            Order(vill, "build", point=(11.0, 9.0), item="house"),
            Order(tc, "train", item="villager"),
            Order(arc, "attack", e_handle),
        ]}, until=0.5)
        house_id = next(u.id for u in w.units.values() if u.owner == 2 and u.kind == "house")
        # Redundant finish on the house vill is already building + cancel queued villager.
        w.advance({2: [
            Order(vill, "finish", house_id),
            Order(tc, "cancel"),
        ]}, until=2.0)

        tr = measure_trace(w.events, hz=w.hz, duration_ticks=w.tick, rules=rules)["seats"][2]
        self.assertEqual(tr["accepted_duplicate_orders"], 2)  # tick-0 idle + redundant finish
        self.assertEqual(tr["accepted_effective_orders"], 4)  # build, train, attack, cancel
        self.assertEqual(tr["started_orders"], 4)  # foundation, queued, fire, cancelled
        self.assertEqual(tr["accepted_not_started_orders"], 0)

    def test_dead_actor_dropped_from_delay_queue(self):
        w = World(Grid.plain(32, 16), [Slot(2), Slot(7)], hz=4, seed=12)
        u = w.spawn(2, "knight", (8.5, 8.5))
        w.spawn(7, "knight", (24.5, 8.5))
        wrapped = CadencePolicy(
            ScriptedPolicy([[Order(u, "move", point=(16.5, 8.5))], ()]),
            CadenceConfig(reaction_delay_s=0.5),
        )
        self.assertEqual(wrapped(w.observe(2)), ())
        self.assertEqual(len(wrapped.pending), 1)
        w.kill(w.units[u], 0)
        w.step()
        self.assertEqual(wrapped(w.observe(2)), ())
        self.assertEqual(len(wrapped.pending), 0)
        self.assertEqual(wrapped.report()["dropped_by_reason"], {"actor_missing": 1})


class RealMatchAndSessionIntegrationTests(unittest.TestCase):
    def test_real_match_run_and_session_constrained_vs_unconstrained(self):
        cfg = match.Match(
            teams=(1, 1, 2),
            strategies=("rush", "balanced", "boom"),
            terrain="open",
            limit_s=90,
            hz=2,
            interval=1.0,
        )
        limit_cfg = CadenceConfig(
            min_decision_interval_s=2.0,
            reaction_delay_s=0.5,
            burst_limit=4,
            burst_window_s=5.0,
            orders_per_minute=18,
            order_ttl_s=3.0,
            overflow="drop",
        )

        # 1. Real run() with seat 1 constrained, seat 2 & 3 unlimited.
        w, bots = match.setup(cfg, seed=77, trace=True)
        wrapped = wrap_controllers(bots, {1: limit_cfg})
        run(w, wrapped, interval=cfg.interval)

        rep1 = wrapped[1].report(duration_ticks=w.tick)
        trace_run = measure_trace(
            w.events, hz=w.hz, duration_ticks=w.tick, burst_window_s=5.0, seats=(1, 2, 3)
        )
        s1_trace = trace_run["seats"][1]

        self.assertLessEqual(rep1["peak_burst_orders"], 4)
        self.assertLessEqual(rep1["peak_orders_per_minute"], 18)
        self.assertLessEqual(s1_trace["peak_submitted_burst"], 4)
        self.assertLessEqual(s1_trace["peak_effective_burst"], 4)
        self.assertLessEqual(s1_trace["peak_submitted_per_minute"], 18)
        self.assertLessEqual(s1_trace["peak_effective_per_minute"], 18)
        self.assertGreater(s1_trace["accepted_effective_orders"], 0)
        self.assertGreater(s1_trace["started_orders"], 0)
        self.assertGreaterEqual(rep1["mean_reaction_delay_s"], 0.5)

        # 2. Real Session.match driving seat 1 manually with CadencePolicy + record_receipts.
        sess_cfg = match.Match(
            teams=(1, 1, 2),
            strategies=("rush", "balanced", "boom"),
            terrain="open",
            limit_s=45,
            hz=2,
            interval=1.5,
        )
        _, bots_s = match.setup(sess_cfg, seed=77, trace=False)
        cad1 = CadencePolicy(bots_s[1], limit_cfg)
        game = Session.match(sess_cfg, manual=[1], seed=77)
        while not game.done:
            orders = cad1(game.observe(1))
            game.step({1: orders})
            cad1.record_receipts(game.receipts(1), view=game.observe(1))

        rep_s1 = cad1.report(duration_ticks=game.tick)
        trace_sess = measure_trace(
            game.referee_events(),
            hz=game.hz,
            duration_ticks=game.tick,
            burst_window_s=5.0,
            seats=game.seats,
        )
        sess_s1 = trace_sess["seats"][1]

        self.assertEqual(rep_s1["dispatched_orders"], sess_s1["submitted_orders"])
        self.assertEqual(rep_s1["accepted_orders"], sess_s1["accepted_effective_orders"])
        self.assertEqual(rep_s1["rejected_orders"], sess_s1["rejected_orders"])
        self.assertLessEqual(sess_s1["peak_effective_burst"], 4)
        self.assertLessEqual(sess_s1["peak_effective_per_minute"], 18)
        # Session recording verifies cleanly.
        self.assertEqual(Session.loads(game.dumps(), expected=game.checksum).turn, game.turn)


if __name__ == "__main__":
    unittest.main()
