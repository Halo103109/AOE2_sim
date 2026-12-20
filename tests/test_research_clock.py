"""Independent hand-calculable verification of research/production clocks, costs, and events."""
from __future__ import annotations

from math import ceil
from pathlib import Path
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.accounting import summarize
from sim.economy import audit

SIM_DIR = Path(__file__).resolve().parents[1]
REFERENCE_RULES = SIM_DIR / "reference.json"
STANDARD_RULES = SIM_DIR / "standard.json"
BUDGET = (2000, 2000, 2000, 2000)


def expected_ticks(seconds: float, hz: int) -> int:
    return max(1, ceil(seconds * hz - 1e-10))


def synthetic_rules() -> Rules:
    """Small hand-calculable ruleset covering hz, speed, queuing, upgrades, and civ modifiers."""
    return Rules.from_dict(
        {
            "schema": "sim.rules.v1",
            "label": "synthetic-research-clock-v1",
            "types": {
                "hall": {
                    "hp": 1000,
                    "footprint": 3,
                    "housing": 10,
                    "garrison": 4,
                    "cost": [0, 200, 0, 0],
                    "seconds": 10,
                },
                "hut": {
                    "hp": 250,
                    "footprint": 2,
                    "housing": 2,
                    "cost": [0, 30, 0, 0],
                    "seconds": 2,
                },
                "camp": {
                    "hp": 600,
                    "footprint": 3,
                    "cost": [0, 120, 0, 0],
                    "seconds": 8,
                },
                "lab": {
                    "hp": 500,
                    "footprint": 2,
                    "cost": [0, 100, 0, 0],
                    "seconds": 6,
                },
                "foot": {
                    "hp": 40,
                    "speed": 1.0,
                    "attack": 4,
                    "armor": 1,
                    "group": "infantry",
                    "producer": "camp",
                    "cost": [50, 0, 25, 0],
                    "seconds": 2.5,
                    "pop": 1,
                },
                "elite": {
                    "hp": 60,
                    "speed": 1.2,
                    "attack": 7,
                    "armor": 2,
                    "group": "infantry",
                    "producer": "camp",
                    "cost": [40, 0, 35, 0],
                    "seconds": 1.5,
                    "pop": 1,
                    "requires": ["promote"],
                },
                "quick": {
                    "hp": 20,
                    "speed": 1.0,
                    "attack": 2,
                    "group": "scout",
                    "producer": "camp",
                    "cost": [20, 10, 0, 0],
                    "seconds": 0,
                    "pop": 1,
                },
            },
            "techs": {
                "promote": {
                    "producer": "lab",
                    "age": 1,
                    "seconds": 5.0,
                    "cost": [120, 0, 80, 0],
                    "convert": ["foot", "elite"],
                },
                "drill": {
                    "producer": "lab",
                    "age": 1,
                    "seconds": 3.0,
                    "cost": [60, 40, 0, 0],
                    "effects": [
                        {
                            "targets": ["group:infantry"],
                            "multiply": {"seconds": 0.8},
                            "cost": {"food": 0.9},
                            "add": {"attack": 2},
                        }
                    ],
                },
                "method": {
                    "producer": "lab",
                    "age": 1,
                    "seconds": 2.0,
                    "cost": [40, 0, 0, 0],
                    "effects": [
                        {
                            "targets": ["theory"],
                            "cost": {"food": 0.5, "gold": 0.5},
                            "multiply": {"seconds": 0.5},
                        }
                    ],
                },
                "theory": {
                    "producer": "lab",
                    "age": 1,
                    "seconds": 6.0,
                    "cost": [100, 0, 50, 0],
                },
                "era_two": {
                    "producer": "hall",
                    "age": 1,
                    "seconds": 4.0,
                    "cost": [200, 0, 0, 0],
                    "new_age": 2,
                    "requires": ["lab"],
                },
                "plate": {
                    "producer": "lab",
                    "age": 2,
                    "seconds": 2.5,
                    "cost": [80, 0, 20, 0],
                    "changes": {"armor": 2},
                    "groups": ["infantry"],
                },
            },
            "civilizations": {
                "scholars": {
                    "effects": [
                        {
                            "targets": ["group:infantry"],
                            "cost": {"food": 0.8, "gold": 0.9},
                            "multiply": {"seconds": 0.8},
                        },
                        {
                            "targets": ["promote", "drill"],
                            "multiply": {"seconds": 0.7},
                            "cost": {"gold": 0.75},
                        },
                    ]
                }
            },
        }
    )


def _issue_ok(test: unittest.TestCase, world: World, intents: dict[int, list[Order]]) -> None:
    replies = world.issue(intents)
    test.assertFalse(any(reason for _, _, reason in replies), replies)


def _events(world: World, kind: str, **filters) -> list[dict]:
    return [
        ev
        for ev in world.events
        if ev["event"] == kind and all(ev.get(k) == v for k, v in filters.items())
    ]


class SyntheticClockAndSpeedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = synthetic_rules()

    def test_hz_scaling_and_ceiling_quantization_for_train_and_research(self):
        # foot=2.5s, quick=0s (1-tick floor), promote=5.0s; scholars: foot=2.0s, promote=3.5s.
        cases = (
            (1, 3, 1, 5, 2, 4),
            (2, 5, 1, 10, 4, 7),
            (4, 10, 1, 20, 8, 14),
            (5, 13, 1, 25, 10, 18),
        )
        for hz, base_foot_t, quick_t, base_prom_t, civ_foot_t, civ_prom_t in cases:
            with self.subTest(hz=hz):
                self.assertEqual(base_foot_t, expected_ticks(2.5, hz))
                self.assertEqual(quick_t, expected_ticks(0.0, hz))
                self.assertEqual(base_prom_t, expected_ticks(5.0, hz))
                self.assertEqual(civ_foot_t, expected_ticks(2.0, hz))
                self.assertEqual(civ_prom_t, expected_ticks(3.5, hz))

                w = World(
                    Grid.plain(24, 24),
                    [
                        Slot(1, stock=BUDGET, civ=""),
                        Slot(2, stock=BUDGET, civ="scholars"),
                    ],
                    rules=self.rules,
                    hz=hz,
                    limit_s=60,
                )
                w.spawn(1, "hall", (3.5, 3.5))
                c1a = w.spawn(1, "camp", (8.5, 3.5))
                c1b = w.spawn(1, "camp", (13.5, 3.5))
                l1 = w.spawn(1, "lab", (18, 4))

                w.spawn(2, "hall", (3.5, 17.5))
                c2 = w.spawn(2, "camp", (8.5, 17.5))
                l2 = w.spawn(2, "lab", (14, 18))

                _issue_ok(
                    self,
                    w,
                    {
                        1: [
                            Order(c1a, "train", item="foot"),
                            Order(c1b, "train", item="quick"),
                            Order(l1, "research", item="promote"),
                        ],
                        2: [
                            Order(c2, "train", item="foot"),
                            Order(l2, "research", item="promote"),
                        ],
                    },
                )

                self.assertEqual(w.players[1].stock, [1810, 1990, 1895, 2000])
                self.assertEqual(w.players[2].stock, [1840, 2000, 1917, 2000])

                for _ in range(base_prom_t):
                    w.step()

                trained_c1a = _events(w, "trained", actor=c1a)
                trained_c1b = _events(w, "trained", actor=c1b)
                trained_c2 = _events(w, "trained", actor=c2)
                res_1 = _events(w, "researched", owner=1, item="promote")
                res_2 = _events(w, "researched", owner=2, item="promote")

                self.assertEqual([e["tick"] for e in trained_c1a], [base_foot_t])
                self.assertEqual([e["tick"] for e in trained_c1b], [quick_t])
                self.assertEqual([e["tick"] for e in trained_c2], [civ_foot_t])
                self.assertEqual([e["tick"] for e in res_1], [base_prom_t])
                self.assertEqual([e["tick"] for e in res_2], [civ_prom_t])
                self.assertAlmostEqual(res_2[0]["tick"] / hz, civ_prom_t / hz)

                audit(w)
                self.assertTrue(summarize(w)["reconciliation"]["ok"])

    def test_speed_and_cost_tech_only_affects_subsequently_queued_research(self):
        # method (2s, 40f) halves theory's cost (100f 50g -> 50f 25g) and duration (6s -> 3s).
        w = World(
            Grid.plain(20, 20),
            [Slot(1, stock=(500, 0, 500, 0)), Slot(2, stock=(500, 0, 500, 0))],
            rules=self.rules,
            hz=2,
            limit_s=30,
        )
        l1a = w.spawn(1, "lab", (3, 3))
        l1b = w.spawn(1, "lab", (7, 3))
        l2 = w.spawn(2, "lab", (3, 13))

        # Seat 1 queues theory in parallel before method completes; Seat 2 waits.
        _issue_ok(
            self,
            w,
            {
                1: [Order(l1a, "research", item="method"), Order(l1b, "research", item="theory")],
                2: [Order(l2, "research", item="method")],
            },
        )
        w.advance(until=2)
        self.assertEqual(w.players[1].techs, ["method"])
        self.assertEqual(w.players[2].techs, ["method"])
        # Already-queued theory kept original 12 ticks (8 left) and original cost.
        self.assertEqual(w.units[l1b].queue[0].ticks, 8)
        self.assertEqual(w.units[l1b].queue[0].spent, (100, 0, 50, 0))

        _issue_ok(self, w, {2: [Order(l2, "research", item="theory")]})
        self.assertEqual(w.units[l2].queue[0].ticks, 6)
        self.assertEqual(w.units[l2].queue[0].spent, (50, 0, 25, 0))

        w.advance(until=6)
        res1 = _events(w, "researched", owner=1, item="theory")[0]
        res2 = _events(w, "researched", owner=2, item="theory")[0]
        self.assertEqual(res1["tick"], 12)  # t = 6.0s
        self.assertEqual(res2["tick"], 10)  # t = 2.0s + 3.0s = 5.0s (finishes earlier!)
        self.assertEqual(w.players[1].stock, [360, 0, 450, 0])
        self.assertEqual(w.players[2].stock, [410, 0, 475, 0])
        audit(w)
        self.assertTrue(summarize(w)["reconciliation"]["ok"])


class ParallelAndQueueTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = synthetic_rules()

    def test_parallel_buildings_vs_serialized_queue_and_per_job_ceiling(self):
        # Two 2.5s foot jobs: at hz=1, serialized takes ceil(2.5)+ceil(2.5)=6s (not 5s), parallel takes 3s.
        # At hz=2, serialized takes 5+5=10 ticks (5.0s), parallel takes 5 ticks (2.5s).
        for hz, single_ticks, pair_ticks in ((1, 3, 6), (2, 5, 10)):
            with self.subTest(hz=hz):
                w = World(
                    Grid.plain(24, 24),
                    [Slot(1, stock=BUDGET), Slot(2, stock=BUDGET)],
                    rules=self.rules,
                    hz=hz,
                    limit_s=30,
                )
                w.spawn(1, "hall", (3.5, 3.5))
                s1_camp = w.spawn(1, "camp", (8.5, 3.5))
                s1_lab = w.spawn(1, "lab", (14, 4))

                w.spawn(2, "hall", (3.5, 17.5))
                s2_c1 = w.spawn(2, "camp", (8.5, 17.5))
                s2_c2 = w.spawn(2, "camp", (13.5, 17.5))
                s2_l1 = w.spawn(2, "lab", (18, 18))
                s2_l2 = w.spawn(2, "lab", (21, 18))

                # Seat 1 stacks 2 foot on 1 camp and 2 techs on 1 lab across two issue() calls.
                _issue_ok(
                    self,
                    w,
                    {
                        1: [Order(s1_camp, "train", item="foot"), Order(s1_lab, "research", item="promote")],
                        2: [
                            Order(s2_c1, "train", item="foot"),
                            Order(s2_c2, "train", item="foot"),
                            Order(s2_l1, "research", item="promote"),
                            Order(s2_l2, "research", item="drill"),
                        ],
                    },
                )
                _issue_ok(
                    self,
                    w,
                    {1: [Order(s1_camp, "train", item="foot"), Order(s1_lab, "research", item="drill")]},
                )

                # Upfront stock payment is identical for both seats.
                expected_stock = [2000 - 100 - 120 - 60, 2000 - 40, 2000 - 50 - 80, 2000]
                self.assertEqual(w.players[1].stock, expected_stock)
                self.assertEqual(w.players[2].stock, expected_stock)
                self.assertEqual(w.players[1].reserved, 2)
                self.assertEqual(w.players[2].reserved, 2)

                for _ in range(8 * hz):
                    w.step()

                self.assertEqual(
                    [e["tick"] for e in _events(w, "trained", owner=1)],
                    [single_ticks, pair_ticks],
                )
                self.assertEqual(
                    [e["tick"] for e in _events(w, "trained", owner=2)],
                    [single_ticks, single_ticks],
                )
                self.assertEqual(
                    [(e["item"], e["tick"]) for e in _events(w, "researched", owner=1)],
                    [("promote", 5 * hz), ("drill", 8 * hz)],
                )
                self.assertEqual(
                    [(e["item"], e["tick"]) for e in _events(w, "researched", owner=2)],
                    [("drill", 3 * hz), ("promote", 5 * hz)],
                )
                audit(w)
                self.assertTrue(summarize(w)["reconciliation"]["ok"])

    def test_queue_limits_conflicts_duplicate_tech_and_budget_tie_break(self):
        w = World(
            Grid.plain(24, 24),
            [Slot(1, stock=(180, 0, 100, 0)), Slot(2, stock=(500, 0, 500, 0))],
            rules=self.rules,
            hz=2,
            limit_s=30,
        )
        w.spawn(1, "hall", (3.5, 3.5))
        c1 = w.spawn(1, "camp", (8.5, 3.5))
        c2 = w.spawn(1, "camp", (13.5, 3.5))
        l1 = w.spawn(1, "lab", (18, 4))
        l2 = w.spawn(1, "lab", (21, 4))
        l_other = w.spawn(2, "lab", (18, 16))

        # Two orders for the same building in one issue() call conflict; no stock spent.
        conflict = w.issue({1: [Order(c1, "train", item="foot"), Order(c1, "train", item="foot")]})
        self.assertEqual([r[2] for r in conflict], ["conflict", "conflict"])
        self.assertEqual(w.players[1].stock, [180, 0, 100, 0])

        # Tuple order breaks shared budget tie: l1 gets promote (120f 80g), c1 gets foot (50f 25g -> only 20g left!).
        replies = w.issue(
            {
                1: [
                    Order(l1, "research", item="promote"),
                    Order(c1, "train", item="foot"),
                ]
            }
        )
        self.assertEqual([r[2] for r in replies], ["", "resources"])
        self.assertEqual(w.players[1].stock, [60, 0, 20, 0])

        # Duplicate tech rejected on second lab of same seat, allowed on seat 2.
        dup = w.issue(
            {
                1: [Order(l2, "research", item="promote")],
                2: [Order(l_other, "research", item="promote")],
            }
        )
        self.assertEqual(dup, ((1, l2, "duplicate_tech"), (2, l_other, "")))

        # Queue cap of 5 per building: top up stock via a fresh world for clean 5+1 test.
        w2 = World(Grid.plain(16, 16), [Slot(1, stock=BUDGET)], rules=self.rules, hz=2)
        w2.spawn(1, "hall", (3.5, 3.5))
        camp = w2.spawn(1, "camp", (8.5, 3.5))
        for _ in range(5):
            _issue_ok(self, w2, {1: [Order(camp, "train", item="foot")]})
        sixth = w2.issue({1: [Order(camp, "train", item="foot")]})
        self.assertEqual(sixth, ((1, camp, "queue_unavailable"),))
        self.assertEqual(len(w2.units[camp].queue), 5)
        self.assertEqual(w2.players[1].stock, [1750, 2000, 1875, 2000])
        audit(w)
        audit(w2)

    def test_population_stalled_front_unit_blocks_queued_tech_until_housing_returns(self):
        # Single producer building with both unit and tech via custom small rules.
        r = Rules.from_dict(
            {
                "schema": "sim.rules.v1",
                "label": "stall-behind-unit",
                "types": {
                    "hall": {"hp": 500, "footprint": 3, "housing": 2, "cost": [0, 100, 0, 0], "seconds": 10},
                    "hut": {"hp": 200, "footprint": 2, "housing": 2, "cost": [0, 20, 0, 0], "seconds": 2},
                    "worker": {"hp": 25, "speed": 1.0, "producer": "hall", "cost": [50, 0, 0, 0], "seconds": 2},
                },
                "techs": {
                    "boost": {
                        "producer": "hall",
                        "age": 1,
                        "seconds": 1.0,
                        "cost": [10, 0, 0, 0],
                        "effects": [{"targets": ["worker"], "add": {"hp": 5}}],
                    }
                },
            }
        )
        w = World(Grid.plain(16, 16), [Slot(1, stock=(500, 500, 0, 0))], rules=r, hz=2, limit_s=30)
        hall = w.spawn(1, "hall", (4.5, 4.5))
        hut = w.spawn(1, "hut", (9, 5))
        w.spawn(1, "worker", (8.5, 8.5))
        w.spawn(1, "worker", (9.5, 8.5))

        _issue_ok(self, w, {1: [Order(hall, "train", item="worker")]})
        _issue_ok(self, w, {1: [Order(hall, "research", item="boost")]})
        w.step()
        w.kill(w.units[hut], 0)  # housing 4 -> 2 while pop == 2

        for _ in range(5):
            w.step()  # tick 6: worker reached 0 ticks at tick 4, remains stalled
        self.assertEqual(w.players[1].pop, 2)
        self.assertEqual(w.players[1].reserved, 1)
        self.assertEqual([(j.item, j.ticks) for j in w.units[hall].queue], [("worker", 0), ("boost", 2)])
        self.assertEqual(w.players[1].techs, [])

        w.spawn(1, "hut", (9, 5))
        w.step()  # tick 7: worker spawns immediately; boost has not decremented yet
        self.assertEqual(w.players[1].pop, 3)
        self.assertEqual([(j.item, j.ticks) for j in w.units[hall].queue], [("boost", 2)])
        w.step()
        w.step()  # tick 9: boost completes 2 ticks (1.0s) after worker cleared
        self.assertEqual(w.players[1].techs, ["boost"])
        self.assertEqual(_events(w, "trained", owner=1)[0]["tick"], 7)
        self.assertEqual(_events(w, "researched", owner=1)[0]["tick"], 9)
        audit(w)
        self.assertTrue(summarize(w)["reconciliation"]["ok"])


class CancelAndInterruptionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = synthetic_rules()

    def test_mid_progress_cancel_pops_front_refunds_full_and_does_not_save_progress(self):
        w = World(Grid.plain(20, 20), [Slot(1, stock=BUDGET)], rules=self.rules, hz=4, limit_s=30)
        l1 = w.spawn(1, "lab", (4, 4))
        l2 = w.spawn(1, "lab", (9, 4))

        _issue_ok(self, w, {1: [Order(l1, "research", item="promote")]})  # 20 ticks, (120,0,80,0)
        _issue_ok(self, w, {1: [Order(l1, "research", item="drill")]})    # 12 ticks, (60,40,0,0)
        self.assertEqual(w.players[1].stock, [1820, 1960, 1920, 2000])

        w.advance(until=2.5)  # 10 ticks elapsed on promote, 0 on drill
        self.assertEqual([(j.item, j.ticks) for j in w.units[l1].queue], [("promote", 10), ("drill", 12)])

        _issue_ok(self, w, {1: [Order(l1, "cancel")]})
        # Front job (promote) popped with 100% refund; drill remains untouched at 12 ticks.
        self.assertEqual([(j.item, j.ticks) for j in w.units[l1].queue], [("drill", 12)])
        self.assertEqual(w.players[1].stock, [1940, 1960, 2000, 2000])
        self.assertEqual(w.players[1].totals["refund"], [120, 0, 80, 0])
        cancelled = _events(w, "cancelled", actor=l1)
        self.assertEqual(len(cancelled), 1)
        self.assertEqual((cancelled[0]["tick"], cancelled[0]["item"], cancelled[0]["refund"]), (10, "promote", (120, 0, 80, 0)))

        # Re-queueing promote on l2 pays full cost again and restarts at full 20 ticks (no saved progress).
        _issue_ok(self, w, {1: [Order(l2, "research", item="promote")]})
        self.assertEqual(w.units[l2].queue[0].ticks, 20)
        self.assertEqual(w.players[1].stock, [1820, 1960, 1920, 2000])

        w.advance(until=7.5)
        self.assertEqual(_events(w, "researched", item="drill")[0]["tick"], 22)    # 10 + 12 = 22 (5.5s)
        self.assertEqual(_events(w, "researched", item="promote")[0]["tick"], 30)  # 10 + 20 = 30 (7.5s)
        audit(w)
        self.assertTrue(summarize(w)["reconciliation"]["ok"])

    def test_cancel_on_final_tick_preempts_completion_while_destruction_forfeits_cost(self):
        w = World(Grid.plain(20, 20), [Slot(1, stock=BUDGET)], rules=self.rules, hz=2, limit_s=30)
        l1 = w.spawn(1, "lab", (4, 4))
        l2 = w.spawn(1, "lab", (9, 4))

        _issue_ok(
            self,
            w,
            {
                1: [
                    Order(l1, "research", item="promote"),  # 10 ticks, (120,0,80,0)
                    Order(l2, "research", item="drill"),    # 6 ticks, (60,40,0,0)
                ]
            },
        )
        # Advance 5 ticks (drill has 1 tick left, promote has 5 ticks left).
        for _ in range(5):
            w.step()
        self.assertEqual(w.units[l2].queue[0].ticks, 1)

        # Cancel drill inside the exact tick it would finish: issue runs before produce().
        w.step({1: [Order(l2, "cancel")]})
        self.assertNotIn("drill", w.players[1].techs)
        self.assertEqual(_events(w, "researched", item="drill"), [])
        self.assertEqual(w.players[1].totals["refund"], [60, 40, 0, 0])
        self.assertEqual(w.players[1].stock, [1880, 2000, 1920, 2000])

        # Destroy l1 mid-research: NO refund, sunk cost logged as interrupted, re-queueable on l2.
        w.kill(w.units[l1], 0)
        self.assertEqual(w.players[1].stock, [1880, 2000, 1920, 2000])
        self.assertEqual(w.players[1].totals["interrupted"], [120, 0, 80, 0])
        self.assertEqual(_events(w, "interrupted", actor=l1)[0]["item"], "promote")
        self.assertNotIn("promote", w.players[1].techs)

        _issue_ok(self, w, {1: [Order(l2, "research", item="promote")]})
        self.assertEqual(w.players[1].stock, [1760, 2000, 1840, 2000])
        for _ in range(10):
            w.step()
        self.assertEqual(w.players[1].techs, ["promote"])
        audit(w)
        self.assertTrue(summarize(w)["reconciliation"]["ok"])

    def test_construction_cancel_job_removes_back_slot_without_resetting_front_clock(self):
        w = World(
            Grid.plain(20, 20),
            [Slot(1, stock=BUDGET)],
            rules=self.rules,
            hz=2,
            limit_s=30,
            systems={"construction": {}},
        )
        l1 = w.spawn(1, "lab", (4, 4))
        _issue_ok(self, w, {1: [Order(l1, "research", item="promote")]})  # 10 ticks, (120,0,80,0)
        _issue_ok(self, w, {1: [Order(l1, "research", item="drill")]})    # 6 ticks, (60,40,0,0)
        w.advance(until=2)  # 4 ticks elapsed on promote -> 6 left

        _issue_ok(self, w, {1: [Order(l1, "cancel_job", target=1)]})
        self.assertEqual([(j.item, j.ticks) for j in w.units[l1].queue], [("promote", 6)])
        self.assertEqual(w.players[1].stock, [1880, 2000, 1920, 2000])
        ev = _events(w, "cancelled", actor=l1)[0]
        self.assertEqual((ev["item"], ev["index"], ev["refund"]), ("drill", 1, (60, 40, 0, 0)))

        w.advance(until=5)
        self.assertEqual(w.players[1].techs, ["promote"])
        self.assertEqual(_events(w, "researched", item="promote")[0]["tick"], 10)
        audit(w)


class UpgradeImpactAndCivModifierTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = synthetic_rules()

    def test_upgrade_differs_across_existing_queued_and_future_units_without_refund_arbitrage(self):
        w = World(
            Grid.plain(24, 24),
            [Slot(1, stock=BUDGET), Slot(2, stock=BUDGET)],
            rules=self.rules,
            hz=4,
            limit_s=40,
        )
        hall = w.spawn(1, "hall", (3.5, 3.5))
        lab = w.spawn(1, "lab", (8, 4))
        camp_keep = w.spawn(1, "camp", (12.5, 3.5))
        camp_cancel = w.spawn(1, "camp", (17.5, 3.5))

        full_u = w.spawn(1, "foot", (3.5, 8.5), hp=40)
        hurt_u = w.spawn(1, "foot", (4.5, 8.5), hp=20)
        garr_u = w.spawn(1, "foot", (5.5, 4.5), hp=40)
        enemy_u = w.spawn(2, "foot", (18.5, 18.5), hp=40)

        # Board garr_u inside hall, and start promote (5.0s = 20 ticks, cost 120f 80g).
        _issue_ok(
            self,
            w,
            {
                1: [
                    Order(garr_u, "board", target=hall),
                    Order(lab, "research", item="promote"),
                ]
            },
        )
        w.advance(until=3.5)  # tick 14: promote has 6 ticks left; garr_u is inside hall
        self.assertEqual(w.units[garr_u].inside, hall)

        # Queue two foot units (2.5s = 10 ticks, cost 50f 25g each) BEFORE promote completes.
        _issue_ok(
            self,
            w,
            {
                1: [
                    Order(camp_keep, "train", item="foot"),
                    Order(camp_cancel, "train", item="foot"),
                ]
            },
        )
        stock_before_complete = list(w.players[1].stock)
        self.assertEqual(stock_before_complete, [1780, 2000, 1870, 2000])

        w.advance(until=5.0)  # tick 20: promote completes!
        # 1) Existing units upgrade immediately (proportional HP, including garrisoned), no stock change.
        self.assertEqual(w.players[1].stock, stock_before_complete)
        for uid, exp_hp in ((full_u, 60.0), (hurt_u, 30.0), (garr_u, 60.0)):
            u = w.units[uid]
            self.assertEqual(u.kind, "elite")
            self.assertAlmostEqual(u.hp, exp_hp)
            self.assertEqual((w.spec(u).attack, w.spec(u).armor, w.spec(u).speed), (7, 2, 1.2))
        self.assertEqual((w.units[enemy_u].kind, w.units[enemy_u].hp), ("foot", 40))

        # 2) Already-queued units convert item name to elite, but KEEP original spent & remaining ticks (4).
        self.assertEqual(w.units[camp_keep].queue[0].item, "elite")
        self.assertEqual(w.units[camp_keep].queue[0].ticks, 4)
        self.assertEqual(w.units[camp_keep].queue[0].spent, (50, 0, 25, 0))

        # 3) Cancelling camp_cancel after promote refunds ORIGINAL paid (50,0,25,0), NOT elite's (40,0,35,0).
        _issue_ok(self, w, {1: [Order(camp_cancel, "cancel")]})
        self.assertEqual(w.players[1].stock, [1830, 2000, 1895, 2000])
        cancel_ev = _events(w, "cancelled", actor=camp_cancel)[0]
        self.assertEqual((cancel_ev["item"], cancel_ev["refund"]), ("elite", (50, 0, 25, 0)))

        # 4) Future foot rejected; future elite uses NEW cost (40,0,35,0) and NEW 1.5s (6 ticks) clock!
        self.assertEqual(
            w.issue({1: [Order(camp_cancel, "train", item="foot")]})[0][2],
            "unknown_or_outdated_unit",
        )
        _issue_ok(self, w, {1: [Order(camp_cancel, "train", item="elite")]})
        self.assertEqual(w.units[camp_cancel].queue[0].ticks, 6)
        self.assertEqual(w.players[1].stock, [1790, 2000, 1860, 2000])

        w.advance(until=6.5)  # tick 26
        keep_ev = _events(w, "trained", actor=camp_keep)[0]
        future_ev = _events(w, "trained", actor=camp_cancel)[0]
        self.assertEqual((keep_ev["tick"], keep_ev["kind_name"]), (24, "elite"))    # 14 + 10 (old 2.5s)
        self.assertEqual((future_ev["tick"], future_ev["kind_name"]), (26, "elite"))  # 20 + 6 (new 1.5s)
        audit(w)
        self.assertTrue(summarize(w)["reconciliation"]["ok"])

    def test_same_tick_conversion_and_training_insertion_order(self):
        # When a conversion tech and a unit finish on the exact same tick, produce() iterates
        # buildings in insertion order: both end with an elite unit, but trained event kind differs.
        def run_case(lab_first: bool):
            w = World(Grid.plain(20, 20), [Slot(1, stock=BUDGET)], rules=self.rules, hz=2, limit_s=20)
            w.spawn(1, "hall", (3.5, 3.5))
            if lab_first:
                lab = w.spawn(1, "lab", (8, 4))
                camp = w.spawn(1, "camp", (12.5, 3.5))
            else:
                camp = w.spawn(1, "camp", (12.5, 3.5))
                lab = w.spawn(1, "lab", (8, 4))
            _issue_ok(self, w, {1: [Order(lab, "research", item="promote")]})  # finishes at t=5.0s (tick 10)
            w.advance(until=2.5)
            _issue_ok(self, w, {1: [Order(camp, "train", item="foot")]})  # finishes at t=5.0s (tick 10)
            w.advance(until=5.0)
            audit(w)
            self.assertTrue(summarize(w)["reconciliation"]["ok"])
            ev = _events(w, "trained", actor=camp)[0]
            return ev["tick"], ev["kind_name"], w.units[ev["target"]].kind, dict(w.produced)

        self.assertEqual(run_case(True), (10, "elite", "elite", {(1, "elite"): 1}))
        self.assertEqual(run_case(False), (10, "foot", "elite", {(1, "foot"): 1}))

    def test_civilization_unit_cost_and_research_time_with_chained_tech_rounding(self):
        # scholars: foot cost (50*0.8=40, 0, floor(25*0.9+0.5)=23, 0), foot 2.0s;
        # drill: 3.0*0.7=2.1s, then foot food floor(40*0.9+0.5)=36, foot seconds 2.0*0.8=1.6s.
        w = World(
            Grid.plain(24, 24),
            [Slot(1, stock=BUDGET, civ="scholars"), Slot(2, stock=BUDGET, civ="")],
            rules=self.rules,
            hz=5,
            limit_s=30,
        )
        w.spawn(1, "hall", (3.5, 3.5))
        c1 = w.spawn(1, "camp", (8.5, 3.5))
        l1 = w.spawn(1, "lab", (13, 4))

        w.spawn(2, "hall", (3.5, 17.5))
        c2 = w.spawn(2, "camp", (8.5, 17.5))
        l2 = w.spawn(2, "lab", (13, 18))

        self.assertEqual(w.players[1].types["foot"].cost, (40, 0, 23, 0))
        self.assertEqual(w.players[2].types["foot"].cost, (50, 0, 25, 0))
        self.assertAlmostEqual(w.players[1].definitions["drill"].seconds, 2.1)
        self.assertAlmostEqual(w.players[2].definitions["drill"].seconds, 3.0)

        _issue_ok(
            self,
            w,
            {
                1: [Order(c1, "train", item="foot"), Order(l1, "research", item="drill")],
                2: [Order(c2, "train", item="foot"), Order(l2, "research", item="drill")],
            },
        )
        # At hz=5: drill takes ceil(2.1*5)=11 ticks (2.2s) for scholars vs 15 ticks (3.0s) for neutral.
        # Pre-drill foot takes 10 ticks (2.0s) for scholars vs ceil(2.5*5)=13 ticks (2.6s) for neutral.
        w.advance(until=3.0)  # tick 15
        self.assertEqual(_events(w, "trained", actor=c1)[0]["tick"], 10)
        self.assertEqual(_events(w, "trained", actor=c2)[0]["tick"], 13)
        self.assertEqual(_events(w, "researched", owner=1, item="drill")[0]["tick"], 11)
        self.assertEqual(_events(w, "researched", owner=2, item="drill")[0]["tick"], 15)

        # Post-drill costs & durations: scholars foot=(36,0,23,0), 1.6s=8t; neutral=(45,0,25,0), 2.0s=10t.
        self.assertEqual(w.players[1].types["foot"].cost, (36, 0, 23, 0))
        self.assertEqual(w.players[2].types["foot"].cost, (45, 0, 25, 0))
        _issue_ok(
            self,
            w,
            {1: [Order(c1, "train", item="foot")], 2: [Order(c2, "train", item="foot")]},
        )
        w.advance(until=5.0)  # tick 25
        self.assertEqual([e["tick"] for e in _events(w, "trained", actor=c1)], [10, 23])  # 15 + 8
        self.assertEqual([e["tick"] for e in _events(w, "trained", actor=c2)], [13, 25])  # 15 + 10
        self.assertEqual(w.players[1].stock, [2000 - 40 - 60 - 36, 2000 - 40, 2000 - 23 - 23, 2000])
        self.assertEqual(w.players[2].stock, [2000 - 50 - 60 - 45, 2000 - 40, 2000 - 25 - 25, 2000])
        audit(w)
        self.assertTrue(summarize(w)["reconciliation"]["ok"])

    def test_age_research_prerequisites_clock_and_unlock_boundary(self):
        w = World(Grid.plain(20, 20), [Slot(1, stock=BUDGET, age=1)], rules=self.rules, hz=2, limit_s=20)
        hall = w.spawn(1, "hall", (3.5, 3.5))
        self.assertEqual(w.issue({1: [Order(hall, "research", item="era_two")]})[0][2], "locked")
        lab = w.spawn(1, "lab", (9, 4))
        self.assertEqual(w.issue({1: [Order(lab, "research", item="plate")]})[0][2], "locked")

        _issue_ok(self, w, {1: [Order(hall, "research", item="era_two")]})  # 4.0s = 8 ticks, 200f
        w.advance(until=3.5)
        self.assertEqual(w.players[1].age, 1)
        self.assertEqual(w.issue({1: [Order(lab, "research", item="plate")]})[0][2], "locked")

        w.advance(until=4.0)
        self.assertEqual(w.players[1].age, 2)
        self.assertEqual(w.ages[1], {1: 0, 2: 8})
        self.assertEqual(_events(w, "researched", item="era_two")[0]["age"], 2)
        self.assertEqual(
            w.issue({1: [Order(hall, "research", item="era_two")]})[0][2],
            "unknown_or_outdated_tech",
        )
        _issue_ok(self, w, {1: [Order(lab, "research", item="plate")]})  # 2.5s = 5 ticks, 80f 20g
        w.advance(until=6.5)
        self.assertEqual(_events(w, "researched", item="plate")[0]["tick"], 13)
        self.assertEqual(w.players[1].stock, [1720, 2000, 1980, 2000])
        audit(w)
        self.assertTrue(summarize(w)["reconciliation"]["ok"])


class PublicReferenceProfileTests(unittest.TestCase):
    def test_reference_crossbows_queued_35s_vs_future_27s_and_existing_stats(self):
        rules = Rules.load(REFERENCE_RULES)
        w = World(Grid.plain(24, 24), [Slot(1, stock=BUDGET, age=3)], rules=rules, hz=4, limit_s=100)
        w.spawn(1, "house", (2, 2))
        r1 = w.spawn(1, "range", (6.5, 6.5))
        r2 = w.spawn(1, "range", (12.5, 6.5))
        existing_full = w.spawn(1, "archer", (3.5, 11.5), hp=30)
        existing_hurt = w.spawn(1, "archer", (4.5, 11.5), hp=15)

        # Queue crossbows (35s = 140t) on r1, and an archer (35s = 140t) on r2 at t=10s.
        _issue_ok(self, w, {1: [Order(r1, "research", item="crossbows")]})
        w.advance(until=10)
        _issue_ok(self, w, {1: [Order(r2, "train", item="archer")]})

        w.advance(until=35)  # crossbows finishes at tick 140
        self.assertEqual(w.units[existing_full].kind, "crossbowman")
        self.assertAlmostEqual(w.units[existing_full].hp, 35.0)
        self.assertAlmostEqual(w.units[existing_hurt].hp, 17.5)
        self.assertEqual((w.spec(w.units[existing_full]).attack, w.spec(w.units[existing_full]).reach), (5, 5))

        # Already-queued archer on r2 keeps its 35s clock (25s elapsed, 10s = 40 ticks left -> finishes at t=45s).
        self.assertEqual((w.units[r2].queue[0].item, w.units[r2].queue[0].ticks), ("crossbowman", 40))

        # Future crossbowman on r1 uses the 27s (108 ticks) clock -> finishes at t=62s.
        _issue_ok(self, w, {1: [Order(r1, "train", item="crossbowman")]})
        self.assertEqual(w.units[r1].queue[0].ticks, 108)

        w.advance(until=62)
        self.assertEqual(_events(w, "trained", actor=r2)[0]["tick"], 180)  # t = 45.0s
        self.assertEqual(_events(w, "trained", actor=r1)[0]["tick"], 248)  # t = 62.0s
        self.assertEqual(w.players[1].stock, [2000 - 175, 2000 - 50, 2000 - 100 - 90, 2000])
        audit(w)
        self.assertTrue(summarize(w)["reconciliation"]["ok"])

    def test_standard_agrarian_and_cavalry_cost_and_clock_scope(self):
        rules = Rules.load(STANDARD_RULES)

        # 1) agrarian: wheelbarrow 75s -> 60s; farm wood 60 -> 48; mill wood 100 -> 80.
        #    cavalry: knight gold 75 -> 68 (67.5 half-up), knight train time stays 30s;
        #             stable construction time scales 50s -> 42.5s (43t@1hz, 85t@2hz, 170t@4hz).
        w = World(
            Grid.plain(28, 28),
            [
                Slot(1, stock=BUDGET, age=3, civ="agrarian"),
                Slot(2, stock=BUDGET, age=3, civ="cavalry"),
                Slot(3, stock=BUDGET, age=3, civ=""),
            ],
            rules=rules,
            hz=4,
            limit_s=120,
        )
        tc1 = w.spawn(1, "town_center", (5, 5))
        mill1 = w.spawn(1, "mill", (10, 5))
        old_farm = w.spawn(1, "farm", (13, 5))

        w.spawn(2, "town_center", (5, 13))
        st2 = w.spawn(2, "stable", (10.5, 13.5))

        tc3 = w.spawn(3, "town_center", (5, 21))
        st3 = w.spawn(3, "stable", (10.5, 21.5))

        _issue_ok(
            self,
            w,
            {
                1: [
                    Order(tc1, "research", item="wheelbarrow"),
                    Order(mill1, "research", item="horse_collar"),
                ],
                2: [Order(st2, "train", item="knight")],
                3: [
                    Order(tc3, "research", item="wheelbarrow"),
                    Order(st3, "train", item="knight"),
                ],
            },
        )
        self.assertEqual(w.players[1].stock, [1750, 1875, 2000, 2000])
        self.assertEqual(w.players[2].stock, [1940, 2000, 1932, 2000])
        self.assertEqual(w.players[3].stock, [1765, 1950, 1925, 2000])

        w.advance(until=75)
        self.assertEqual(_events(w, "researched", owner=1, item="wheelbarrow")[0]["tick"], 240)  # 60s
        self.assertEqual(_events(w, "researched", owner=3, item="wheelbarrow")[0]["tick"], 300)  # 75s
        self.assertEqual(_events(w, "trained", owner=2, kind_name="knight")[0]["tick"], 120)    # 30s
        self.assertEqual(_events(w, "trained", owner=3, kind_name="knight")[0]["tick"], 120)    # 30s

        # horse_collar upgraded future farms (250 food) without altering existing farm (175 food).
        new_farm = w.spawn(1, "farm", (16, 5))
        self.assertEqual(w.nodes[w.units[old_farm].resource_id].amount, 175)
        self.assertEqual(w.nodes[w.units[new_farm].resource_id].amount, 250)
        audit(w)
        self.assertTrue(summarize(w)["reconciliation"]["ok"])

        # Verify cavalry stable construction time 50 * 0.85 = 42.5s across hz=1, 2, 4.
        for hz, expected_build_ticks in ((1, 43), (2, 85), (4, 170)):
            with self.subTest(cavalry_stable_hz=hz):
                wb = World(
                    Grid.plain(20, 20),
                    [Slot(1, stock=BUDGET, age=2, civ="cavalry")],
                    rules=rules,
                    hz=hz,
                    limit_s=100,
                )
                wb.spawn(1, "barracks", (4.5, 4.5))
                v = wb.spawn(1, "villager", (9.5, 6.5))
                _issue_ok(self, wb, {1: [Order(v, "build", point=(11.5, 6.5), item="stable")]})
                site = max(wb.units)
                self.assertEqual(wb.units[site].builders_needed, expected_build_ticks)
                audit(wb)


if __name__ == "__main__":
    unittest.main()
