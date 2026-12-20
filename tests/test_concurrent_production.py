"""Concurrent production, rally point, garrison, and pop-cap consistency tests."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from sim import Order, Rules, Slot, World
from sim.accounting import summarize
from sim.economy import audit
from sim.map import Grid
from sim.session import Session


def _own_by_id(view):
    return {u.id: u for u in view.own}


def _own_kind(view, kind):
    return [u for u in view.own if u.kind == kind]


def _referee_audit(test_case: unittest.TestCase, world: World) -> dict:
    """Run referee-only double-entry and event-reconciliation audits."""
    audit(world)
    report = summarize(world)
    test_case.assertTrue(report["reconciliation"]["ok"], report["reconciliation"])
    return report


class ConcurrentProductionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = Rules.load()

    def test_parallel_barracks_cancel_one_rally_reset_and_garrison_consistency(self):
        """Two identical barracks train the same unit; cancelling one leaves the
        other's completion tick, resources, reserved pop, rally, and TC garrison intact."""
        grid = Grid.plain(26, 18)
        slots = [
            Slot(3, stock=(600, 300, 300, 0), age=2),
            Slot(9, stock=(200, 200, 200, 0), age=2),
        ]

        def make_world():
            w = World(grid, slots, rules=self.rules, systems={"construction": {}}, limit_s=240)
            tc = w.spawn(3, "town_center", (4.0, 4.0))
            b1 = w.spawn(3, "barracks", (5.5, 10.5))
            b2 = w.spawn(3, "barracks", (11.5, 10.5))
            v1 = w.spawn(3, "villager", (6.5, 4.5))
            w.spawn(9, "house", (23.0, 14.0))
            return w, tc, b1, b2, v1

        w, tc, b1, b2, v1 = make_world()
        base, _, _, base_b2, _ = make_world()

        # Tick 0: set initial rallies on both barracks and TC while v1 boards TC.
        receipts = w.issue({3: [
            Order(b1, "rally", point=(18.5, 6.5)),
            Order(b2, "rally", point=(18.5, 12.5)),
            Order(tc, "rally", point=(14.5, 4.5)),
            Order(v1, "board", tc),
        ]})
        self.assertEqual(receipts, ((3, b1, ""), (3, b2, ""), (3, tc, ""), (3, v1, "")))
        w.step()
        base.step()

        v3 = w.observe(3)
        self.assertEqual(_own_by_id(v3)[v1].inside, tc)
        self.assertEqual(_own_by_id(v3)[tc].capacity_used, 1)

        # Tick 1: both barracks train militia while TC trains a villager (1 pop + 3 reserved = 4 <= 5).
        train_start = w.tick
        receipts = w.issue({3: [
            Order(b1, "train", item="militia"),
            Order(b2, "train", item="militia"),
            Order(tc, "train", item="villager"),
        ]})
        self.assertEqual(receipts, ((3, b1, ""), (3, b2, ""), (3, tc, "")))
        self.assertEqual(base.issue({3: [
            Order(base_b2, "rally", point=(21.5, 13.5)),
            Order(base_b2, "train", item="militia"),
        ]}), ((3, base_b2, "conflict"), (3, base_b2, "conflict")))
        # Baseline sets rally and trains on clean sequential calls (same tick).
        self.assertEqual(base.issue({3: [Order(base_b2, "rally", point=(21.5, 13.5))]}), ((3, base_b2, ""),))
        self.assertEqual(base.issue({3: [Order(base_b2, "train", item="militia")]}), ((3, base_b2, ""),))

        v3 = w.observe(3)
        # Paid once each: 2*militia (120f, 40g) + 1*villager (50f) = (170f, 0w, 40g, 0s).
        self.assertEqual(v3.stock, (430, 300, 260, 0))
        self.assertEqual(v3.pop, 1)
        self.assertEqual(_own_by_id(v3)[b1].queue, ("militia",))
        self.assertEqual(_own_by_id(v3)[b2].queue, ("militia",))
        self.assertEqual(_own_by_id(v3)[tc].queue, ("villager",))
        self.assertEqual(_referee_audit(self, w)["players"]["3"]["population"]["reserved"], 3)

        # Advance 20 ticks, then submit a mixed batch across independent actors:
        # b1 cancels once; b2 resets rally; garrisoned v1 gets an illegal move;
        # tc gets conflicting unload + rally orders.
        for _ in range(20):
            w.step()
            base.step()

        mixed = w.issue({3: [
            Order(b1, "cancel"),
            Order(b2, "rally", point=(21.5, 13.5)),
            Order(v1, "move", point=(10.5, 4.5)),
            Order(tc, "unload"),
            Order(tc, "rally", point=(16.5, 4.5)),
        ]})
        self.assertEqual(mixed, (
            (3, b1, ""),
            (3, b2, ""),
            (3, v1, "unavailable"),
            (3, tc, "conflict"),
            (3, tc, "conflict"),
        ))
        # b1 refunded exactly once (60f, 20g); TC still garrisoned; b2 untouched.
        stock_after_cancel = w.observe(3).stock
        self.assertEqual(stock_after_cancel, (490, 300, 280, 0))
        self.assertEqual(_own_by_id(w.observe(3))[b1].queue, ())
        self.assertEqual(_own_by_id(w.observe(3))[b2].queue, ("militia",))
        self.assertEqual(_own_by_id(w.observe(3))[tc].capacity_used, 1)
        self.assertEqual(_referee_audit(self, w)["players"]["3"]["population"]["reserved"], 2)

        # Second cancel on b1 must be rejected with no second refund.
        self.assertEqual(w.issue({3: [Order(b1, "cancel")]}), ((3, b1, "empty"),))
        self.assertEqual(w.observe(3).stock, stock_after_cancel)

        # Track exact militia completion tick against the baseline world.
        militia_tick_w = None
        militia_tick_base = None
        expected_militia_tick = train_start + w.ticks(21)
        expected_villager_tick = train_start + w.ticks(25)
        while w.tick < expected_villager_tick - 1:
            w.step()
            base.step()
            if militia_tick_w is None and _own_kind(w.observe(3), "militia"):
                militia_tick_w = w.tick
            if militia_tick_base is None and _own_kind(base.observe(3), "militia"):
                militia_tick_base = base.tick

        self.assertEqual(militia_tick_w, expected_militia_tick)
        self.assertEqual(militia_tick_w, militia_tick_base)
        first_militia = _own_kind(w.observe(3), "militia")[0]
        self.assertEqual(first_militia.order, Order(first_militia.id, "move", point=(21.5, 13.5)))

        # Reset b2 rally again after militia #1 already spawned: militia #1 keeps its order.
        self.assertEqual(w.issue({3: [Order(b2, "rally", point=(16.5, 15.5))]}), ((3, b2, ""),))
        self.assertEqual(_own_by_id(w.observe(3))[first_militia.id].order,
                         Order(first_militia.id, "move", point=(21.5, 13.5)))

        # Unload v1 on the exact completion tick of TC's queued villager.
        self.assertEqual(w.issue({3: [Order(tc, "unload")]}), ((3, tc, ""),))
        w.step()
        self.assertEqual(w.tick, expected_villager_tick)

        v3 = w.observe(3)
        own = _own_by_id(v3)
        self.assertEqual(own[tc].capacity_used, 0)
        self.assertEqual(own[tc].queue, ())
        self.assertEqual(own[v1].inside, 0)
        self.assertEqual(own[v1].order.verb, "idle")
        trained_villager = next(u for u in _own_kind(v3, "villager") if u.id != v1)
        self.assertEqual(trained_villager.order, Order(trained_villager.id, "move", point=(14.5, 4.5)))
        self.assertNotEqual(
            (int(own[v1].pos[0]), int(own[v1].pos[1])),
            (int(trained_villager.pos[0]), int(trained_villager.pos[1])),
        )
        self.assertEqual(v3.pop, 3)

        acc = _referee_audit(self, w)
        p3 = acc["players"]["3"]
        self.assertEqual(p3["population"]["reserved"], 0)
        self.assertEqual(p3["economy"]["spent"]["total"], 210)
        self.assertEqual(p3["economy"]["refund"]["total"], 80)
        self.assertEqual(p3["economy"]["net_spent"]["total"], 130)

    def test_house_destroyed_pop_cap_stall_and_recovery_with_dock_ship(self):
        """Destroying a house via combat stalls queued barracks and dock production
        at the reduced pop cap; rebuilding restores housing and spawns both on the exact tick."""
        grid = Grid.plain(28, 22, water_y=14)
        slots = [
            Slot(2, team=1, stock=(900, 900, 600, 0), age=2),
            Slot(7, team=1, stock=(200, 200, 100, 0), age=2),
            Slot(13, stock=(200, 200, 100, 0), age=2),
        ]
        w = World(grid, slots, rules=self.rules, systems={"construction": {}}, limit_s=360)
        w.spawn(2, "town_center", (4.0, 4.0))
        w.spawn(2, "house", (14.0, 4.0), hp=15)
        barracks = w.spawn(2, "barracks", (4.5, 10.5))
        dock = w.spawn(2, "dock", (4.5, 15.5))
        builder = w.spawn(2, "villager", (8.5, 8.5))
        for i in range(4):
            w.spawn(2, "militia", (1.5 + i, 12.5))
        w.spawn(7, "house", (24.0, 11.0))
        e1 = w.spawn(13, "knight", (16.0, 4.0))
        e2 = w.spawn(13, "knight", (16.0, 5.0))

        # Seat 2 starts at pop=5, limit=10. Queue 3 militia + 2 galley (reserved=5, pop+reserved=10).
        v2 = w.observe(2)
        self.assertEqual((v2.pop, v2.limit), (5, 10))
        for _ in range(2):
            self.assertEqual(
                w.issue({2: [Order(barracks, "train", item="militia"), Order(dock, "train", item="galley")]}),
                ((2, barracks, ""), (2, dock, "")),
            )
        self.assertEqual(w.issue({2: [Order(barracks, "train", item="militia")]}), ((2, barracks, ""),))

        # Pending population fills the cap even though live pop is still 5 < 10.
        stock_full = w.observe(2).stock
        self.assertEqual(
            w.issue({2: [Order(barracks, "train", item="militia"), Order(dock, "train", item="galley")]}),
            ((2, barracks, "population"), (2, dock, "population")),
        )
        self.assertEqual(w.observe(2).stock, stock_full)
        self.assertEqual(_referee_audit(self, w)["players"]["2"]["population"]["reserved"], 5)

        # Enemy seat 13 attacks and destroys seat 2's house using its visible contact handle.
        house_contact = next(c.id for c in w.observe(13).visible if c.kind == "house")
        self.assertEqual(
            w.issue({13: [Order(e1, "attack", house_contact), Order(e2, "attack", house_contact)]}),
            ((13, e1, ""), (13, e2, "")),
        )
        for _ in range(20):
            w.step()
            if w.observe(2).limit == 5:
                break
        self.assertEqual(w.observe(2).limit, 5)
        # Withdraw raiders so seat 2 can rebuild undisturbed.
        w.issue({13: [Order(e1, "move", point=(26.5, 2.5)), Order(e2, "move", point=(26.5, 4.5))]})

        # Advance past both training times (militia=21s=84t, galley=45s=180t): both must stay stalled.
        for _ in range(190):
            w.step()
        v2 = w.observe(2)
        self.assertEqual((v2.pop, v2.limit), (5, 5))
        self.assertEqual(_own_by_id(v2)[barracks].queue, ("militia", "militia", "militia"))
        self.assertEqual(_own_by_id(v2)[dock].queue, ("galley", "galley"))
        self.assertEqual(w.issue({2: [Order(dock, "train", item="fishing_ship")]}), ((2, dock, "population"),))
        self.assertEqual(w.observe(2).stock, stock_full)

        # While stalled, cancel 1 militia (refunded once) and set updated rally points on both producers.
        self.assertEqual(
            w.issue({2: [
                Order(barracks, "cancel"),
                Order(dock, "rally", point=(20.5, 18.5)),
            ]}),
            ((2, barracks, ""), (2, dock, "")),
        )
        self.assertEqual(w.issue({2: [Order(barracks, "rally", point=(14.5, 11.5))]}), ((2, barracks, ""),))
        self.assertEqual(w.observe(2).stock, (stock_full[0] + 60, stock_full[1], stock_full[2] + 20, 0))
        self.assertEqual(_referee_audit(self, w)["players"]["2"]["population"]["reserved"], 4)

        # Builder places and constructs a replacement house.
        self.assertEqual(w.issue({2: [Order(builder, "build", point=(11.0, 8.0), item="house")]}), ((2, builder, ""),))
        w.step()
        # Unfinished foundation grants zero housing and must not release stalled queues.
        v2 = w.observe(2)
        self.assertTrue(any(u.kind == "house" and not u.finished for u in v2.own))
        self.assertEqual((v2.pop, v2.limit), (5, 5))

        house_done_tick = None
        first_release_tick = None
        for _ in range(140):
            w.step()
            v2 = w.observe(2)
            if house_done_tick is None and v2.limit == 10:
                house_done_tick = w.tick
            if first_release_tick is None and v2.pop == 7:
                first_release_tick = w.tick
                break

        self.assertIsNotNone(house_done_tick)
        self.assertEqual(first_release_tick, house_done_tick)
        v2 = w.observe(2)
        galleys = _own_kind(v2, "galley")
        self.assertEqual(len(galleys), 1)
        self.assertEqual(galleys[0].order, Order(galleys[0].id, "move", point=(20.5, 18.5)))
        rallied_militia = [u for u in _own_kind(v2, "militia")
                           if u.order == Order(u.id, "move", point=(14.5, 11.5))]
        self.assertEqual(len(rallied_militia), 1)

        # Remaining queued jobs (1 militia, 1 galley) must complete in exact training durations.
        second_militia_tick = None
        second_galley_tick = None
        for _ in range(w.ticks(45) + 5):
            w.step()
            v2 = w.observe(2)
            if second_militia_tick is None and len(_own_kind(v2, "militia")) == 6:
                second_militia_tick = w.tick
            if second_galley_tick is None and len(_own_kind(v2, "galley")) == 2:
                second_galley_tick = w.tick
        self.assertEqual(second_militia_tick, house_done_tick + w.ticks(21))
        self.assertEqual(second_galley_tick, house_done_tick + w.ticks(45))

        acc = _referee_audit(self, w)
        p2 = acc["players"]["2"]
        self.assertEqual(p2["population"]["current"], 9)
        self.assertEqual(p2["population"]["reserved"], 0)
        self.assertEqual(p2["economy"]["refund"], {"food": 60, "wood": 0, "gold": 20, "stone": 0, "total": 80})

    def test_dock_spawn_blocked_recovery_and_destruction_unit_fates(self):
        """A dock whose spawn tiles are occupied holds its finished ship until a blocker
        boards the dock; destroying the dock later interrupts queued work without refund,
        preserves finished outside ships, and ejects garrisoned ships alive."""
        rows = []
        for y in range(11):
            if y in (1, 2, 3, 4):
                rows.append("." * 20)
            elif y == 6:
                rows.append("#~~~" + "~" * 16)
            elif y in (5, 7):
                rows.append("#~~~" + "#" * 16)
            else:
                rows.append("#" * 20)
        grid = Grid(rows)
        slots = [
            Slot(4, stock=(400, 800, 400, 0), age=2),
            Slot(11, stock=(200, 200, 200, 0), age=2),
        ]
        w = World(grid, slots, rules=self.rules, systems={"construction": {}}, limit_s=360)
        w.spawn(4, "house", (16.0, 2.0))
        w.spawn(4, "house", (18.0, 2.0))
        dock = w.spawn(4, "dock", (2.5, 6.5), hp=30)
        # Only water tiles (4,6), (5,6), (6,6) lie within dock spawn radius 2.5 + 1.5 = 4.0.
        b1 = w.spawn(4, "fishing_ship", (4.5, 6.5))
        b2 = w.spawn(4, "fishing_ship", (5.5, 6.5))
        b3 = w.spawn(4, "fishing_ship", (6.5, 6.5))
        raider1 = w.spawn(11, "knight", (10.5, 2.5))
        raider2 = w.spawn(11, "knight", (11.5, 2.5))

        self.assertEqual(w.issue({4: [Order(dock, "rally", point=(14.5, 6.5))]}), ((4, dock, ""),))
        self.assertEqual(w.issue({4: [Order(dock, "train", item="galley")]}), ((4, dock, ""),))
        stock_after_q1 = w.observe(4).stock

        # Advance past 45s (180 ticks) + 12 extra ticks while all 3 spawn tiles stay occupied.
        for _ in range(192):
            w.step()
        v4 = w.observe(4)
        self.assertEqual(_own_kind(v4, "galley"), [])
        self.assertEqual(_own_by_id(v4)[dock].queue, ("galley",))
        self.assertEqual(v4.stock, stock_after_q1)
        self.assertEqual(_referee_audit(self, w)["players"]["4"]["population"]["reserved"], 1)

        # Free tile (4,6) by boarding b1 into the dock while simultaneously resetting dock rally.
        self.assertEqual(
            w.issue({4: [Order(b1, "board", dock), Order(dock, "rally", point=(17.5, 6.5))]}),
            ((4, b1, ""), (4, dock, "")),
        )
        w.step()
        v4 = w.observe(4)
        own = _own_by_id(v4)
        self.assertEqual(own[b1].inside, dock)
        self.assertEqual(own[dock].capacity_used, 1)
        self.assertEqual(own[dock].queue, ())
        galleys = _own_kind(v4, "galley")
        self.assertEqual(len(galleys), 1)
        galley1 = galleys[0]
        self.assertEqual(galley1.order, Order(galley1.id, "move", point=(17.5, 6.5)))

        # Move blockers 2 & 3 east so galley1 sails clear, then queue an unfinished galley #2.
        self.assertEqual(
            w.issue({4: [
                Order(b2, "move", point=(12.5, 6.5)),
                Order(b3, "move", point=(14.5, 6.5)),
                Order(b1, "move", point=(8.5, 6.5)),  # garrisoned -> rejected
            ]}),
            ((4, b2, ""), (4, b3, ""), (4, b1, "unavailable")),
        )
        for _ in range(30):
            w.step()

        stock_before_q2 = w.observe(4).stock
        self.assertEqual(w.issue({4: [Order(dock, "train", item="galley")]}), ((4, dock, ""),))
        stock_after_q2 = w.observe(4).stock
        self.assertEqual(stock_after_q2, (stock_before_q2[0], stock_before_q2[1] - 90, stock_before_q2[2] - 30, 0))
        self.assertEqual(_referee_audit(self, w)["players"]["4"]["population"]["reserved"], 1)

        # Enemy knights move to the north shore and destroy the dock in real combat.
        w.issue({11: [Order(raider1, "move", point=(2.5, 4.5)), Order(raider2, "move", point=(3.5, 4.5))]})
        dock_dead_tick = None
        for _ in range(80):
            w.step()
            contacts = [c for c in w.observe(11).visible if c.kind == "dock"]
            if contacts:
                h = contacts[0].id
                w.issue({11: [Order(raider1, "attack", h), Order(raider2, "attack", h)]})
            if dock not in _own_by_id(w.observe(4)):
                dock_dead_tick = w.tick
                break
        self.assertIsNotNone(dock_dead_tick)

        # Step further to confirm unfinished galley #2 never spawns and galley1 keeps moving.
        for _ in range(25):
            w.step()
        v4 = w.observe(4)
        own = _own_by_id(v4)
        self.assertNotIn(dock, own)
        # Finished outside ship survives and keeps progressing to its rally point.
        self.assertIn(galley1.id, own)
        self.assertGreater(own[galley1.id].pos[0], 10.0)
        # Finished garrisoned ship was ejected alive onto freed water.
        self.assertIn(b1, own)
        self.assertEqual(own[b1].inside, 0)
        self.assertTrue(grid.allows(own[b1].pos, "water"))
        # Unfinished queued galley never spawned and its paid cost was NOT refunded.
        self.assertEqual(len(_own_kind(v4, "galley")), 1)
        self.assertEqual(v4.stock, stock_after_q2)
        self.assertEqual(w.issue({4: [Order(dock, "train", item="galley")]}), ((4, dock, "unavailable"),))

        acc = _referee_audit(self, w)
        p4 = acc["players"]["4"]
        self.assertEqual(p4["population"]["reserved"], 0)
        self.assertEqual(p4["economy"]["interrupted"], {"food": 0, "wood": 90, "gold": 30, "stone": 0, "total": 120})
        self.assertEqual(p4["economy"]["refund"]["total"], 0)

    def test_session_save_load_continuation_concurrent_production_rally_garrison(self):
        """Saving a Session mid-production with active queues, reset rallies, and garrisoned
        units reproduces identical receipts, public views, referee reports, and events."""
        scenario = {
            "schema": "sim.scenario.v1",
            "map": {"width": 24, "height": 18, "water_y": 11},
            "limit_s": 200,
            "seed": 41,
            "slots": [
                {"id": 5, "stock": [600, 600, 400, 0], "age": 2},
                {"id": 12, "stock": [300, 300, 200, 0], "age": 2},
            ],
            "systems": {"construction": {}},
            "units": [
                {"label": "tc", "owner": 5, "kind": "town_center", "pos": [4.0, 4.0]},
                {"label": "h1", "owner": 5, "kind": "house", "pos": [9.0, 3.0]},
                {"label": "b1", "owner": 5, "kind": "barracks", "pos": [4.5, 8.5]},
                {"label": "b2", "owner": 5, "kind": "barracks", "pos": [9.5, 8.5]},
                {"label": "dk", "owner": 5, "kind": "dock", "pos": [4.5, 13.5]},
                {"label": "v1", "owner": 5, "kind": "villager", "pos": [6.5, 4.5]},
                {"label": "e_h", "owner": 12, "kind": "house", "pos": [21.0, 3.0]},
            ],
        }
        s = Session.scenario(scenario, manual=[5, 12], interval=1)
        v5 = s.observe(5)
        tc_id = next(u.id for u in v5.own if u.kind == "town_center")
        b1_id, b2_id = sorted(u.id for u in v5.own if u.kind == "barracks")
        dk_id = next(u.id for u in v5.own if u.kind == "dock")
        v1_id = next(u.id for u in v5.own if u.kind == "villager")

        # Turn 1: set initial rallies + board v1 into TC.
        s.step({5: [
            Order(b1_id, "rally", point=(16.5, 6.5)),
            Order(b2_id, "rally", point=(16.5, 9.5)),
            Order(dk_id, "rally", point=(18.5, 14.5)),
            Order(v1_id, "board", tc_id),
        ], 12: []})
        self.assertTrue(all(r.accepted for r in s.receipts(5)))
        self.assertEqual(_own_by_id(s.observe(5))[v1_id].inside, tc_id)

        # Turn 2: parallel training across both barracks, dock, and TC.
        s.step({5: [
            Order(b1_id, "train", item="militia"),
            Order(b2_id, "train", item="militia"),
            Order(dk_id, "train", item="galley"),
            Order(tc_id, "train", item="villager"),
        ], 12: []})
        self.assertTrue(all(r.accepted for r in s.receipts(5)))

        # Advance mid-training, then cancel b1, reset b2 & dock rallies, and test TC conflict.
        s.step({5: [], 12: []}, ticks=20)
        s.step({5: [
            Order(b1_id, "cancel"),
            Order(b2_id, "rally", point=(20.5, 8.5)),
            Order(dk_id, "rally", point=(20.5, 15.5)),
            Order(tc_id, "unload"),
            Order(tc_id, "rally", point=(14.5, 4.5)),
        ], 12: []})
        self.assertEqual(
            [(r.actor, r.verb, r.accepted, r.reason) for r in s.receipts(5)],
            [
                (b1_id, "cancel", True, ""),
                (b2_id, "rally", True, ""),
                (dk_id, "rally", True, ""),
                (tc_id, "unload", False, "conflict"),
                (tc_id, "rally", False, "conflict"),
            ],
        )

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "concurrent_production.json"
            saved_sha = s.save(path)
            self.assertEqual(Session.verify(path, expected=saved_sha), s.turn)
            loaded = Session.load(path, expected=saved_sha)
            self.assertEqual(loaded.checksum, saved_sha)
            self.assertEqual(loaded.observe(5), s.observe(5))
            self.assertEqual(loaded.observe(12), s.observe(12))

            # Continue both live and reloaded sessions with identical orders through completion.
            continuation = [
                ({5: [Order(tc_id, "unload")], 12: []}, 4),
                ({5: [Order(b1_id, "cancel")], 12: []}, 80),
                ({5: [], 12: []}, 140),
            ]
            step_receipts = []
            for batch, ticks in continuation:
                s.step(batch, ticks=ticks)
                loaded.step(batch, ticks=ticks)
                self.assertEqual(loaded.receipts(5), s.receipts(5))
                self.assertEqual(loaded.receipts(12), s.receipts(12))
                step_receipts.append(loaded.receipts(5))

            self.assertEqual([(r.actor, r.verb, r.accepted, r.reason) for r in step_receipts[0]],
                             [(tc_id, "unload", True, "")])
            self.assertEqual([(r.actor, r.verb, r.accepted, r.reason) for r in step_receipts[1]],
                             [(b1_id, "cancel", False, "empty")])

            self.assertEqual(loaded.checksum, s.checksum)
            self.assertEqual(loaded.observe(5), s.observe(5))
            self.assertEqual(loaded.observe(12), s.observe(12))
            self.assertEqual(loaded.referee_report(), s.referee_report())
            self.assertEqual(loaded.referee_events(), s.referee_events())

            final_v5 = loaded.observe(5)
            militias = _own_kind(final_v5, "militia")
            galleys = _own_kind(final_v5, "galley")
            self.assertEqual(len(militias), 1)
            self.assertEqual(len(galleys), 1)
            self.assertEqual(len(_own_kind(final_v5, "villager")), 2)
            self.assertEqual(_own_by_id(final_v5)[v1_id].inside, 0)
            # Both newly trained units arrived at their reset rally points.
            self.assertAlmostEqual(militias[0].pos[0], 20.5, places=1)
            self.assertAlmostEqual(militias[0].pos[1], 8.5, places=1)
            self.assertAlmostEqual(galleys[0].pos[0], 20.5, places=1)
            self.assertAlmostEqual(galleys[0].pos[1], 15.5, places=1)
            p5_report = loaded.referee_report()["players"]["5"]
            self.assertEqual(p5_report["produced"], {"militia": 1, "villager": 1, "galley": 1})
            self.assertEqual(p5_report["totals"]["refund"], (60, 0, 20, 0))
            self.assertEqual(p5_report["totals"]["spent"], (170, 90, 70, 0))
            self.assertEqual(p5_report["stock"], (490, 510, 350, 0))


if __name__ == "__main__":
    unittest.main()
