"""Trip-by-trip verification of fishing-boat gathering, early return and upgrades.

Uses synthetic Rules and Harvest configs on the real World tick loop. Every tick
reconciles node balances, cargo, player stock, ledger totals and delivery events.
"""
from __future__ import annotations

from math import floor
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.economy import audit
from sim.rules import RESOURCES, Spec, Tech

BASE_CAP = 6
TIER1_ADD = 3
TIER2_ADD = 4
CAP_T1 = BASE_CAP + TIER1_ADD
CAP_T2 = CAP_T1 + TIER2_ADD


def synthetic_rules() -> Rules:
    """Self-contained synthetic rules with custom starting capacity and two chained techs."""
    return Rules(
        "synthetic-fish-delivery-v1",
        specs=[
            Spec(
                "dock",
                hp=240,
                sight=12,
                medium="water",
                footprint=2,
                pop=0,
                group="building",
                cost=(0, 30, 0, 0),
                seconds=2.0,
                accepts=("food", "wood"),
            ),
            Spec(
                "land_depot",
                hp=240,
                sight=12,
                medium="land",
                footprint=2,
                pop=0,
                group="building",
                cost=(0, 30, 0, 0),
                seconds=2.0,
                accepts=("food",),
            ),
            Spec(
                "boat",
                hp=48,
                speed=2.0,
                sight=12,
                medium="water",
                radius=0.25,
                group="ship",
                producer="dock",
                cost=(0, 20, 0, 0),
                seconds=1.0,
                gathers=("food", "wood"),
                capacity=BASE_CAP,
            ),
            Spec(
                "builder",
                hp=32,
                speed=2.0,
                sight=12,
                medium="land",
                radius=0.25,
                group="worker",
                gathers=("food",),
                capacity=5,
            ),
        ],
        techs=[
            Tech(
                "hull_a",
                producer="dock",
                age=1,
                seconds=2.0,
                cost=(10, 0, 0, 0),
                effects=({"targets": ["boat"], "add": {"capacity": TIER1_ADD}},),
            ),
            Tech(
                "hull_b",
                producer="dock",
                age=1,
                seconds=2.0,
                cost=(15, 0, 0, 0),
                requires=("hull_a",),
                effects=({"targets": ["boat"], "add": {"capacity": TIER2_ADD}},),
            ),
        ],
        rates={"food": 2.0, "wood": 2.0, "gold": 1.0, "stone": 1.0},
    )


def synthetic_harvest() -> dict:
    """Synthetic harvest sources exercising rates, prep time, decay and gatherer gates."""
    return {
        "schema": "sim.harvest.v1",
        "label": "synthetic-water-harvest-v1",
        "sources": {
            "coastal_shoal": {
                "kinds": ["food"],
                "medium": "water",
                "gatherers": ["boat", "builder"],
                "prep_seconds": 0.0,
                "rate_multiplier": 1.0,
                "decay_start": "none",
                "decay_rate": 0.0,
            },
            "deep_shoal": {
                "kinds": ["food"],
                "medium": "water",
                "gatherers": ["boat"],
                "prep_seconds": 0.5,
                "rate_multiplier": 1.5,
                "decay_start": "none",
                "decay_rate": 0.0,
            },
            "spoiling_shoal": {
                "kinds": ["food"],
                "medium": "water",
                "gatherers": ["boat"],
                "prep_seconds": 0.0,
                "rate_multiplier": 1.0,
                "decay_start": "on_harvest",
                "decay_rate": 2.0,
            },
            "drift_timber": {
                "kinds": ["wood"],
                "medium": "water",
                "gatherers": ["boat"],
                "prep_seconds": 0.0,
                "rate_multiplier": 1.0,
                "decay_start": "none",
                "decay_rate": 0.0,
            },
            "land_berry": {
                "kinds": ["food"],
                "medium": "land",
                "gatherers": ["builder"],
                "prep_seconds": 0.0,
                "rate_multiplier": 1.0,
                "decay_start": "none",
                "decay_rate": 0.0,
            },
        },
    }


def _deliveries(w: World, actor: int | None = None, resource: str | None = None) -> list[dict]:
    return [
        ev
        for ev in w.events
        if ev["event"] == "delivery"
        and (actor is None or ev["actor"] == actor)
        and (resource is None or ev["resource"] == resource)
    ]


class FishDeliveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = synthetic_rules()
        cls.harvest_cfg = synthetic_harvest()

    def _check_invariants(self, w: World, initial_nodes: dict[int, tuple[str, int]]) -> None:
        audit(w)
        # Every boat must remain on passable water and within its live capacity.
        for u in w.units.values():
            spec = w.spec(u)
            if u.kind == "boat":
                self.assertTrue(w.grid.allows(u.pos, "water"), f"boat off water at {u.pos}")
                self.assertEqual(w.grid.rows[floor(u.y)][floor(u.x)], "~")
            self.assertGreaterEqual(u.cargo, 0)
            self.assertLessEqual(u.cargo, spec.capacity)

        # Delivery events reconcile exactly against player ledgers and stock.
        by_owner_res: dict[tuple[int, str], int] = {}
        for ev in w.events:
            if ev["event"] == "delivery":
                self.assertGreater(ev["amount"], 0)
                owner = ev["actor"] >> 32
                key = (owner, ev["resource"])
                by_owner_res[key] = by_owner_res.get(key, 0) + ev["amount"]

        for owner, player in w.players.items():
            for idx, kind in enumerate(RESOURCES):
                delivered = player.totals.get("delivered", [0, 0, 0, 0])[idx]
                collected = player.totals.get("collected", [0, 0, 0, 0])[idx]
                lost = player.totals.get("lost", [0, 0, 0, 0])[idx]
                spent = player.totals.get("spent", [0, 0, 0, 0])[idx]
                refund = player.totals.get("refund", [0, 0, 0, 0])[idx]
                held = sum(
                    u.cargo for u in w.units.values() if u.owner == owner and u.cargo_kind == kind
                )
                self.assertEqual(by_owner_res.get((owner, kind), 0), delivered)
                self.assertEqual(collected, delivered + held + lost)
                self.assertEqual(player.stock[idx], player.slot.stock[idx] + delivered + refund - spent)

        # Global resource conservation: initial nodes == remaining + collected + decayed + destroyed.
        harvest_nodes = w.harvest.state()["nodes"] if w.harvest is not None else {}
        for idx, kind in enumerate(RESOURCES):
            node_ids = [nid for nid, (k, _) in initial_nodes.items() if k == kind]
            if not node_ids:
                continue
            initial_total = sum(initial_nodes[nid][1] for nid in node_ids)
            remaining = sum(w.nodes[nid].amount for nid in node_ids)
            for nid in node_ids:
                self.assertGreaterEqual(w.nodes[nid].amount, 0)
            collected_all = sum(
                p.totals.get("collected", [0, 0, 0, 0])[idx] for p in w.players.values()
            )
            decayed_all = sum(
                harvest_nodes.get(str(nid), {}).get("decayed", 0) for nid in node_ids
            )
            destroyed_all = sum(
                harvest_nodes.get(str(nid), {}).get("destroyed", 0) for nid in node_ids
            )
            self.assertEqual(initial_total, remaining + collected_all + decayed_all + destroyed_all)

    def _step_until(
        self,
        w: World,
        initial_nodes: dict[int, tuple[str, int]],
        predicate,
        max_ticks: int = 300,
    ) -> None:
        for _ in range(max_ticks):
            if predicate():
                return
            w.step()
            self._check_invariants(w, initial_nodes)
        self.fail(f"condition not reached within {max_ticks} ticks (tick={w.tick})")

    def _issue_ok(self, w: World, intents: dict) -> None:
        replies = w.issue(intents)
        self.assertFalse(any(reason for _, _, reason in replies), replies)

    def test_capacity_progression_before_and_after_dependent_techs(self):
        w = World(
            Grid.plain(20, 14, water_y=0),
            [Slot(1, stock=(100, 0, 0, 0)), Slot(2, stock=(100, 0, 0, 0))],
            rules=self.rules,
            hz=4,
            limit_s=300,
        )
        dock1 = w.spawn(1, "dock", (3.0, 4.0))
        boat1 = w.spawn(1, "boat", (6.5, 4.0))
        fish1 = w.resource("food", (7.5, 4.0), 120, medium="water")

        w.spawn(2, "dock", (3.0, 10.0))
        boat2 = w.spawn(2, "boat", (6.5, 10.0))
        fish2 = w.resource("food", (7.5, 10.0), 120, medium="water")
        initial = {fish1: ("food", 120), fish2: ("food", 120)}

        # Tier-2 tech is locked before Tier-1 is researched and spends nothing.
        locked = w.issue({1: [Order(dock1, "research", item="hull_b")]})
        self.assertEqual(locked[0][2], "locked")
        self.assertEqual(w.players[1].stock[0], 100)

        self._issue_ok(
            w,
            {
                1: [Order(boat1, "gather", w.resource_handle(1, fish1))],
                2: [Order(boat2, "gather", w.resource_handle(2, fish2))],
            },
        )

        # Two full trips at base capacity before researching.
        self._step_until(w, initial, lambda: len(_deliveries(w, boat1)) == 2)
        self.assertEqual([e["amount"] for e in _deliveries(w, boat1)], [BASE_CAP, BASE_CAP])
        self.assertEqual(w.players[1].stock[0], 100 + 2 * BASE_CAP)

        # Research hull_a right after delivery while boat1 is empty; then complete two Tier-1 trips.
        self.assertEqual(w.units[boat1].cargo, 0)
        self._issue_ok(w, {1: [Order(dock1, "research", item="hull_a")]})
        self.assertEqual(w.players[1].stock[0], 100 + 2 * BASE_CAP - 10)
        self._step_until(w, initial, lambda: "hull_a" in w.players[1].techs)
        self.assertEqual(w.spec(w.units[boat1]).capacity, CAP_T1)
        self.assertEqual(w.spec(w.units[boat2]).capacity, BASE_CAP)

        self._step_until(w, initial, lambda: len(_deliveries(w, boat1)) == 4)
        self.assertEqual(
            [e["amount"] for e in _deliveries(w, boat1)], [BASE_CAP, BASE_CAP, CAP_T1, CAP_T1]
        )

        # Now hull_b unlocks; research while boat1 is empty and complete two Tier-2 trips.
        self.assertEqual(w.units[boat1].cargo, 0)
        self._issue_ok(w, {1: [Order(dock1, "research", item="hull_b")]})
        self._step_until(w, initial, lambda: "hull_b" in w.players[1].techs)
        self.assertEqual(w.spec(w.units[boat1]).capacity, CAP_T2)

        self._step_until(w, initial, lambda: len(_deliveries(w, boat1)) == 6)
        self.assertEqual(
            [e["amount"] for e in _deliveries(w, boat1)],
            [BASE_CAP, BASE_CAP, CAP_T1, CAP_T1, CAP_T2, CAP_T2],
        )
        self.assertEqual(
            w.players[1].stock[0],
            100 - 10 - 15 + 2 * BASE_CAP + 2 * CAP_T1 + 2 * CAP_T2,
        )

        # Seat 2 never researched capacity techs and delivered only BASE_CAP per trip.
        seat2_amounts = [e["amount"] for e in _deliveries(w, boat2)]
        self.assertGreaterEqual(len(seat2_amounts), 4)
        self.assertTrue(all(a == BASE_CAP for a in seat2_amounts))

    def test_mid_trip_upgrade_boundaries(self):
        # Case A: hull_a completes while boat is gathering (0 < cargo < BASE_CAP) -> same trip delivers CAP_T1.
        w_gather = World(
            Grid.plain(18, 12, water_y=0),
            [Slot(1, stock=(100, 0, 0, 0))],
            rules=self.rules,
            hz=4,
            limit_s=200,
        )
        dock = w_gather.spawn(1, "dock", (3.0, 6.0))
        boat = w_gather.spawn(1, "boat", (8.5, 6.0))
        fish = w_gather.resource("food", (9.5, 6.0), 80, medium="water")
        initial = {fish: ("food", 80)}

        self._issue_ok(
            w_gather,
            {
                1: [
                    Order(boat, "gather", w_gather.resource_handle(1, fish)),
                    Order(dock, "research", item="hull_a"),
                ]
            },
        )
        # hull_a takes 2s = 8 ticks; at rate 2/s (hz=4), cargo is 4 < 6 when hull_a finishes.
        self._step_until(w_gather, initial, lambda: "hull_a" in w_gather.players[1].techs)
        self.assertEqual(w_gather.units[boat].cargo, 4)
        self.assertFalse(w_gather.units[boat].returning)
        self._step_until(w_gather, initial, lambda: len(_deliveries(w_gather, boat)) == 1)
        self.assertEqual(_deliveries(w_gather, boat)[0]["amount"], CAP_T1)

        # Case B: hull_a completes on the EXACT tick cargo reaches BASE_CAP (before returning flips).
        w_exact = World(
            Grid.plain(18, 12, water_y=0),
            [Slot(1, stock=(100, 0, 0, 0))],
            rules=self.rules,
            hz=4,
            limit_s=200,
        )
        dock_e = w_exact.spawn(1, "dock", (3.0, 6.0))
        boat_e = w_exact.spawn(1, "boat", (8.5, 6.0))
        fish_e = w_exact.resource("food", (9.5, 6.0), 80, medium="water")
        init_e = {fish_e: ("food", 80)}
        self._issue_ok(w_exact, {1: [Order(boat_e, "gather", w_exact.resource_handle(1, fish_e))]})
        # Cargo reaches 2 at tick 4; queueing 8-tick hull_a at tick 4 completes it at tick 12,
        # the exact same tick cargo reaches BASE_CAP (6) during economy.plan before produce().
        self._step_until(w_exact, init_e, lambda: w_exact.units[boat_e].cargo == 2)
        self._issue_ok(w_exact, {1: [Order(dock_e, "research", item="hull_a")]})
        self._step_until(w_exact, init_e, lambda: "hull_a" in w_exact.players[1].techs)
        self.assertEqual(w_exact.units[boat_e].cargo, BASE_CAP)
        self.assertFalse(w_exact.units[boat_e].returning)
        self._step_until(w_exact, init_e, lambda: len(_deliveries(w_exact, boat_e)) == 1)
        self.assertEqual(_deliveries(w_exact, boat_e)[0]["amount"], CAP_T1)

        # Case C: hull_a completes while boat is ALREADY returning -> delivers BASE_CAP, next trip delivers CAP_T1;
        # then hull_b completes mid-trip while gathering -> delivers CAP_T2 on that trip.
        w_ret = World(
            Grid.plain(24, 12, water_y=0),
            [Slot(1, stock=(100, 0, 0, 0))],
            rules=self.rules,
            hz=4,
            limit_s=200,
        )
        dock_r = w_ret.spawn(1, "dock", (2.0, 6.0))
        boat_r = w_ret.spawn(1, "boat", (13.5, 6.0))
        fish_r = w_ret.resource("food", (14.5, 6.0), 80, medium="water")
        init_r = {fish_r: ("food", 80)}
        self._issue_ok(w_ret, {1: [Order(boat_r, "gather", w_ret.resource_handle(1, fish_r))]})
        self._step_until(w_ret, init_r, lambda: w_ret.units[boat_r].returning)
        self.assertEqual(w_ret.units[boat_r].cargo, BASE_CAP)
        self._issue_ok(w_ret, {1: [Order(dock_r, "research", item="hull_a")]})
        self._step_until(w_ret, init_r, lambda: "hull_a" in w_ret.players[1].techs)
        # Still returning mid-water after tech finishes; must finish delivering BASE_CAP first.
        self.assertTrue(w_ret.units[boat_r].returning)
        self.assertEqual(w_ret.units[boat_r].cargo, BASE_CAP)
        self._step_until(w_ret, init_r, lambda: len(_deliveries(w_ret, boat_r)) == 2)
        self.assertEqual([e["amount"] for e in _deliveries(w_ret, boat_r)], [BASE_CAP, CAP_T1])

        # Queue hull_b while boat_r is sailing back to fish for trip 3; it finishes while gathering.
        self._step_until(w_ret, init_r, lambda: w_ret.units[boat_r].cargo == 2)
        self._issue_ok(w_ret, {1: [Order(dock_r, "research", item="hull_b")]})
        self._step_until(w_ret, init_r, lambda: len(_deliveries(w_ret, boat_r)) == 3)
        self.assertEqual([e["amount"] for e in _deliveries(w_ret, boat_r)], [BASE_CAP, CAP_T1, CAP_T2])

    def test_partial_remainder_exact_full_and_decay_early_return(self):
        # Single partial load (< BASE_CAP), exact full load (== BASE_CAP), and multi-trip remainder.
        cases = [
            ("less_than_one_boat", 4, [4]),
            ("exact_one_boat", BASE_CAP, [BASE_CAP]),
            ("multi_trip_remainder", 2 * BASE_CAP + 4, [BASE_CAP, BASE_CAP, 4]),
        ]
        for name, amount, expected in cases:
            with self.subTest(case=name):
                w = World(Grid.plain(18, 12, water_y=0), [Slot(1)], rules=self.rules, hz=4, limit_s=200)
                w.spawn(1, "dock", (3.0, 6.0))
                boat = w.spawn(1, "boat", (7.5, 6.0))
                fish = w.resource("food", (8.5, 6.0), amount, medium="water")
                initial = {fish: ("food", amount)}
                self._issue_ok(w, {1: [Order(boat, "gather", w.resource_handle(1, fish))]})
                self._step_until(w, initial, lambda: w.units[boat].order.verb == "idle")
                self.assertEqual([e["amount"] for e in _deliveries(w, boat)], expected)
                self.assertEqual(w.players[1].stock[0], amount)
                self.assertEqual(w.nodes[fish].amount, 0)
                self.assertEqual(w.units[boat].cargo, 0)
                self.assertEqual(w.counts["depleted"], 1)

        # Decay drains remaining fish before full load -> early return delivers only collected units.
        w_dec = World(
            Grid.plain(18, 12, water_y=0),
            [Slot(1)],
            rules=self.rules,
            hz=4,
            limit_s=200,
            systems={"harvest": self.harvest_cfg},
        )
        w_dec.spawn(1, "dock", (3.0, 6.0))
        boat = w_dec.spawn(1, "boat", (7.5, 6.0))
        fish = w_dec.resource("food", (8.5, 6.0), 7, medium="water", source="spoiling_shoal")
        initial = {fish: ("food", 7)}
        self._issue_ok(w_dec, {1: [Order(boat, "gather", w_dec.resource_handle(1, fish))]})
        self._step_until(w_dec, initial, lambda: w_dec.units[boat].order.verb == "idle")
        row = w_dec.harvest.state()["nodes"][str(fish)]
        self.assertGreater(row["collected"], 0)
        self.assertLess(row["collected"], BASE_CAP)
        self.assertGreater(row["decayed"], 0)
        self.assertEqual(row["collected"] + row["decayed"], 7)
        self.assertEqual([e["amount"] for e in _deliveries(w_dec, boat)], [row["collected"]])
        self.assertEqual(w_dec.players[1].stock[0], row["collected"])
        self.assertEqual(w_dec.counts["harvest_depleted"], 1)
        self.assertEqual(w_dec.counts["depleted"], 1)

    def test_dock_destroyed_waiting_rebuild_redirect_and_boat_loss(self):
        # Sub-case A: Only dock destroyed mid-return; boat ignores land depot, enemy dock and
        # unfinished foundation, then delivers preserved cargo once rebuilt dock completes.
        w = World(
            Grid.plain(20, 14, water_y=6),
            [Slot(1, stock=(0, 100, 0, 0)), Slot(2)],
            rules=self.rules,
            hz=4,
            limit_s=200,
        )
        dock1 = w.spawn(1, "dock", (5.0, 7.0))
        w.spawn(1, "land_depot", (7.0, 4.0))
        w.spawn(2, "dock", (12.0, 7.0))
        builder = w.spawn(1, "builder", (5.0, 5.5))
        boat = w.spawn(1, "boat", (9.5, 8.0))
        fish = w.resource("food", (10.5, 8.0), BASE_CAP, medium="water")
        initial = {fish: ("food", BASE_CAP)}

        self._issue_ok(w, {1: [Order(boat, "gather", w.resource_handle(1, fish))]})
        self._step_until(w, initial, lambda: w.units[boat].returning)
        self.assertEqual(w.units[boat].cargo, BASE_CAP)

        # Destroy the only own dock; wait 8 ticks with only land_depot + enemy dock available.
        w.kill(w.units[dock1], 0)
        for _ in range(8):
            w.step()
            self._check_invariants(w, initial)
            self.assertEqual(w.counts["delivery"], 0)
            self.assertEqual(w.units[boat].cargo, BASE_CAP)
            self.assertTrue(w.units[boat].returning)

        # Start rebuilding a dock foundation; boat must not deliver before construction finishes.
        self._issue_ok(w, {1: [Order(builder, "build", point=(5.0, 7.0), item="dock")]})
        rebuilt = max(uid for uid, u in w.units.items() if u.owner == 1 and u.kind == "dock")
        self.assertGreater(w.units[rebuilt].builders_needed, 0)
        while w.units[rebuilt].builders_needed > 1:
            w.step()
            self._check_invariants(w, initial)
            self.assertEqual(w.counts["delivery"], 0)
            self.assertEqual(w.units[boat].cargo, BASE_CAP)

        self._step_until(w, initial, lambda: w.units[boat].order.verb == "idle")
        deliveries = _deliveries(w, boat)
        self.assertEqual(len(deliveries), 1)
        self.assertEqual(deliveries[0]["target"], rebuilt)
        self.assertEqual(deliveries[0]["amount"], BASE_CAP)
        self.assertEqual(w.players[1].stock[0], BASE_CAP)

        # Sub-case B: Two reachable docks -> destroying the nearer dock mid-return redirects to
        # the surviving dock; interrupting a researching dock cancels tech without raising capacity;
        # sinking a loaded boat records lost cargo without crediting stock.
        w2 = World(
            Grid.plain(20, 16, water_y=0),
            [Slot(1, stock=(100, 0, 0, 0))],
            rules=self.rules,
            hz=4,
            limit_s=200,
        )
        near_dock = w2.spawn(1, "dock", (5.0, 6.0))
        far_dock = w2.spawn(1, "dock", (5.0, 12.0))
        boat2 = w2.spawn(1, "boat", (10.5, 6.0))
        fish2 = w2.resource("food", (11.5, 6.0), 30, medium="water")
        init2 = {fish2: ("food", 30)}
        self._issue_ok(
            w2,
            {
                1: [
                    Order(boat2, "gather", w2.resource_handle(1, fish2)),
                    Order(near_dock, "research", item="hull_a"),
                ]
            },
        )
        # Kill near_dock mid-research (before 8 ticks) and let boat2 redirect to far_dock.
        for _ in range(4):
            w2.step()
            self._check_invariants(w2, init2)
        w2.kill(w2.units[near_dock], 0)
        self.assertEqual(w2.counts["interrupted"], 1)
        self.assertNotIn("hull_a", w2.players[1].techs)
        self.assertEqual(w2.spec(w2.units[boat2]).capacity, BASE_CAP)

        self._step_until(w2, init2, lambda: len(_deliveries(w2, boat2)) == 1)
        self.assertEqual(_deliveries(w2, boat2)[0]["target"], far_dock)
        self.assertEqual(_deliveries(w2, boat2)[0]["amount"], BASE_CAP)

        # Boat gathers partial cargo on trip 2 and is sunk -> cargo booked as lost, stock unchanged.
        self._step_until(w2, init2, lambda: w2.units[boat2].cargo == 3)
        stock_before_loss = w2.players[1].stock[0]
        w2.kill(w2.units[boat2], 0)
        self._check_invariants(w2, init2)
        self.assertEqual(w2.players[1].stock[0], stock_before_loss)
        self.assertEqual(w2.players[1].totals["lost"][0], 3)

    def test_retarget_different_sources_and_resource_kinds(self):
        w = World(
            Grid.plain(20, 16, water_y=4),
            [Slot(1)],
            rules=self.rules,
            hz=4,
            limit_s=250,
            systems={"harvest": self.harvest_cfg},
        )
        w.spawn(1, "dock", (3.0, 8.0))
        boat = w.spawn(1, "boat", (7.5, 8.0))
        shoal_a = w.resource("food", (8.5, 8.0), 20, medium="water", source="coastal_shoal")
        shoal_b = w.resource("food", (8.5, 11.0), 20, medium="water", source="deep_shoal")
        timber = w.resource("wood", (8.5, 13.5), 20, medium="water", source="drift_timber")
        berry = w.resource("food", (8.5, 2.5), 20, medium="land", source="land_berry")
        initial = {
            shoal_a: ("food", 20),
            shoal_b: ("food", 20),
            timber: ("wood", 20),
            berry: ("food", 20),
        }

        # Disallowed land source is rejected cleanly without disturbing state.
        self.assertEqual(
            w.issue({1: [Order(boat, "gather", w.resource_handle(1, berry))]})[0][2],
            "unknown_resource",
        )

        # Sub-case A: Switch between two different Harvest sources of the SAME kind (food).
        self._issue_ok(w, {1: [Order(boat, "gather", w.resource_handle(1, shoal_a))]})
        self._step_until(w, initial, lambda: w.units[boat].cargo == 3)
        w.step()  # accumulate fractional u.work on shoal_a before switching
        self._check_invariants(w, initial)
        self.assertGreater(w.units[boat].work, 0)

        self._issue_ok(w, {1: [Order(boat, "gather", w.resource_handle(1, shoal_b))]})
        self.assertEqual(w.units[boat].work, 0)
        self.assertEqual(w.units[boat].cargo, 3)
        self.assertEqual(w.units[boat].cargo_kind, "food")

        # Boat tops up 3 more from deep_shoal and delivers a single full load of 6.
        self._step_until(w, initial, lambda: len(_deliveries(w, boat)) == 1)
        self.assertEqual(_deliveries(w, boat)[0]["resource"], "food")
        self.assertEqual(_deliveries(w, boat)[0]["amount"], BASE_CAP)
        nodes_state = w.harvest.state()["nodes"]
        self.assertEqual(nodes_state[str(shoal_a)]["collected"], 3)
        self.assertEqual(nodes_state[str(shoal_b)]["collected"], 3)

        # Sub-case B: Switch to a DIFFERENT resource kind (food -> wood) while holding partial food.
        self._step_until(w, initial, lambda: w.units[boat].cargo == 2)
        self.assertEqual(w.units[boat].cargo_kind, "food")
        self._issue_ok(w, {1: [Order(boat, "gather", w.resource_handle(1, timber))]})
        # Early return deposits 2 food first, then gathers and delivers full 6 wood.
        self._step_until(w, initial, lambda: len(_deliveries(w, boat)) == 3)
        trips = [(e["resource"], e["amount"]) for e in _deliveries(w, boat)]
        self.assertEqual(trips, [("food", BASE_CAP), ("food", 2), ("wood", BASE_CAP)])
        self.assertEqual(w.players[1].stock[0], BASE_CAP + 2)
        self.assertEqual(w.players[1].stock[1], BASE_CAP)

        # Sub-case C: Early return from a depleted food node cancelled by switching to fresh food.
        w2 = World(Grid.plain(20, 12, water_y=0), [Slot(1)], rules=self.rules, hz=4, limit_s=200)
        w2.spawn(1, "dock", (2.0, 6.0))
        boat2 = w2.spawn(1, "boat", (10.5, 6.0))
        small = w2.resource("food", (11.5, 6.0), 4, medium="water")
        fresh = w2.resource("food", (11.5, 9.0), 20, medium="water")
        init2 = {small: ("food", 4), fresh: ("food", 20)}
        self._issue_ok(w2, {1: [Order(boat2, "gather", w2.resource_handle(1, small))]})
        self._step_until(w2, init2, lambda: w2.units[boat2].returning)
        self.assertEqual(w2.units[boat2].cargo, 4)
        self._issue_ok(w2, {1: [Order(boat2, "gather", w2.resource_handle(1, fresh))]})
        self.assertFalse(w2.units[boat2].returning)
        self._step_until(w2, init2, lambda: len(_deliveries(w2, boat2)) == 1)
        self.assertEqual(_deliveries(w2, boat2)[0]["amount"], BASE_CAP)
        self.assertEqual(w2.nodes[small].amount, 0)
        self.assertEqual(w2.nodes[fresh].amount, 18)

    def test_same_resource_contention_boats_and_cross_medium(self):
        # Sub-case A: Two seats contest amount=7 (last unit raced on the exact same tick).
        w = World(
            Grid.plain(20, 12, water_y=0),
            [Slot(1), Slot(2)],
            rules=self.rules,
            hz=4,
            limit_s=200,
            systems={"harvest": self.harvest_cfg},
        )
        w.spawn(1, "dock", (3.0, 6.0))
        w.spawn(2, "dock", (16.0, 6.0))
        b1 = w.spawn(1, "boat", (8.5, 6.0))
        b2 = w.spawn(2, "boat", (10.5, 6.0))
        fish = w.resource("food", (9.5, 6.0), 7, medium="water", source="coastal_shoal")
        initial = {fish: ("food", 7)}
        self._issue_ok(
            w,
            {
                1: [Order(b1, "gather", w.resource_handle(1, fish))],
                2: [Order(b2, "gather", w.resource_handle(2, fish))],
            },
        )
        self._step_until(
            w, initial, lambda: all(w.units[u].order.verb == "idle" for u in (b1, b2))
        )
        self.assertEqual(w.nodes[fish].amount, 0)
        self.assertEqual(w.players[1].stock[0] + w.players[2].stock[0], 7)
        self.assertEqual(w.players[1].stock[0], 4)
        self.assertEqual(w.players[2].stock[0], 3)
        by_owner = w.harvest.state()["nodes"][str(fish)]["collected_by_owner"]
        self.assertEqual(by_owner, {"1": 4, "2": 3})

        # Sub-case B: Two boats contest a 1-fish node -> loser with 0 cargo goes idle cleanly.
        w_one = World(
            Grid.plain(20, 12, water_y=0),
            [Slot(1), Slot(2)],
            rules=self.rules,
            hz=4,
            limit_s=200,
        )
        w_one.spawn(1, "dock", (3.0, 6.0))
        w_one.spawn(2, "dock", (16.0, 6.0))
        u1 = w_one.spawn(1, "boat", (8.5, 6.0))
        u2 = w_one.spawn(2, "boat", (10.5, 6.0))
        one = w_one.resource("food", (9.5, 6.0), 1, medium="water")
        init_one = {one: ("food", 1)}
        self._issue_ok(
            w_one,
            {
                1: [Order(u1, "gather", w_one.resource_handle(1, one))],
                2: [Order(u2, "gather", w_one.resource_handle(2, one))],
            },
        )
        self._step_until(
            w_one, init_one, lambda: all(w_one.units[u].order.verb == "idle" for u in (u1, u2))
        )
        self.assertEqual(w_one.players[1].stock[0] + w_one.players[2].stock[0], 1)
        self.assertEqual(len(_deliveries(w_one)), 1)
        self.assertEqual(w_one.counts["depleted"], 2)

        # Sub-case C: 3 boats across 2 seats on deep_shoal (prep_seconds > 0), amount=10.
        w3 = World(
            Grid.plain(20, 12, water_y=0),
            [Slot(1), Slot(2)],
            rules=self.rules,
            hz=4,
            limit_s=200,
            systems={"harvest": self.harvest_cfg},
        )
        w3.spawn(1, "dock", (3.0, 6.0))
        w3.spawn(2, "dock", (16.0, 6.0))
        s1a = w3.spawn(1, "boat", (8.5, 5.7))
        s1b = w3.spawn(1, "boat", (8.5, 6.3))
        s2a = w3.spawn(2, "boat", (10.5, 6.0))
        deep = w3.resource("food", (9.5, 6.0), 10, medium="water", source="deep_shoal")
        init3 = {deep: ("food", 10)}
        self._issue_ok(
            w3,
            {
                1: [
                    Order(s1a, "gather", w3.resource_handle(1, deep)),
                    Order(s1b, "gather", w3.resource_handle(1, deep)),
                ],
                2: [Order(s2a, "gather", w3.resource_handle(2, deep))],
            },
        )
        self._step_until(
            w3, init3, lambda: all(w3.units[u].order.verb == "idle" for u in (s1a, s1b, s2a))
        )
        self.assertEqual(w3.players[1].stock[0] + w3.players[2].stock[0], 10)
        by_owner3 = w3.harvest.state()["nodes"][str(deep)]["collected_by_owner"]
        self.assertEqual(by_owner3["1"], w3.players[1].stock[0])
        self.assertEqual(by_owner3["2"], w3.players[2].stock[0])

        # Sub-case D: Cross-medium contention on coastal_shoal (land builder + water boat).
        w_mix = World(
            Grid.plain(18, 12, water_y=5),
            [Slot(1)],
            rules=self.rules,
            hz=4,
            limit_s=200,
            systems={"harvest": self.harvest_cfg},
        )
        dock_m = w_mix.spawn(1, "dock", (4.0, 8.0))
        depot_m = w_mix.spawn(1, "land_depot", (4.0, 2.0))
        boat_m = w_mix.spawn(1, "boat", (9.5, 5.8))
        worker_m = w_mix.spawn(1, "builder", (9.5, 4.7))
        shore = w_mix.resource("food", (9.5, 5.2), 9, medium="water", source="coastal_shoal")
        init_m = {shore: ("food", 9)}
        self._issue_ok(
            w_mix,
            {
                1: [
                    Order(boat_m, "gather", w_mix.resource_handle(1, shore)),
                    Order(worker_m, "gather", w_mix.resource_handle(1, shore)),
                ]
            },
        )
        self._step_until(
            w_mix, init_m, lambda: all(w_mix.units[u].order.verb == "idle" for u in (boat_m, worker_m))
        )
        self.assertEqual(w_mix.players[1].stock[0], 9)
        boat_dels = _deliveries(w_mix, boat_m)
        worker_dels = _deliveries(w_mix, worker_m)
        self.assertTrue(boat_dels and all(e["target"] == dock_m for e in boat_dels))
        self.assertTrue(worker_dels and all(e["target"] == depot_m for e in worker_dels))

    def test_no_land_shortcut_detour_and_gather_barrier(self):
        # Sub-case A: 2-tile-wide land headland between fish and dock; boat must detour through water.
        rows_headland = ["~~~~~..~~~~~~"] * 8 + ["~~~~~~~~~~~~~"] * 3
        grid_headland = Grid(rows_headland)
        self.assertFalse(grid_headland.straight((2.5, 4.0), (9.0, 4.0), "water"))

        w_detour = World(grid_headland, [Slot(1)], rules=self.rules, hz=4, limit_s=200)
        w_detour.spawn(1, "dock", (9.0, 4.0))
        boat = w_detour.spawn(1, "boat", (3.5, 4.0))
        fish = w_detour.resource("food", (2.5, 4.0), BASE_CAP, medium="water")
        init_detour = {fish: ("food", BASE_CAP)}
        self._issue_ok(w_detour, {1: [Order(boat, "gather", w_detour.resource_handle(1, fish))]})

        max_y = 0.0
        for _ in range(200):
            w_detour.step()
            self._check_invariants(w_detour, init_detour)
            max_y = max(max_y, w_detour.units[boat].y)
            if w_detour.units[boat].order.verb == "idle":
                break
        else:
            self.fail("detouring boat did not complete delivery")

        self.assertGreater(max_y, 8.0)  # had to round the tip of the 8-row headland
        self.assertEqual([e["amount"] for e in _deliveries(w_detour, boat)], [BASE_CAP])
        detour_tick = _deliveries(w_detour, boat)[0]["tick"]

        # Compare against identical coordinates on open water: detour must take strictly longer.
        w_open = World(Grid.plain(13, 11, water_y=0), [Slot(1)], rules=self.rules, hz=4, limit_s=200)
        w_open.spawn(1, "dock", (9.0, 4.0))
        boat_open = w_open.spawn(1, "boat", (3.5, 4.0))
        fish_open = w_open.resource("food", (2.5, 4.0), BASE_CAP, medium="water")
        init_open = {fish_open: ("food", BASE_CAP)}
        self._issue_ok(
            w_open, {1: [Order(boat_open, "gather", w_open.resource_handle(1, fish_open))]}
        )
        self._step_until(w_open, init_open, lambda: w_open.units[boat_open].order.verb == "idle")
        open_tick = _deliveries(w_open, boat_open)[0]["tick"]
        self.assertGreater(detour_tick, open_tick)

        # Sub-case B: 1-tile land isthmus blocks fishing across land (no cross-land gathering).
        rows_isthmus = ["~~~~~.~~~~~~"] * 10
        w_bar = World(Grid(rows_isthmus), [Slot(1)], rules=self.rules, hz=4, limit_s=200)
        w_bar.spawn(1, "dock", (2.0, 5.0))
        boat_bar = w_bar.spawn(1, "boat", (4.5, 5.0))
        fish_bar = w_bar.resource("food", (6.1, 5.0), BASE_CAP, medium="water")
        init_bar = {fish_bar: ("food", BASE_CAP)}
        self._issue_ok(
            w_bar, {1: [Order(boat_bar, "gather", w_bar.resource_handle(1, fish_bar))]}
        )
        for _ in range(30):
            w_bar.step()
            self._check_invariants(w_bar, init_bar)
        self.assertEqual(w_bar.units[boat_bar].cargo, 0)
        self.assertEqual(w_bar.nodes[fish_bar].amount, BASE_CAP)
        self.assertGreaterEqual(w_bar.counts["blocked"], 1)


if __name__ == "__main__":
    unittest.main()
