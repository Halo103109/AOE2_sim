"""Tests for CadencePolicy and measure_trace with optional World system modules."""
from __future__ import annotations

from pathlib import Path
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.cadence import (
    ALL_VERBS,
    BASE_VERBS,
    CadenceConfig,
    CadencePolicy,
    SYSTEM_MODULE_VERBS,
    SYSTEM_VERBS,
    UNLIMITED,
    measure_trace,
)
from sim.run import run
from sim.session import Session
from sim.systems import SYSTEMS

RULES = Rules.load(Path(__file__).resolve().parents[1] / "standard.json")


class ScriptedPolicy:
    """Deepcopyable per-call scripted policy."""

    def __init__(self, script):
        self.script = list(script)
        self.calls = 0

    def __call__(self, view):
        self.calls += 1
        if not self.script:
            return ()
        entry = self.script[min(self.calls - 1, len(self.script) - 1)]
        return entry(view) if callable(entry) else entry


def _all_systems_scenario(*, victory="conquest", locked_teams=False, resign_allowed=True,
                          offer_s=10.0, truce_s=10.0, hz=4, limit_s=60):
    return dict(
        schema="sim.scenario.v1",
        map=dict(width=48, height=32),
        seed=303,
        hz=hz,
        limit_s=limit_s,
        victory=victory,
        systems=dict(
            endgame=dict(detail=True, resign=dict(allowed=resign_allowed, mode="remove")),
            exchange=dict(lot=100, route_min_distance=8.0),
            relations=dict(
                locked_teams=locked_teams,
                shared_vision=True,
                offer_s=offer_s,
                truce_s=truce_s,
                gates=["gate"],
            ),
            construction=dict(allow_unregistered_cancel=False),
            harvest=dict(),
            objectives=dict(
                sites=[dict(id=1, pos=[24.5, 16.5], radius=3.0, capture_s=4.0)],
                relics=[
                    dict(id=1, pos=[10.5, 10.5]),
                    dict(id=2, pos=[42.5, 26.5]),
                ],
                relic_rules=dict(carriers=["monk"], depositories=["monastery"]),
            ),
            battlefield=dict(
                healers=dict(monk=dict(range=3.5, rate=8.0)),
            ),
        ),
        slots=[
            dict(id=2, team=10, stock=[800, 800, 800, 800], age=3),
            dict(id=7, team=10, stock=[800, 800, 800, 800], age=3),
            dict(id=19, team=20, stock=[800, 800, 800, 800], age=3),
        ],
        units=[
            # Seat 2
            dict(label="v2", owner=2, kind="villager", pos=[8.5, 12.5]),
            dict(label="tc2", owner=2, kind="town_center", pos=[5.0, 12.0], hp=1200),
            dict(label="m2", owner=2, kind="market", pos=[5.0, 20.0]),
            dict(label="cart2", owner=2, kind="trade_cart", pos=[8.5, 20.5]),
            dict(label="monk2", owner=2, kind="monk", pos=[10.5, 11.0]),
            dict(label="mon2", owner=2, kind="monastery", pos=[14.5, 11.5]),
            dict(label="gate2", owner=2, kind="gate", pos=[12.0, 16.0]),
            dict(label="k2", owner=2, kind="knight", pos=[12.5, 11.0], hp=60),
            # Seat 7 (teammate / partner)
            dict(label="m7", owner=7, kind="market", pos=[20.0, 20.0]),
            dict(label="k7", owner=7, kind="knight", pos=[11.5, 11.0], hp=70),
            # Seat 19 (opponent)
            dict(label="tc19", owner=19, kind="town_center", pos=[38.0, 22.0]),
            dict(label="k19", owner=19, kind="knight", pos=[34.5, 22.5]),
        ],
        nodes=[
            dict(label="wood2", kind="wood", pos=[7.5, 14.5], amount=200),
        ],
    )


class CadenceSystemsCoverageTests(unittest.TestCase):
    def test_verb_registry_matches_all_systems(self):
        self.assertEqual(set(SYSTEM_MODULE_VERBS), set(SYSTEMS))
        self.assertTrue(BASE_VERBS.isdisjoint(SYSTEM_VERBS))
        self.assertEqual(ALL_VERBS, BASE_VERBS | SYSTEM_VERBS)
        self.assertEqual(SYSTEM_MODULE_VERBS["posture"], {"patrol", "stance"})
        self.assertEqual(len(SYSTEM_VERBS), 27)

    def test_unlimited_mode_is_transparent_on_systems_session(self):
        cfg = _all_systems_scenario()

        def mixed_policy(view):
            if view.tick == 0:
                m2 = next(u.id for u in view.own if u.kind == "market")
                tc2 = next(u.id for u in view.own if u.kind == "town_center")
                v2 = next(u.id for u in view.own if u.kind == "villager")
                monk2 = next(u.id for u in view.own if u.kind == "monk")
                gate2 = next(u.id for u in view.own if u.kind == "gate")
                return [
                    Order(m2, "buy", item="food"),
                    Order(tc2, "rally", point=(10.5, 12.5)),
                    Order(v2, "repair", tc2),
                    Order(monk2, "take_relic", 1),
                    Order(gate2, "gate_lock"),
                ]
            return []

        raw = Session.scenario(cfg, manual=(), policies={2: mixed_policy}, rules=RULES)
        for cad_cfg in (
            UNLIMITED,
            CadenceConfig(enabled=False, reaction_delay_s=1.0, orders_per_minute=2),
        ):
            with self.subTest(cad_cfg=cad_cfg):
                wrapped = Session.scenario(
                    cfg,
                    manual=(),
                    policies={2: CadencePolicy(mixed_policy, cad_cfg)},
                    rules=RULES,
                )
                for _ in range(4):
                    raw.step(ticks=1)
                    wrapped.step(ticks=1)
                self.assertEqual(raw.referee_events(), wrapped.referee_events())
                self.assertEqual(raw.frame(2), wrapped.frame(2))
                raw = Session.scenario(cfg, manual=(), policies={2: mixed_policy}, rules=RULES)

    def test_module_gating_drops_unattached_system_verbs(self):
        # Plain world (no systems): all system verbs dropped as unknown_verb.
        w_plain = World(Grid.plain(32, 20), [Slot(1), Slot(2)], hz=4, rules=RULES)
        u1 = w_plain.spawn(1, "villager", (6.5, 6.5))
        tc1 = w_plain.spawn(1, "town_center", (4.0, 10.0), hp=1000)
        w_plain.spawn(2, "knight", (24.5, 6.5))
        cad_plain = CadencePolicy(
            ScriptedPolicy([
                [Order(u1, "repair", tc1)],
                [Order(tc1, "resign")],
                [Order(tc1, "buy", item="food")],
            ]),
            CadenceConfig(enabled=True),
        )
        for _ in range(3):
            self.assertEqual(cad_plain(w_plain.observe(1)), ())
            w_plain.step()
        self.assertEqual(cad_plain.report()["dropped_by_reason"], {"unknown_verb": 3})

        # Partial systems (only exchange): buy passes, repair/resign drop.
        w_ex = World(
            Grid.plain(32, 20),
            [Slot(1, stock=(500, 500, 500, 500), age=3), Slot(2)],
            hz=4,
            rules=RULES,
            systems={"exchange": {}},
        )
        m1 = w_ex.spawn(1, "market", (6.0, 6.0))
        v1 = w_ex.spawn(1, "villager", (10.5, 6.5))
        w_ex.spawn(2, "knight", (24.5, 6.5))
        cad_ex = CadencePolicy(
            ScriptedPolicy([
                [Order(m1, "buy", item="food"), Order(v1, "repair", m1)],
                [Order(m1, "resign")],
            ]),
            CadenceConfig(enabled=True),
        )
        out0 = cad_ex(w_ex.observe(1))
        self.assertEqual(out0, (Order(m1, "buy", item="food"),))
        w_ex.advance({1: out0}, until=0.25)
        self.assertEqual(cad_ex(w_ex.observe(1)), ())
        self.assertEqual(cad_ex.report()["dropped_by_reason"], {"unknown_verb": 2})

        # Objectives alone auto-attaches endgame, so resign is also enabled via view.modules.
        w_obj = World(
            Grid.plain(32, 20),
            [Slot(1), Slot(2)],
            hz=4,
            victory="conquest",
            rules=RULES,
            systems={
                "objectives": {
                    "relics": [{"id": 1, "pos": [8.5, 6.5]}],
                    "relic_rules": {"carriers": ["monk"], "depositories": ["monastery"]},
                }
            },
        )
        u_obj = w_obj.spawn(1, "monk", (6.5, 6.5))
        w_obj.spawn(2, "knight", (24.5, 6.5))
        self.assertIn("endgame", w_obj.observe(1).modules)
        cad_obj = CadencePolicy(
            ScriptedPolicy([[Order(u_obj, "resign")]]),
            CadenceConfig(enabled=True),
        )
        self.assertEqual(cad_obj(w_obj.observe(1)), (Order(u_obj, "resign"),))


class CadenceRealSessionSystemsTests(unittest.TestCase):
    def test_delayed_mixed_orders_engine_rejections_and_session_reload(self):
        cfg = _all_systems_scenario()
        session = Session.scenario(cfg, manual=[2, 19], rules=RULES)

        v0 = session.observe(2)
        by_kind = {u.kind: u.id for u in v0.own}
        v2, tc2, m2 = by_kind["villager"], by_kind["town_center"], by_kind["market"]
        cart2, monk2, mon2 = by_kind["trade_cart"], by_kind["monk"], by_kind["monastery"]
        gate2, k2 = by_kind["gate"], by_kind["knight"]
        wood_h = v0.resources[0][0]
        partner_m7 = next(c.id for c in v0.visible if c.owner == 7 and c.kind == "market")
        partner_k7 = next(c.id for c in v0.visible if c.owner == 7 and c.kind == "knight")

        # Seat 2 runs CadencePolicy with reaction delay = 0.25s (1 tick).
        # Covers: construction (repair, rally, cancel_job, build+cancel_build),
        # exchange (buy, sell, tribute, trade), relations (offer_alliance, gate_lock, gate_allow),
        # objectives (take_relic, store_relic, drop_relic), battlefield (heal), harvest (gather),
        # plus intentional engine rejections (not_market, not_partner, not_producer, cannot_heal).
        script = [
            # tick 0 -> dispatched tick 1
            [
                Order(v2, "repair", tc2),
                Order(tc2, "rally", point=(10.5, 12.5)),
                Order(m2, "buy", item="food"),
                Order(cart2, "trade", partner_m7),
                Order(monk2, "take_relic", 1),
                Order(gate2, "gate_lock"),
                Order(k2, "offer_alliance", 19),
            ],
            # tick 1 -> dispatched tick 2: queueable sell + train + engine rejections
            [
                Order(m2, "sell", item="wood"),
                Order(tc2, "train", item="villager"),
                Order(gate2, "gate_allow", 7),
                Order(k2, "buy", item="food"),       # engine rejection: not_market
                Order(mon2, "rally", point=(16.5, 11.5)),  # valid producer rally
                Order(v2, "heal", partner_k7),       # engine rejection: cannot_heal
            ],
            # tick 2 -> dispatched tick 3: tribute partner + train 2nd villager + build foundation
            [
                Order(m2, "tribute", 7, item="stone"),
                Order(tc2, "train", item="villager"),
                Order(v2, "build", point=(8.0, 10.0), item="house"),
                Order(k2, "tribute", 19, item="gold"),  # engine rejection: not_market
            ],
            # tick 3 -> dispatched tick 4: cancel_job(1) on tc2 + store_relic + gate_unlock
            lambda view: [
                Order(tc2, "cancel_job", 1),
                Order(monk2, "store_relic", mon2),
                Order(gate2, "gate_unlock"),
                Order(m2, "tribute", 19, item="gold"),  # engine rejection: not_partner
            ],
            # tick 4 -> dispatched tick 5: cancel_build on the house foundation + clear rally + gather
            lambda view: [
                *[
                    Order(u.id, "cancel_build")
                    for u in view.own
                    if u.kind == "house" and not u.finished
                ],
                Order(tc2, "rally", point=None),
                Order(v2, "gather", wood_h),
                Order(monk2, "heal", partner_k7),
            ],
            # tick 5 -> dispatched tick 6: break_alliance (rejected: no_pact) + withdraw_offer
            [
                Order(k2, "withdraw_offer", 19),
                Order(monk2, "heal", k2),
            ],
            [],
        ]
        cad2 = CadencePolicy(ScriptedPolicy(script), CadenceConfig(reaction_delay_s=0.25))

        for step_idx in range(10):
            orders2 = cad2(session.observe(2))
            session.step({2: orders2, 19: []}, ticks=1)
            cad2.record_receipts(session.receipts(2), view=session.observe(2))
            if step_idx == 4:
                # Verify reload mid-episode with systems & delayed commands round-trips identically!
                blob = session.dumps()
                reloaded = Session.loads(blob, expected=session.checksum)
                self.assertEqual(reloaded.observe(2), session.observe(2))

        rep = cad2.report(duration_ticks=session.tick)
        tr = measure_trace(
            session.referee_events(), hz=session.hz, duration_ticks=session.tick, rules=RULES
        )["seats"][2]

        self.assertEqual(rep["dispatched_orders"], tr["submitted_orders"])
        self.assertEqual(rep["accepted_orders"], tr["accepted_effective_orders"])
        self.assertEqual(rep["rejected_orders"], tr["rejected_orders"])
        self.assertEqual(rep["rejected_by_reason"], tr["rejected_by_reason"])
        self.assertEqual(rep["rejected_by_reason"].get("not_market"), 2)
        self.assertEqual(rep["rejected_by_reason"].get("cannot_heal"), 1)
        self.assertEqual(rep["rejected_by_reason"].get("not_partner"), 1)
        self.assertGreaterEqual(rep["started_orders"], 12)
        self.assertEqual(rep["unresolved_orders"], 0)

        # Full archive round-trip verification after mixed system commands.
        verified = Session.loads(session.dumps(), expected=session.checksum)
        self.assertEqual(verified.referee_events(), session.referee_events())

    def test_resign_and_drop_relic_with_delay_and_receipts(self):
        cfg = _all_systems_scenario(victory="conquest")
        session = Session.scenario(cfg, manual=[2, 19], rules=RULES)
        v0 = session.observe(2)
        monk2 = next(u.id for u in v0.own if u.kind == "monk")
        k2 = next(u.id for u in v0.own if u.kind == "knight")

        cad2 = CadencePolicy(
            ScriptedPolicy([
                [Order(monk2, "take_relic", 1)],
                [],
                [Order(monk2, "drop_relic")],
                [],
                # Duplicate resign across two actors: only 1 queued & dispatched.
                [Order(k2, "resign"), Order(monk2, "resign")],
                [],
            ]),
            CadenceConfig(reaction_delay_s=0.25),
        )
        for _ in range(8):
            if session.done or 2 not in session.active:
                break
            orders2 = cad2(session.observe(2))
            session.step({2: orders2, 19: []}, ticks=1)
            cad2.record_receipts(session.receipts(2), view=session.observe(2))

        self.assertNotIn(2, session.active)
        rep = cad2.report(duration_ticks=session.tick)
        tr = measure_trace(session.referee_events(), hz=session.hz, duration_ticks=session.tick)[
            "seats"
        ][2]
        self.assertEqual(rep["duplicate_orders"], 1)  # second resign deduplicated
        self.assertEqual(rep["accepted_orders"], 3)   # take_relic, drop_relic, resign
        self.assertEqual(rep["started_orders"], 3)
        self.assertEqual(rep["accepted_not_started_orders"], 0)
        self.assertEqual(tr["accepted_effective_orders"], 3)
        self.assertEqual(tr["started_orders"], 3)

    def test_diplomacy_and_gate_commit_failure_not_inferred_as_started(self):
        # Case 1: seat 19 withdraws offer on the same tick seat 2 accepts it.
        # Seat 2's accept_alliance is ACCEPTED by Relations.command, but FAILS to commit in finish!
        cfg = _all_systems_scenario(locked_teams=False)
        session = Session.scenario(cfg, manual=[2, 19], rules=RULES)
        k2 = next(u.id for u in session.observe(2).own if u.kind == "knight")
        k19 = next(u.id for u in session.observe(19).own if u.kind == "knight")

        # Tick 0: seat 19 offers alliance to seat 2.
        session.step({2: [], 19: [Order(k19, "offer_alliance", 2)]}, ticks=1)
        self.assertEqual(len(session.observe(2).relations.incoming), 1)

        # Tick 1: seat 2 accepts via CadencePolicy while seat 19 withdraws simultaneously!
        cad2 = CadencePolicy(
            ScriptedPolicy([[Order(k2, "accept_alliance", 19)], []]),
            CadenceConfig(enabled=True),
        )
        orders2 = cad2(session.observe(2))
        session.step({2: orders2, 19: [Order(k19, "withdraw_offer", 2)]}, ticks=1)
        cad2.record_receipts(session.receipts(2), view=session.observe(2))

        rep2 = cad2.report(duration_ticks=session.tick)
        tr = measure_trace(session.referee_events(), hz=session.hz, duration_ticks=session.tick)
        self.assertEqual(rep2["accepted_orders"], 1)
        self.assertEqual(rep2["started_orders"], 0)
        self.assertEqual(rep2["accepted_not_started_orders"], 1)
        self.assertEqual(tr["seats"][2]["accepted_effective_orders"], 1)
        self.assertEqual(tr["seats"][2]["started_orders"], 0)
        self.assertEqual(tr["seats"][19]["started_orders"], 2)  # offer + withdraw both committed

        # Case 2: pure-View mode (no record_receipts) reports atomic/deferred system verbs
        # as unresolved_orders instead of guessing accepted/rejected/started!
        w = World(
            Grid.plain(32, 20),
            [Slot(1, stock=(500, 500, 500, 500), age=3), Slot(2, stock=(500, 500, 500, 500), age=3)],
            hz=4,
            rules=RULES,
            systems={"exchange": {}, "relations": {"locked_teams": False}},
        )
        m1 = w.spawn(1, "market", (6.0, 6.0))
        k1 = w.spawn(1, "knight", (10.5, 6.5))
        w.spawn(2, "knight", (24.5, 6.5))
        cad_view = CadencePolicy(
            ScriptedPolicy([[Order(m1, "buy", item="food"), Order(k1, "offer_truce", 2)], []]),
            CadenceConfig(enabled=True),
        )
        run(w, {1: cad_view}, interval=0.25, until=0.75)
        vrep = cad_view.report(duration_ticks=w.tick)
        self.assertEqual(vrep["dispatched_orders"], 2)
        self.assertEqual(vrep["accepted_orders"], 0)
        self.assertEqual(vrep["rejected_orders"], 0)
        self.assertEqual(vrep["started_orders"], 0)
        self.assertEqual(vrep["unresolved_orders"], 2)


class CadenceSystemsQueueSafetyAndFogTests(unittest.TestCase):
    def test_lost_targets_and_ttl_expiry_never_dispatched_and_fog_is_sealed(self):
        # 1. Lost targets across construction, objectives, relations, exchange, ttl expiry.
        w = World(
            Grid.plain(48, 24),
            [Slot(2, 10, stock=(500, 500, 500, 500), age=3), Slot(7, 20, stock=(500, 500, 500, 500), age=3)],
            hz=4,
            victory="conquest",
            rules=RULES,
            systems=dict(
                endgame=dict(),
                exchange=dict(),
                relations=dict(locked_teams=False),
                construction=dict(),
                objectives=dict(
                    relics=[dict(id=1, pos=[10.5, 10.5])],
                    relic_rules=dict(carriers=["monk"], depositories=["monastery"]),
                ),
                battlefield=dict(healers=dict(monk=dict(range=3.5, rate=8.0))),
            ),
        )
        v2 = w.spawn(2, "villager", (8.5, 10.5))
        site = w.spawn(2, "house", (12.0, 12.0), hp=1, foundation=True)
        tc2 = w.spawn(2, "town_center", (5.0, 12.0), hp=1000)
        monk2 = w.spawn(2, "monk", (9.5, 10.5))
        mon2 = w.spawn(2, "monastery", (5.5, 18.5))
        enemy_monk = w.spawn(7, "monk", (10.5, 10.5))
        w.issue({2: [Order(tc2, "train", item="villager")]})

        cad = CadencePolicy(
            ScriptedPolicy([
                [
                    Order(v2, "repair", mon2),        # mon2 will die -> target_missing
                    Order(site, "cancel_build"),      # site will finish -> target_finished
                    Order(tc2, "cancel_job", 0),      # queue will be emptied -> empty_queue
                    Order(monk2, "take_relic", 1),    # enemy_monk takes relic in sight -> relic_unavailable
                ],
                [],
            ]),
            CadenceConfig(reaction_delay_s=0.75),  # due at tick 3
        )
        self.assertEqual(cad(w.observe(2)), ())
        self.assertEqual(len(cad.pending), 4)

        # Mutate state before tick 3 (all publicly observable by seat 2!).
        w.kill(w.units[mon2], 0)
        w.units[site].builders_needed = 0
        w.units[site].hp = w.spec(w.units[site]).hp
        w.units[tc2].queue.clear()
        w.issue({7: [Order(enemy_monk, "take_relic", 1)]})
        w._dirty = True
        w.step()

        self.assertEqual(cad(w.observe(2)), ())
        self.assertEqual(len(cad.pending), 0)
        reasons = cad.report()["dropped_by_reason"]
        self.assertEqual(reasons.get("target_missing"), 1)
        self.assertEqual(reasons.get("target_finished"), 1)
        self.assertEqual(reasons.get("empty_queue"), 1)
        self.assertEqual(reasons.get("relic_unavailable"), 1)
        self.assertEqual(cad.report()["dispatched_orders"], 0)

        # 2. Fog seal for heal: partner walks into fog (alive) vs partner dies in fog -> identical!
        wa = World(
            Grid.plain(48, 24),
            [Slot(2, 10, age=3), Slot(7, 10, age=3), Slot(19, 20, age=3)],
            hz=4,
            rules=RULES,
            systems=dict(
                relations=dict(shared_vision=False),
                battlefield=dict(healers=dict(monk=dict(range=3.5, rate=8.0))),
            ),
        )
        m_a = wa.spawn(2, "monk", (8.5, 10.5))
        ally_a = wa.spawn(7, "knight", (18.2, 10.5), hp=50)  # inside monk sight=10, leaves within 0.5s
        wa.spawn(19, "knight", (40.5, 10.5))
        wb = wa.fork()

        def heal_once(view):
            if view.tick == 0 and view.visible:
                return [Order(m_a, "heal", view.visible[0].id)]
            return []

        ca = CadencePolicy(heal_once, CadenceConfig(reaction_delay_s=0.75))
        cb = CadencePolicy(heal_once, CadenceConfig(reaction_delay_s=0.75))
        self.assertEqual(ca(wa.observe(2)), ())
        self.assertEqual(cb(wb.observe(2)), ())
        wa.advance({7: [Order(ally_a, "move", point=(32.5, 10.5))]}, until=0.75)
        wb.advance({7: [Order(ally_a, "move", point=(32.5, 10.5))]}, until=0.5)
        wb.kill(wb.units[ally_a], 0)
        wb.advance(until=0.75)

        self.assertEqual(wa.observe(2), wb.observe(2))
        self.assertEqual(ca(wa.observe(2)), ())
        self.assertEqual(cb(wb.observe(2)), ())
        self.assertEqual(ca.report(duration_ticks=wa.tick), cb.report(duration_ticks=wb.tick))
        self.assertEqual(ca.report()["dropped_by_reason"], {"target_not_visible": 1})

        # 3. TTL expiration for system orders when deferred by burst limit.
        w_ttl = World(
            Grid.plain(32, 20),
            [Slot(2, stock=(500, 500, 500, 500), age=3), Slot(7)],
            hz=4,
            rules=RULES,
            systems=dict(exchange=dict()),
        )
        mk = w_ttl.spawn(2, "market", (6.0, 6.0))
        w_ttl.spawn(7, "knight", (24.5, 6.5))
        cad_ttl = CadencePolicy(
            ScriptedPolicy([
                [Order(mk, "buy", item="food")],
                [Order(mk, "buy", item="wood")],
                [],
            ]),
            CadenceConfig(
                reaction_delay_s=0.25,
                burst_limit=1,
                burst_window_s=2.0,
                order_ttl_s=0.5,
                overflow="defer",
            ),
        )
        sent = 0
        for _ in range(6):
            out = cad_ttl(w_ttl.observe(2))
            sent += len(out)
            w_ttl.advance({2: out}, until=(w_ttl.tick + 1) / 4)
        self.assertEqual(sent, 1)
        self.assertEqual(cad_ttl.report()["expired_orders"], 1)

        # 4. Defeated peer seat drops delayed tribute, diplomacy, and gate_allow orders.
        w_peer = World(
            Grid.plain(32, 20),
            [
                Slot(2, 10, stock=(500, 500, 500, 500), age=3),
                Slot(7, 10, stock=(500, 500, 500, 500), age=3),
                Slot(19, 20, stock=(500, 500, 500, 500), age=3),
            ],
            hz=4,
            victory="conquest",
            rules=RULES,
            systems=dict(endgame=dict(), exchange=dict(), relations=dict(locked_teams=False)),
        )
        m2 = w_peer.spawn(2, "market", (5.0, 5.0))
        g2 = w_peer.spawn(2, "gate", (10.0, 5.0))
        k2 = w_peer.spawn(2, "knight", (8.5, 8.5))
        u7 = w_peer.spawn(7, "knight", (12.5, 8.5))
        w_peer.spawn(19, "town_center", (26.0, 14.0))
        cad_peer = CadencePolicy(
            ScriptedPolicy([
                [
                    Order(m2, "tribute", 7, item="food"),
                    Order(g2, "gate_allow", 7),
                    Order(k2, "offer_alliance", 19),
                ],
                [],
            ]),
            CadenceConfig(reaction_delay_s=0.5),
        )
        self.assertEqual(cad_peer(w_peer.observe(2)), ())
        self.assertEqual(len(cad_peer.pending), 3)
        w_peer.kill(w_peer.units[u7], 0)
        w_peer.step()  # seat 7 eliminated -> no longer in active_players
        self.assertEqual(cad_peer(w_peer.observe(2)), ())
        self.assertEqual(len(cad_peer.pending), 1)  # only offer_alliance(19) remains
        self.assertEqual(cad_peer.report()["dropped_by_reason"], {"target_not_active": 2})


if __name__ == "__main__":
    unittest.main()
