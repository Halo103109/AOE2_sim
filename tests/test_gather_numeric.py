"""Hand-calculable numeric checks for gather rates, carry capacity and drop-off on real World."""
from __future__ import annotations

from fractions import Fraction
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.economy import audit
from sim.harvest import MICRO
from sim.rules import RESOURCES


def _custom_rules(*, rates=None, villager_cap=10, ship_cap=15, techs=None, civilizations=None):
    data = Rules.load().export()
    if rates is not None:
        data["rates"] = dict(rates)
    data["types"]["villager"]["capacity"] = villager_cap
    data["types"]["fishing_ship"]["capacity"] = ship_cap
    if techs:
        data["techs"].update(techs)
    if civilizations:
        data["civilizations"] = civilizations
    return Rules.from_dict(data)


def _food_harvest_config():
    return {
        "schema": "sim.harvest.v1",
        "label": "hand-calc-food",
        "sources": {
            "berry": {
                "kind": "food",
                "medium": "land",
                "gatherers": ["villager"],
                "rate_multiplier": 0.8,
            },
            "farm": {
                "kind": "food",
                "medium": "land",
                "gatherers": ["villager"],
                "rate_multiplier": 1.0,
            },
            "herd": {
                "kind": "food",
                "medium": "land",
                "gatherers": ["villager"],
                "prep_seconds": 1.0,
                "rate_multiplier": 1.2,
                "decay_start": "after_prep",
                "decay_rate": 0.25,
            },
            "hunt": {
                "kind": "food",
                "medium": "land",
                "gatherers": ["villager"],
                "prep_seconds": 2.0,
                "rate_multiplier": 1.5,
                "decay_start": "after_prep",
                "decay_rate": 0.5,
            },
            "shore_fish": {
                "kind": "food",
                "medium": "water",
                "gatherers": ["villager", "fishing_ship"],
                "rate_multiplier": 1.0,
                "gatherer_multipliers": {"villager": 1.4, "fishing_ship": 1.8},
            },
            "deep_fish": {
                "kind": "food",
                "medium": "water",
                "gatherers": ["fishing_ship"],
                "rate_multiplier": 2.0,
            },
        },
        "farm_sources": {"farm": "farm"},
    }


def _issue_ok(w: World, intents: dict) -> None:
    receipts = w.issue(intents)
    bad = [r for r in receipts if r[2]]
    if bad:
        raise AssertionError(f"unexpected rejected orders: {bad}")


class GatherNumericTests(unittest.TestCase):
    def test_food_sources_match_hand_calculated_rates_prep_and_decay(self):
        # Base food rate = 0.5/s; high capacity isolates pure gathering over T = 10.0s.
        rules = _custom_rules(
            rates={"food": 0.5, "wood": 0.5, "gold": 0.5, "stone": 0.5},
            villager_cap=50,
            ship_cap=50,
        )
        w = World(
            Grid.plain(40, 24, water_y=14),
            [Slot(1)],
            rules=rules,
            hz=4,
            limit_s=60,
            systems={"harvest": _food_harvest_config()},
        )
        w.spawn(1, "town_center", (4, 4))
        w.spawn(1, "dock", (4.5, 18.5))

        n_berry = w.resource("food", (10.5, 6.0), 100, source="berry")
        farm_u = w.spawn(1, "farm", (14, 6))
        n_farm = w.units[farm_u].resource_id
        n_herd = w.resource("food", (20.5, 6.0), 100, source="herd")
        n_hunt = w.resource("food", (26.5, 6.0), 100, source="hunt")
        n_shore_v = w.resource("food", (12.5, 14.3), 100, medium="water", source="shore_fish")
        n_shore_s = w.resource("food", (20.5, 14.3), 100, medium="water", source="shore_fish")
        n_deep = w.resource("food", (28.5, 17.5), 100, medium="water", source="deep_fish")

        v_berry = w.spawn(1, "villager", (10.0, 6.0))
        v_farm = w.spawn(1, "villager", (14.0, 6.0))
        v_herd = w.spawn(1, "villager", (20.0, 6.0))
        v_hunt = w.spawn(1, "villager", (26.0, 6.0))
        v_shore = w.spawn(1, "villager", (12.5, 13.5))
        s_shore = w.spawn(1, "fishing_ship", (20.5, 14.8))
        s_deep = w.spawn(1, "fishing_ship", (28.0, 17.5))

        _issue_ok(
            w,
            {
                1: [
                    Order(v_berry, "gather", w.resource_handle(1, n_berry)),
                    Order(v_farm, "gather", w.resource_handle(1, n_farm)),
                    Order(v_herd, "gather", w.resource_handle(1, n_herd)),
                    Order(v_hunt, "gather", w.resource_handle(1, n_hunt)),
                    Order(v_shore, "gather", w.resource_handle(1, n_shore_v)),
                    Order(s_shore, "gather", w.resource_handle(1, n_shore_s)),
                    Order(s_deep, "gather", w.resource_handle(1, n_deep)),
                ]
            },
        )
        w.advance(until=10.0)

        # Hand calculations at T = 10.0s, hz = 4 (unit work divisor = 4_000_000):
        # berry:      10s * 0.5 * 0.8 = 4.00  -> 4 collected, work = 0, decay = 0
        # farm:       10s * 0.5 * 1.0 = 5.00  -> 5 collected, work = 0, decay = 0
        # herd:       (10-1)s * 0.5 * 1.2 = 5.40 -> 5 collected, work = 0.4, decay = 9*0.25 = 2 (acc 1/4)
        # hunt:       (10-2)s * 0.5 * 1.5 = 6.00 -> 6 collected, work = 0, decay = 8*0.5 = 4 (acc 0)
        # shore(vil): 10s * 0.5 * 1.4 = 7.00  -> 7 collected, work = 0, decay = 0
        # shore(shp): 10s * 0.5 * 1.8 = 9.00  -> 9 collected, work = 0, decay = 0
        # deep(shp):  10s * 0.5 * 2.0 = 10.00 -> 10 collected, work = 0, decay = 0
        unit_work = w.hz * MICRO
        expected = [
            ("berry", v_berry, n_berry, 4, Fraction(0), 0, [0, 1]),
            ("farm", v_farm, n_farm, 5, Fraction(0), 0, [0, 1]),
            ("herd", v_herd, n_herd, 5, Fraction(2, 5), 2, [1, 4]),
            ("hunt", v_hunt, n_hunt, 6, Fraction(0), 4, [0, 1]),
            ("shore_villager", v_shore, n_shore_v, 7, Fraction(0), 0, [0, 1]),
            ("shore_ship", s_shore, n_shore_s, 9, Fraction(0), 0, [0, 1]),
            ("deep_ship", s_deep, n_deep, 10, Fraction(0), 0, [0, 1]),
        ]
        nodes_state = w.harvest.state()["nodes"]
        for label, uid, nid, collected, frac_work, decayed, decay_acc in expected:
            with self.subTest(source=label):
                row = nodes_state[str(nid)]
                self.assertEqual(w.units[uid].cargo, collected)
                self.assertEqual(Fraction(w.units[uid].work, unit_work), frac_work)
                self.assertEqual(row["collected"], collected)
                self.assertEqual(row["decayed"], decayed)
                self.assertEqual(row["decay_acc"], decay_acc)
                self.assertEqual(w.nodes[nid].amount, row["initial_amount"] - collected - decayed)

        # Nobody reached capacity or returned; stock must still be untouched.
        self.assertEqual(w.players[1].stock, [0, 0, 0, 0])
        audit(w)

    def test_rate_multipliers_and_carry_capacity_upgrades_apply_live(self):
        techs = {
            "wood_boost": {
                "producer": "lumber_camp",
                "age": 1,
                "seconds": 2.0,
                "cost": [0, 0, 0, 0],
                "rates": {"wood": 1.2},
            },
            "cart_mul": {
                "producer": "town_center",
                "age": 1,
                "seconds": 4.0,
                "cost": [0, 0, 0, 0],
                "effects": [{"targets": ["villager"], "multiply": {"capacity": 1.5}}],
            },
            "cart_add": {
                "producer": "town_center",
                "age": 1,
                "seconds": 2.0,
                "cost": [0, 0, 0, 0],
                "requires": ["cart_mul"],
                "effects": [{"targets": ["villager"], "add": {"capacity": 3}}],
            },
        }
        civs = {
            "guild": {"rates": {"food": 1.25, "wood": 1.5}},
        }
        rules = _custom_rules(
            rates={"food": 0.4, "wood": 0.5, "gold": 0.5, "stone": 0.5},
            villager_cap=4,
            techs=techs,
            civilizations=civs,
        )
        hcfg = {
            "schema": "sim.harvest.v1",
            "sources": {
                "rich_berry": {
                    "kind": "food",
                    "medium": "land",
                    "gatherers": ["villager"],
                    "rate_multiplier": 2.0,
                },
            },
        }

        w = World(
            Grid.plain(36, 20),
            [Slot(1, civ="guild"), Slot(2), Slot(3, techs=("cart_mul",))],
            rules=rules,
            hz=4,
            limit_s=120,
            systems={"harvest": hcfg},
        )
        # Seat 1: guild civ + live tech research.
        tc1 = w.spawn(1, "town_center", (4, 6))
        lc1 = w.spawn(1, "lumber_camp", (10, 6))
        v_food = w.spawn(1, "villager", (11.5, 11.0))
        v_wood = w.spawn(1, "villager", (11.5, 6.0))
        n_food = w.resource("food", (12.0, 11.0), 50, source="rich_berry")
        n_wood = w.resource("wood", (12.0, 6.0), 50)

        # Seat 2 (no tech, cap=4) and Seat 3 (starting tech cart_mul, cap=6).
        w.spawn(2, "town_center", (24, 6))
        v2 = w.spawn(2, "villager", (26.5, 6.0))  # adjacent to TC and node
        n2 = w.resource("wood", (27.2, 6.0), 30)

        w.spawn(3, "town_center", (24, 14))
        v3 = w.spawn(3, "villager", (26.5, 14.0))
        n3 = w.resource("wood", (27.2, 14.0), 30)

        _issue_ok(
            w,
            {
                1: [
                    Order(v_food, "gather", w.resource_handle(1, n_food)),
                    Order(v_wood, "gather", w.resource_handle(1, n_wood)),
                    Order(lc1, "research", item="wood_boost"),
                    Order(tc1, "research", item="cart_mul"),
                ],
                2: [Order(v2, "gather", w.resource_handle(2, n2))],
                3: [Order(v3, "gather", w.resource_handle(3, n3))],
            },
        )

        # At t = 2.0s: wood_boost completes.
        # v_wood worked 2.0s at 0.5 * 1.5 = 0.75/s -> 1.50 wood (cargo=1, work=0.5).
        # v_food worked 2.0s at 0.4 * 1.25 * 2.0 = 1.00/s -> 2.00 food (cargo=2, work=0).
        w.advance(until=2.0)
        self.assertEqual(w.units[v_wood].cargo, 1)
        self.assertEqual(Fraction(w.units[v_wood].work, w.hz * MICRO), Fraction(1, 2))
        self.assertAlmostEqual(w.players[1].rates["wood"], 0.9)
        self.assertEqual(w.units[v_food].cargo, 2)
        self.assertEqual(w.units[v_food].work, 0)

        # At t = 4.0s: cart_mul completes (villager capacity 4 -> 6) on the exact tick
        # v_food reaches cargo=4 (4s * 1.0/s). Because produce() runs after plan(),
        # v_food is not yet returning and continues filling to the new capacity 6!
        w.advance(until=4.0)
        self.assertEqual(w.units[v_food].cargo, 4)
        self.assertFalse(w.units[v_food].returning)
        self.assertEqual(w.spec(w.units[v_food]).capacity, 6)
        self.assertEqual(w.spec(w.units[v2]).capacity, 4)
        self.assertEqual(w.spec(w.units[v3]).capacity, 6)

        # Check v_wood at t = 7.0s: 2.0s*0.75 + 5.0s*0.90 = 1.50 + 4.50 = 6.00 exact!
        # Prior 0.50 fractional work carried seamlessly across wood_boost completion.
        w.advance(until=7.0)
        self.assertEqual(w.units[v_wood].cargo, 6)
        self.assertEqual(w.units[v_wood].work, 0)
        self.assertFalse(w.units[v_wood].returning)
        # Next tick v_wood is adjacent to lumber_camp and delivers exact 6!
        w.step()
        self.assertEqual(w.units[v_wood].cargo, 0)
        self.assertEqual(w.players[1].stock[1], 6)

        # Meanwhile v_food reached capacity 6 at t=6.0s and started returning to TC.
        # Queue cart_add (6 -> 9) and let v_food complete its 6-unit trip and a 9-unit trip.
        _issue_ok(w, {1: [Order(tc1, "research", item="cart_add")]})
        w.advance(until=35.0)
        food_deliveries = [
            e["amount"] for e in w.events if e["event"] == "delivery" and e["actor"] == v_food
        ]
        self.assertGreaterEqual(len(food_deliveries), 2)
        self.assertEqual(food_deliveries[0], 6)
        self.assertEqual(food_deliveries[1], 9)

        # Compare seat 2 (cap=4) vs seat 3 (starting tech cart_mul, cap=6) delivery batch sizes.
        s2_deliveries = [e["amount"] for e in w.events if e["event"] == "delivery" and e["actor"] == v2]
        s3_deliveries = [e["amount"] for e in w.events if e["event"] == "delivery" and e["actor"] == v3]
        self.assertTrue(s2_deliveries and all(amt == 4 for amt in s2_deliveries[:3]))
        self.assertTrue(s3_deliveries and all(amt == 6 for amt in s3_deliveries[:2]))
        audit(w)

    def test_same_wall_clock_time_across_hz_for_gather_prep_and_decay(self):
        # Single-worker stationary gathering, prep, and decay must match hand formulas
        # identically across binary and non-binary tick rates over the same wall-clock time.
        rules = _custom_rules(
            rates={"food": 0.5, "wood": 0.75, "gold": 0.8, "stone": 0.5},
            villager_cap=100,
        )
        hcfg = {
            "schema": "sim.harvest.v1",
            "sources": {
                "berry": {
                    "kind": "food",
                    "gatherers": ["villager"],
                    "rate_multiplier": 0.8,
                },
                "hunt": {
                    "kind": "food",
                    "gatherers": ["villager"],
                    "prep_seconds": 1.5,
                    "rate_multiplier": 1.5,
                    "decay_start": "after_prep",
                    "decay_rate": 0.4,
                },
                "exact_vein": {
                    "kind": "gold",
                    "gatherers": ["villager"],
                    "prep_seconds": 0.25,
                    "rate_multiplier": 1.0,
                },
            },
        }

        for hz in (1, 2, 3, 4, 5, 7, 8, 10):
            with self.subTest(hz=hz):
                w = World(
                    Grid.plain(28, 16),
                    [Slot(1)],
                    rules=rules,
                    hz=hz,
                    limit_s=30,
                    systems={"harvest": hcfg},
                )
                v_wood = w.spawn(1, "villager", (4.0, 6.0))
                v_berry = w.spawn(1, "villager", (9.0, 6.0))
                v_hunt = w.spawn(1, "villager", (14.0, 6.0))
                v_gold = w.spawn(1, "villager", (19.0, 6.0))

                n_wood = w.resource("wood", (4.5, 6.0), 100)  # unregistered plain node
                n_berry = w.resource("food", (9.5, 6.0), 100, source="berry")
                n_hunt = w.resource("food", (14.5, 6.0), 100, source="hunt")
                n_gold = w.resource("gold", (19.5, 6.0), 100, source="exact_vein")

                _issue_ok(
                    w,
                    {
                        1: [
                            Order(v_wood, "gather", w.resource_handle(1, n_wood)),
                            Order(v_berry, "gather", w.resource_handle(1, n_berry)),
                            Order(v_hunt, "gather", w.resource_handle(1, n_hunt)),
                            Order(v_gold, "gather", w.resource_handle(1, n_gold)),
                        ]
                    },
                )
                unit_work = hz * MICRO

                # Exact integer boundary at T = 4.0s on exact_vein: (4.0 - 0.25) * 0.8 = 3.0 exact!
                w.advance(until=4.0)
                self.assertEqual(w.units[v_gold].cargo, 3)
                self.assertEqual(w.units[v_gold].work, 0)

                # Full wall-clock check at T = 8.0s:
                # plain wood: 8 * 0.75 = 6.0  -> cargo=6, work=0
                # berry:      8 * 0.40 = 3.2  -> cargo=3, work=1/5
                # hunt:       (8 - 1.5) * 0.75 = 4.875 -> cargo=4, work=7/8
                #             decay (8 - 1.5) * 0.4 = 2.6 -> decayed=2, decay_acc=3/5
                w.advance(until=8.0)
                self.assertEqual(w.units[v_wood].cargo, 6)
                self.assertEqual(w.units[v_wood].work, 0)
                self.assertEqual(w.nodes[n_wood].amount, 94)

                self.assertEqual(w.units[v_berry].cargo, 3)
                self.assertEqual(Fraction(w.units[v_berry].work, unit_work), Fraction(1, 5))

                hunt_row = w.harvest.state()["nodes"][str(n_hunt)]
                self.assertEqual(w.units[v_hunt].cargo, 4)
                self.assertEqual(Fraction(w.units[v_hunt].work, unit_work), Fraction(7, 8))
                self.assertEqual(hunt_row["collected"], 4)
                self.assertEqual(hunt_row["decayed"], 2)
                self.assertEqual(hunt_row["decay_acc"], [3, 5])
                self.assertEqual(w.nodes[n_hunt].amount, 94)
                audit(w)

    def test_stock_increases_only_on_delivery_and_work_survives_return_trip(self):
        # Also covers:
        # 1. Tick-by-tick stock delta == delivery event sum across land, shore_fish and ship.
        # 2. Fractional u.work survives a delivery trip back to the same node.
        # 3. Switching target resource kind delivers old cargo first before collecting new kind.
        rules = _custom_rules(
            rates={"food": 0.6, "wood": 1.0, "gold": 1.0, "stone": 1.0},
            villager_cap=2,
            ship_cap=3,
        )
        hcfg = {
            "schema": "sim.harvest.v1",
            "sources": {
                "shore_fish": {
                    "kind": "food",
                    "medium": "water",
                    "gatherers": ["villager", "fishing_ship"],
                    "rate_multiplier": 1.0,
                },
            },
        }
        w = World(
            Grid.plain(32, 20, water_y=12),
            [Slot(1)],
            rules=rules,
            hz=4,
            limit_s=120,
            systems={"harvest": hcfg},
        )
        mill = w.spawn(1, "mill", (8, 8))
        camp = w.spawn(1, "lumber_camp", (16, 8))
        dock = w.spawn(1, "dock", (14.5, 14.5))

        # v_adj is simultaneously within gather range of berry and delivery range of mill.
        v_adj = w.spawn(1, "villager", (9.5, 8.0))
        berry = w.resource("food", (10.2, 8.0), 4)

        # v_shore gathers water shore_fish from land and must deliver to land mill, not dock.
        v_shore = w.spawn(1, "villager", (11.5, 11.5))
        shore = w.resource("food", (11.5, 12.3), 3, medium="water", source="shore_fish")
        wood = w.resource("wood", (13.0, 11.5), 2)

        # ship gathers water shore_fish and must deliver to water dock.
        ship = w.spawn(1, "fishing_ship", (17.5, 14.5))
        fish = w.resource("food", (18.2, 14.5), 3, medium="water", source="shore_fish")

        _issue_ok(
            w,
            {
                1: [
                    Order(v_adj, "gather", w.resource_handle(1, berry)),
                    Order(v_shore, "gather", w.resource_handle(1, shore)),
                    Order(ship, "gather", w.resource_handle(1, fish)),
                ]
            },
        )

        # Step tick by tick and check that stock changes ONLY match delivery events on that tick.
        switched = False
        first_load_ticks = None
        second_load_ticks = None
        deliveries_by_actor = {v_adj: [], v_shore: [], ship: []}

        for _ in range(120):
            stock_before = list(w.players[1].stock)
            ev_before = len(w.events)
            w.step()
            new_events = w.events[ev_before:]
            for idx, res in enumerate(RESOURCES):
                delivered_now = sum(
                    e["amount"]
                    for e in new_events
                    if e["event"] == "delivery" and e["resource"] == res
                )
                self.assertEqual(w.players[1].stock[idx] - stock_before[idx], delivered_now)

            for e in new_events:
                if e["event"] == "delivery":
                    deliveries_by_actor[e["actor"]].append((e["target"], e["resource"], e["amount"]))

            # Track v_adj's two 2-unit loads at rate=0.6, hz=4 (0.15/tick):
            # Load 1: 14 ticks (14*0.15 = 2.10 -> cargo=2, leftover work=0.10).
            # Tick 15: delivers 2.
            # Load 2: 13 ticks (0.10 + 13*0.15 = 2.05 -> cargo=2, leftover work=0.05) -> tick 28!
            if first_load_ticks is None and w.units[v_adj].cargo == 2:
                first_load_ticks = w.tick
                self.assertEqual(Fraction(w.units[v_adj].work, w.hz * MICRO), Fraction(1, 10))
            elif (
                first_load_ticks is not None
                and second_load_ticks is None
                and len(deliveries_by_actor[v_adj]) == 1
                and w.units[v_adj].cargo == 2
            ):
                second_load_ticks = w.tick
                self.assertEqual(Fraction(w.units[v_adj].work, w.hz * MICRO), Fraction(1, 20))

            # Once v_shore carries 1 food (below cap 2), switch it to wood:
            # it must deliver the 1 food to mill first, then gather and deliver wood to camp.
            if not switched and w.units[v_shore].cargo == 1 and w.units[v_shore].cargo_kind == "food":
                switched = True
                _issue_ok(w, {1: [Order(v_shore, "gather", w.resource_handle(1, wood))]})

            audit(w)

        self.assertEqual(first_load_ticks, 14)
        self.assertEqual(second_load_ticks, 28)  # 14 gather + 1 deliver + 13 gather (work preserved!)
        self.assertEqual(deliveries_by_actor[v_adj], [(mill, "food", 2), (mill, "food", 2)])
        self.assertEqual(deliveries_by_actor[v_shore], [(mill, "food", 1), (camp, "wood", 2)])
        self.assertEqual(deliveries_by_actor[ship], [(dock, "food", 3)])
        self.assertEqual(w.players[1].stock, [8, 2, 0, 0])

    def test_depletion_and_replacement_dropoff_routing(self):
        rules = _custom_rules(
            rates={"food": 1.0, "wood": 1.0, "gold": 1.0, "stone": 1.0},
            villager_cap=6,
        )

        # Case A: Node depletes with NO valid food drop-off (only lumber_camp and water dock exist).
        # Worker holds partial cargo through depletion and through an unfinished mill foundation,
        # delivers exact cargo once the replacement mill completes, then goes idle.
        w = World(Grid.plain(30, 20, water_y=14), [Slot(1, stock=(0, 300, 0, 0))], rules=rules, hz=4, limit_s=180)
        w.spawn(1, "lumber_camp", (6, 8))  # wrong resource
        w.spawn(1, "dock", (8.5, 16.5))    # wrong medium for land villager
        v = w.spawn(1, "villager", (9.5, 8.0))
        builder = w.spawn(1, "villager", (11.5, 10.5))
        node = w.resource("food", (10.0, 8.0), 4)

        _issue_ok(w, {1: [Order(v, "gather", w.resource_handle(1, node))]})
        w.advance(until=5.0)
        self.assertEqual(w.nodes[node].amount, 0)
        self.assertEqual(w.units[v].cargo, 4)
        self.assertTrue(w.units[v].returning)
        self.assertEqual(w.units[v].order.verb, "gather")
        self.assertEqual(w.players[1].stock[0], 0)

        # Place replacement mill foundation; unfinished foundation must not accept delivery.
        _issue_ok(w, {1: [Order(builder, "build", point=(12.0, 8.0), item="mill")]})
        mill_site = next(u.id for u in w.units.values() if u.kind == "mill")
        w.advance(until=15.0)
        self.assertGreater(w.units[mill_site].builders_needed, 0)
        self.assertEqual(w.players[1].stock[0], 0)
        self.assertEqual(w.units[v].cargo, 4)

        # Finish replacement mill; villager delivers exact 4 and then becomes idle/depleted.
        w.advance(until=50.0)
        self.assertEqual(w.units[mill_site].builders_needed, 0)
        self.assertEqual(w.players[1].stock[0], 4)
        self.assertEqual(w.units[v].cargo, 0)
        self.assertEqual(w.units[v].order.verb, "idle")
        deliveries = [e for e in w.events if e["event"] == "delivery" and e["actor"] == v]
        self.assertEqual([(e["target"], e["amount"]) for e in deliveries], [(mill_site, 4)])
        self.assertEqual(w.counts["depleted"], 1)
        audit(w)

        # Case B: Nearby drop-off destroyed mid-return -> reroutes to surviving fallback drop-off.
        w2 = World(Grid.plain(32, 16), [Slot(1)], rules=rules, hz=4, limit_s=120)
        tc = w2.spawn(1, "town_center", (4, 8))
        old_mill = w2.spawn(1, "mill", (14, 8))
        v2 = w2.spawn(1, "villager", (18.5, 8.0))
        berry2 = w2.resource("food", (19.0, 8.0), 6)
        _issue_ok(w2, {1: [Order(v2, "gather", w2.resource_handle(1, berry2))]})
        w2.advance(until=7.0)
        self.assertEqual(w2.units[v2].cargo, 6)
        self.assertTrue(w2.units[v2].returning)
        w2.kill(w2.units[old_mill], 0)
        w2.advance(until=35.0)
        self.assertEqual(w2.players[1].stock[0], 6)
        self.assertEqual(w2.units[v2].cargo, 0)
        self.assertEqual(w2.units[v2].order.verb, "idle")
        d2 = [e for e in w2.events if e["event"] == "delivery" and e["actor"] == v2]
        self.assertEqual([(e["target"], e["amount"]) for e in d2], [(tc, 6)])
        audit(w2)

        # Case C: Closer replacement drop-off appears mid-return -> switches from far TC to closer mill.
        w3 = World(Grid.plain(32, 16), [Slot(1)], rules=rules, hz=4, limit_s=120)
        w3.spawn(1, "town_center", (4, 8))
        v3 = w3.spawn(1, "villager", (22.5, 8.0))
        berry3 = w3.resource("food", (23.0, 8.0), 6)
        _issue_ok(w3, {1: [Order(v3, "gather", w3.resource_handle(1, berry3))]})
        w3.advance(until=7.0)
        self.assertEqual(w3.units[v3].cargo, 6)
        self.assertTrue(w3.units[v3].returning)
        new_mill = w3.spawn(1, "mill", (18, 8))
        w3.advance(until=20.0)
        self.assertEqual(w3.players[1].stock[0], 6)
        d3 = [e for e in w3.events if e["event"] == "delivery" and e["actor"] == v3]
        self.assertEqual([(e["target"], e["amount"]) for e in d3], [(new_mill, 6)])
        audit(w3)

    def test_multiple_same_tick_gatherers_conserve_resources(self):
        # 4 gatherers hit 1 full unit on the exact same tick (tick 4 at hz=4, rate=1.0)
        # on a 2-unit node, including one worker pre-loaded with 1 unit of food.
        rules = _custom_rules(
            rates={"food": 1.0, "wood": 1.0, "gold": 1.0, "stone": 1.0},
            villager_cap=5,
            ship_cap=5,
        )
        w = World(Grid.plain(28, 16), [Slot(1), Slot(2)], rules=rules, hz=4, limit_s=100)
        w.spawn(1, "town_center", (4, 8))
        w.spawn(2, "town_center", (24, 8))

        # Pre-load worker b2 (last in unit order) with 1 unit before the 4-worker race,
        # so b2 hits n.amount == 0 on the exact tick a1 and a2 take the last 2 units.
        a1 = w.spawn(1, "villager", (13.5, 7.6))
        a2 = w.spawn(1, "villager", (13.5, 8.4))
        b1 = w.spawn(2, "villager", (14.5, 7.6))
        b2 = w.spawn(2, "villager", (14.5, 8.4))
        preload = w.resource("food", (14.8, 8.8), 1)
        contested = w.resource("food", (14.0, 8.0), 2)

        _issue_ok(w, {2: [Order(b2, "gather", w.resource_handle(2, preload))]})
        w.advance(until=1.0)
        self.assertEqual(w.units[b2].cargo, 1)
        self.assertEqual(w.nodes[preload].amount, 0)

        # Now all 4 workers gather the 2-unit node starting on the exact same tick.
        _issue_ok(
            w,
            {
                1: [
                    Order(a1, "gather", w.resource_handle(1, contested)),
                    Order(a2, "gather", w.resource_handle(1, contested)),
                ],
                2: [
                    Order(b1, "gather", w.resource_handle(2, contested)),
                    Order(b2, "gather", w.resource_handle(2, contested)),
                ],
            },
        )
        # Step 4 ticks (1.0s): a1 and a2 take the 2 units on tick 4; b1 goes idle;
        # b2 sees amount==0 with cargo==1 and switches to returning without losing cargo.
        for _ in range(4):
            w.step()
            self.assertGreaterEqual(w.nodes[contested].amount, 0)
            total_held = sum(u.cargo for u in w.units.values() if u.cargo_kind == "food")
            total_stock = w.players[1].stock[0] + w.players[2].stock[0]
            self.assertEqual(w.nodes[contested].amount + total_held + total_stock, 3)
            audit(w)

        self.assertEqual(w.nodes[contested].amount, 0)
        self.assertEqual((w.units[a1].cargo, w.units[a2].cargo, w.units[b1].cargo, w.units[b2].cargo), (1, 1, 0, 1))
        self.assertEqual(w.units[b1].order.verb, "idle")
        self.assertEqual(w.units[b2].order.verb, "gather")
        self.assertTrue(w.units[b2].returning)

        # Finish delivery; verify strict conservation on every tick.
        for _ in range(80):
            w.step()
            total_held = sum(u.cargo for u in w.units.values() if u.cargo_kind == "food")
            total_stock = w.players[1].stock[0] + w.players[2].stock[0]
            self.assertEqual(w.nodes[contested].amount + total_held + total_stock, 3)
            audit(w)
        self.assertEqual((w.players[1].stock[0], w.players[2].stock[0]), (2, 1))
        self.assertTrue(all(w.units[u].cargo == 0 and w.units[u].order.verb == "idle" for u in (a1, a2, b1, b2)))

        # Second check: simultaneous multi-worker gathering competing with same-tick Harvest decay
        # on an asymmetric 2v1 setup (seats 1 & 2 on team 1 vs solo seat 3).
        hcfg = {
            "schema": "sim.harvest.v1",
            "sources": {
                "fast_rot": {
                    "kind": "food",
                    "medium": "land",
                    "gatherers": ["villager"],
                    "prep_seconds": 0,
                    "rate_multiplier": 1.0,
                    "decay_start": "on_harvest",
                    "decay_rate": 1.0,
                },
            },
        }
        w2 = World(
            Grid.plain(32, 20),
            [Slot(1, team=1), Slot(2, team=1), Slot(3)],
            rules=rules,
            hz=4,
            limit_s=120,
            systems={"harvest": hcfg},
        )
        w2.spawn(1, "town_center", (4, 4))
        w2.spawn(2, "town_center", (4, 15))
        w2.spawn(3, "town_center", (27, 10))
        u1 = w2.spawn(1, "villager", (15.5, 9.5))
        u2 = w2.spawn(2, "villager", (15.5, 10.5))
        u3 = w2.spawn(3, "villager", (16.5, 10.0))
        carcass = w2.resource("food", (16.0, 10.0), 5, source="fast_rot")

        _issue_ok(
            w2,
            {
                1: [Order(u1, "gather", w2.resource_handle(1, carcass))],
                2: [Order(u2, "gather", w2.resource_handle(2, carcass))],
                3: [Order(u3, "gather", w2.resource_handle(3, carcass))],
            },
        )
        for _ in range(120):
            w2.step()
            row = w2.harvest.state()["nodes"][str(carcass)]
            held = sum(w2.units[u].cargo for u in (u1, u2, u3))
            delivered = sum(w2.players[k].stock[0] for k in (1, 2, 3))
            self.assertGreaterEqual(w2.nodes[carcass].amount, 0)
            self.assertEqual(w2.nodes[carcass].amount + held + delivered + row["decayed"], 5)
            audit(w2)

        row = w2.harvest.state()["nodes"][str(carcass)]
        self.assertEqual(w2.nodes[carcass].amount, 0)
        self.assertEqual(row["collected"] + row["decayed"], 5)
        self.assertEqual(sum(w2.players[k].stock[0] for k in (1, 2, 3)), row["collected"])
        self.assertEqual(
            sum(1 for e in w2.events if e["event"] == "harvest_depleted" and e["actor"] == carcass),
            1,
        )


if __name__ == "__main__":
    unittest.main()
