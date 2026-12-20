"""Tests for paid construction, gathering, and renewal of water supply sites."""
from __future__ import annotations

import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.accounting import summarize
from sim.economy import audit
from sim.harvest import default_config as default_harvest_config
from sim.session import Session


def water_supply_rules(
    *,
    site_name="tidal_net",
    resource="food",
    amount=6,
    cost=(0, 80, 15, 0),
    seconds=5.0,
    footprint=2,
    hp=120,
    age=1,
    requires=("dock",),
    extra_types=None,
    extra_supplies=None,
    extra_techs=None,
    civilizations=None,
):
    """Build synthetic rules extending bundled defaults without modifying built-in JSON."""
    data = Rules.load().export()
    data["label"] = "synthetic-water-supply-test"
    data["types"][site_name] = {
        "hp": hp,
        "medium": "water",
        "footprint": footprint,
        "sight": 3,
        "cost": list(cost),
        "seconds": seconds,
        "age": age,
        "requires": list(requires),
    }
    data["supplies"][site_name] = [resource, amount]
    if extra_types:
        data["types"].update(extra_types)
    if extra_supplies:
        data["supplies"].update(extra_supplies)
    if extra_techs:
        data["techs"].update(extra_techs)
    if civilizations:
        data["civilizations"] = civilizations
    return Rules.from_dict(data)


def water_harvest_settings(
    site_name="tidal_net",
    source_name="tidal_net_src",
    *,
    kind="food",
    gatherers=("fishing_ship",),
    rate_multiplier=1.25,
    prep_seconds=0.0,
    gatherer_capacities=None,
):
    cfg = default_harvest_config()
    src = {
        "kind": kind,
        "medium": "water",
        "prep_seconds": prep_seconds,
        "rate_multiplier": rate_multiplier,
        "decay_start": "none",
        "decay_rate": 0,
    }
    if gatherers is not None:
        src["gatherers"] = list(gatherers)
    if gatherer_capacities:
        src["gatherer_capacities"] = dict(gatherer_capacities)
    cfg["sources"][source_name] = src
    cfg["farm_sources"] = {site_name: source_name}
    return cfg


def reasons(receipts):
    return [r for _, _, r in receipts]


def newest(w, owner=1):
    return max(uid for uid, u in w.units.items() if u.owner == owner)


def assert_reconciled(testcase, w):
    audit(w)
    if w.harvest is not None:
        w.harvest.audit(w)
    rep = summarize(w)
    testcase.assertEqual(rep["reconciliation"]["errors"], [], rep["reconciliation"]["errors"])
    testcase.assertTrue(rep["reconciliation"]["ok"], rep["reconciliation"])
    return rep


class WaterSupplySiteTests(unittest.TestCase):
    def test_paid_build_auto_gather_deliver_and_renew_across_system_combinations(self):
        rules = water_supply_rules(amount=5, cost=(0, 80, 10, 0), seconds=5.0, footprint=2, hp=120)
        combos = [
            ("plain", None),
            ("construction", {"construction": {}}),
            ("harvest", {"harvest": water_harvest_settings()}),
            ("both", {"construction": {}, "harvest": water_harvest_settings()}),
        ]
        for label, systems in combos:
            with self.subTest(mode=label):
                w = World(
                    Grid.plain(28, 24, water_y=6),
                    [Slot(1, stock=(0, 300, 100, 0)), Slot(2)],
                    rules=rules,
                    hz=4,
                    limit_s=400,
                    systems=systems,
                )
                w.spawn(1, "dock", (10.5, 7.5))
                ship = w.spawn(1, "fishing_ship", (12.5, 16.0))
                other = w.spawn(1, "fishing_ship", (15.5, 16.0))
                # Deep open water far from shore (shore is y=5/6; site occupies y in {15, 16}).
                site_pos = (14.0, 16.0)
                before_stock = list(w.players[1].stock)
                self.assertEqual(
                    reasons(w.issue({1: [Order(ship, "build", point=site_pos, item="tidal_net")]})),
                    [""],
                )
                self.assertEqual(w.players[1].stock, [0, 220, 90, 0])
                self.assertEqual(before_stock[1] - w.players[1].stock[1], 80)
                self.assertEqual(before_stock[2] - w.players[1].stock[2], 10)

                site_id = newest(w, 1)
                site = w.units[site_id]
                build_ticks = w.ticks(rules.types["tidal_net"].seconds)
                self.assertEqual(build_ticks, 20)
                self.assertEqual(site.builders_needed, build_ticks)
                self.assertEqual(site.hp, 1)
                self.assertEqual(w.units[ship].order, Order(ship, "finish", site_id))
                if w.construction is not None:
                    self.assertEqual(
                        w.construction.state()["sites"][str(site_id)]["paid"], [0, 80, 10, 0]
                    )

                # Tick-by-tick build progression: unfinished at T-1, finished at T.
                prev_hp = site.hp
                for step_idx in range(1, build_ticks):
                    w.step()
                    self.assertEqual(site.builders_needed, build_ticks - step_idx)
                    self.assertGreater(site.hp, prev_hp)
                    prev_hp = site.hp
                    self.assertEqual(site.resource_id, 0)
                    self.assertEqual(w.constructed[1, "tidal_net"], 0)
                    self.assertEqual(w.players[1].stock, [0, 220, 90, 0])

                w.step()
                self.assertEqual(site.builders_needed, 0)
                self.assertEqual(site.hp, 120)
                self.assertEqual(w.constructed[1, "tidal_net"], 1)
                self.assertTrue(site.resource_id)
                node = w.nodes[site.resource_id]
                self.assertEqual((node.kind, node.amount, node.medium, node.farm), ("food", 5, "water", site_id))
                self.assertEqual(w.units[ship].order, Order(ship, "gather", node.id))
                if w.construction is not None:
                    self.assertNotIn(str(site_id), w.construction.state()["sites"])
                if w.harvest is not None:
                    self.assertEqual(w.harvest.source(node.id), "tidal_net_src")

                # Second ship cannot share the same water supply site or renew it early.
                res_handle = w.resource_handle(1, node.id)
                self.assertEqual(reasons(w.issue({1: [Order(other, "gather", res_handle)]})), ["field_busy"])
                self.assertEqual(reasons(w.issue({1: [Order(other, "renew", site_id)]})), ["not_spent_site"])
                self.assertFalse(w.observe(2).resources)

                # Wait until node empties while ship holds cargo -> renewal still blocked by field_busy.
                while node.amount > 0:
                    w.step()
                self.assertGreater(w.units[ship].cargo, 0)
                self.assertEqual(reasons(w.issue({1: [Order(other, "renew", site_id)]})), ["field_busy"])

                # Wait for automatic delivery to dock and idle transition.
                while w.units[ship].order.verb != "idle":
                    w.step()
                self.assertEqual(w.players[1].stock, [5, 220, 90, 0])
                self.assertEqual(w.units[ship].cargo, 0)
                self.assertEqual(reasons(w.issue({1: [Order(other, "gather", res_handle)]})), ["spent_site"])

                # Damage the site slightly: renewal must not repair HP.
                site.hp = 77.0
                self.assertEqual(reasons(w.issue({1: [Order(other, "renew", site_id)]})), [""])
                self.assertEqual(w.players[1].stock, [5, 140, 80, 0])
                self.assertTrue(site.renewing)
                self.assertEqual(site.builders_needed, build_ticks)
                self.assertEqual(w.units[other].order, Order(other, "finish", site_id))

                for step_idx in range(1, build_ticks):
                    w.step()
                    self.assertEqual(site.builders_needed, build_ticks - step_idx)
                    self.assertEqual(node.amount, 0)
                    self.assertEqual(site.hp, 77.0)
                w.step()
                self.assertFalse(site.renewing)
                self.assertEqual(site.builders_needed, 0)
                self.assertEqual(site.hp, 77.0)
                self.assertEqual(node.amount, 5)
                self.assertEqual(w.renewed[1, "tidal_net"], 1)
                self.assertEqual(w.units[other].order, Order(other, "gather", node.id))

                while w.units[other].order.verb != "idle":
                    w.step()
                self.assertEqual(w.players[1].stock, [10, 140, 80, 0])

                rep = assert_reconciled(self, w)
                p1 = rep["players"]["1"]
                self.assertEqual(p1["economy"]["spent_by_category"]["build"]["wood"], 80)
                self.assertEqual(p1["economy"]["spent_by_category"]["build"]["gold"], 10)
                self.assertEqual(p1["economy"]["spent_by_category"]["renew"]["wood"], 80)
                self.assertEqual(p1["economy"]["spent_by_category"]["renew"]["gold"], 10)
                self.assertEqual(p1["entities"]["by_kind"]["tidal_net"]["constructed"], 1)
                self.assertEqual(p1["entities"]["by_kind"]["tidal_net"]["renewed"], 1)

    def test_inland_lake_and_custom_non_food_water_supply_rules(self):
        # Inland water lake completely enclosed by land, with custom non-hardcoded names & wood resource.
        rows = ["." * 20 for _ in range(4)]
        rows += ["...." + "~" * 12 + "...." for _ in range(12)]
        rows += ["." * 20 for _ in range(4)]
        grid = Grid(rows)

        rules = water_supply_rules(
            site_name="tidal_net",
            resource="food",
            amount=4,
            cost=(0, 50, 0, 0),
            seconds=4.0,
            footprint=2,
            requires=(),
            extra_types={
                "timber_pier": {
                    "hp": 900,
                    "medium": "water",
                    "footprint": 2,
                    "sight": 6,
                    "accepts": ["wood"],
                    "cost": [0, 100, 0, 0],
                    "seconds": 20,
                },
                "kelp_skiff": {
                    "hp": 55,
                    "medium": "water",
                    "radius": 0.4,
                    "speed": 1.2,
                    "sight": 7,
                    "group": "worker",
                    "gathers": ["wood"],
                    "capacity": 8,
                    "producer": "timber_pier",
                    "cost": [0, 60, 0, 0],
                    "seconds": 25,
                },
                "kelp_raft": {
                    "hp": 110,
                    "medium": "water",
                    "footprint": 1,
                    "sight": 3,
                    "cost": [0, 40, 0, 0],
                    "seconds": 3.0,
                    "requires": ["timber_pier"],
                },
            },
            extra_supplies={"kelp_raft": ["wood", 3]},
            extra_techs={
                "dense_kelp": {
                    "producer": "timber_pier",
                    "age": 1,
                    "cost": [0, 20, 0, 0],
                    "seconds": 2.0,
                    "supplies": {"kelp_raft": 2},
                }
            },
        )
        w = World(grid, [Slot(1, stock=(0, 200, 0, 0))], rules=rules, hz=4, limit_s=300)
        pier = w.spawn(1, "timber_pier", (5.0, 5.0))
        skiff = w.spawn(1, "kelp_skiff", (8.5, 9.5))
        fisher = w.spawn(1, "fishing_ship", (10.5, 9.5))

        # Resource mismatch: food fisher cannot build wood water supply; wood skiff cannot build food site or pier.
        self.assertEqual(reasons(w.issue({1: [Order(fisher, "build", point=(9.5, 9.5), item="kelp_raft")]})), ["locked"])
        self.assertEqual(reasons(w.issue({1: [Order(skiff, "build", point=(10.0, 11.0), item="tidal_net")]})), ["locked"])
        self.assertEqual(reasons(w.issue({1: [Order(skiff, "build", point=(5.0, 8.0), item="timber_pier")]})), ["locked"])
        self.assertEqual(w.players[1].stock, [0, 200, 0, 0])

        # Center of inland lake (9.5, 9.5) has no adjacent land tile -> succeeds for kelp_skiff.
        self.assertEqual(reasons(w.issue({1: [Order(skiff, "build", point=(9.5, 9.5), item="kelp_raft")]})), [""])
        raft = newest(w, 1)
        self.assertEqual(reasons(w.issue({1: [Order(fisher, "finish", raft)]})), ["not_building"])
        self.assertEqual(w.players[1].stock, [0, 160, 0, 0])

        # Research tech that increases kelp_raft supply by +2 for renewal.
        self.assertEqual(reasons(w.issue({1: [Order(pier, "research", item="dense_kelp")]})), [""])
        while w.units[raft].builders_needed:
            w.step()
        # Tech completed before or during build -> initial supply already reflects active profile (3 or 5).
        initial_supply = w.nodes[w.units[raft].resource_id].amount
        self.assertIn(initial_supply, (3, 5))
        while w.units[skiff].order.verb != "idle":
            w.step()
        self.assertEqual(w.players[1].stock[1], 140 + initial_supply)

        # Renewal uses tech-upgraded supply (3 + 2 = 5).
        self.assertEqual(reasons(w.issue({1: [Order(fisher, "renew", raft)]})), ["not_spent_site"])
        self.assertEqual(reasons(w.issue({1: [Order(skiff, "renew", raft)]})), [""])
        while w.units[raft].renewing:
            w.step()
        self.assertEqual(w.nodes[w.units[raft].resource_id].amount, 5)
        while w.units[skiff].order.verb != "idle":
            w.step()
        self.assertEqual(w.players[1].stock[1], 140 + initial_supply - 40 + 5)
        assert_reconciled(self, w)

    def test_same_seat_takeover_visibility_and_construction_config(self):
        rules = water_supply_rules(amount=4, cost=(0, 90, 0, 0), seconds=6.0, footprint=2)
        # 1) Same-seat takeover after idle/death + enemy work_seen visibility.
        w = World(
            Grid.plain(26, 22, water_y=6),
            [Slot(1, stock=(0, 300, 0, 0)), Slot(2)],
            rules=rules,
            hz=4,
            limit_s=300,
        )
        w.spawn(1, "dock", (8.5, 7.5))
        a = w.spawn(1, "fishing_ship", (12.5, 14.0))
        b = w.spawn(1, "fishing_ship", (15.5, 14.0))
        watcher = w.spawn(2, "galley", (14.0, 10.5))

        self.assertEqual(reasons(w.issue({1: [Order(a, "build", point=(14.0, 14.0), item="tidal_net")]})), [""])
        site_id = newest(w, 1)
        self.assertFalse(w.observe(2).building_workers)
        w.step()
        self.assertEqual(w.observe(2).building_workers, (w.contact_id(2, a),))
        self.assertEqual(w.units[site_id].builders_needed, 23)

        # Interrupt original builder and kill it; same-seat ship B takes over via finish.
        w.kill(w.units[a], watcher)
        w.step()
        self.assertFalse(w.observe(2).building_workers)
        self.assertEqual(w.units[site_id].builders_needed, 23)
        self.assertEqual(reasons(w.issue({1: [Order(b, "finish", site_id)]})), [""])
        w.step()
        self.assertEqual(w.observe(2).building_workers, (w.contact_id(2, b),))
        while w.units[site_id].builders_needed:
            w.step()
        self.assertEqual(w.units[b].order, Order(b, "gather", w.units[site_id].resource_id))
        while w.units[b].order.verb != "idle":
            w.step()
        self.assertEqual(w.players[1].stock, [4, 210, 0, 0])

        # Interrupted renewal taken over by a fresh same-seat water worker.
        c = w.spawn(1, "fishing_ship", (12.5, 14.0))
        self.assertEqual(reasons(w.issue({1: [Order(b, "renew", site_id)]})), [""])
        w.step()
        self.assertEqual(reasons(w.issue({1: [Order(b, "idle")]})), [""])
        rem = w.units[site_id].builders_needed
        w.step()
        self.assertEqual(w.units[site_id].builders_needed, rem)
        self.assertEqual(reasons(w.issue({1: [Order(c, "finish", site_id)]})), [""])
        while w.units[site_id].renewing:
            w.step()
        self.assertEqual(w.nodes[w.units[site_id].resource_id].amount, 4)
        self.assertEqual(w.units[c].order, Order(c, "gather", w.units[site_id].resource_id))
        assert_reconciled(self, w)

        # 2) Multi-builder rate schedule & zero extra rate cannot be bypassed + cancel_build refund.
        for extra_rate, expected_ticks in (("1/2", 16), (0, 24)):
            with self.subTest(extra_builder_rate=extra_rate):
                wc = World(
                    Grid.plain(24, 20, water_y=6),
                    [Slot(1, stock=(0, 300, 0, 0))],
                    rules=rules,
                    hz=4,
                    limit_s=300,
                    systems={"construction": {"extra_builder_rate": extra_rate, "cancel_refund_ratio": "1/2"}},
                )
                wc.spawn(1, "dock", (8.5, 7.5))
                s1 = wc.spawn(1, "fishing_ship", (12.5, 14.0))
                s2 = wc.spawn(1, "fishing_ship", (15.5, 14.0))
                self.assertEqual(reasons(wc.issue({1: [Order(s1, "build", point=(14.0, 14.0), item="tidal_net")]})), [""])
                sid = newest(wc, 1)
                self.assertEqual(reasons(wc.issue({1: [Order(s2, "finish", sid)]})), [""])
                ticks = 0
                while wc.units[sid].builders_needed:
                    wc.step()
                    ticks += 1
                self.assertEqual(ticks, expected_ticks)
                # Next tick releases any remaining helper cleanly to idle; only one ship gathers.
                wc.step()
                orders = {wc.units[s1].order.verb, wc.units[s2].order.verb}
                self.assertEqual(orders, {"gather", "idle"})
                assert_reconciled(self, wc)

        # cancel_build refund on registered foundation vs rejection of unregistered pre-placed foundation.
        wcan = World(
            Grid.plain(24, 20, water_y=6),
            [Slot(1, stock=(0, 200, 0, 0))],
            rules=rules,
            hz=4,
            limit_s=300,
            systems={"construction": {"cancel_refund_ratio": "1/2", "allow_unregistered_cancel": False}},
        )
        wcan.spawn(1, "dock", (8.5, 7.5))
        s1 = wcan.spawn(1, "fishing_ship", (12.5, 14.0))
        self.assertEqual(reasons(wcan.issue({1: [Order(s1, "build", point=(14.0, 14.0), item="tidal_net")]})), [""])
        sid = newest(wcan, 1)
        for _ in range(6):  # 18 / 24 remaining -> floor(90 * 18 / 24 * 1/2) = floor(33.75) = 33
            wcan.step()
        self.assertEqual(wcan.units[sid].builders_needed, 18)
        self.assertEqual(reasons(wcan.issue({1: [Order(sid, "cancel_build")]})), [""])
        self.assertNotIn(sid, wcan.units)
        self.assertEqual(wcan.players[1].stock[1], 110 + 33)
        self.assertEqual(wcan.units[s1].order.verb, "idle")
        # Unregistered pre-placed foundation cannot be cancelled for fake refunds.
        free_site = wcan.spawn(1, "tidal_net", (14.0, 14.0), hp=1, foundation=True)
        self.assertEqual(reasons(wcan.issue({1: [Order(free_site, "cancel_build")]})), ["unregistered"])
        # Paid renewal can also be cancelled for remaining-work refund while keeping the depleted site intact.
        wcan.kill(wcan.units[free_site], 0)
        self.assertEqual(reasons(wcan.issue({1: [Order(s1, "build", point=(14.0, 14.0), item="tidal_net")]})), [""])
        sid2 = newest(wcan, 1)
        while wcan.units[sid2].builders_needed:
            wcan.step()
        while wcan.units[s1].order.verb != "idle":
            wcan.step()
        wcan.players[1].stock[1] += 100
        wcan.players[1].log_cost("objective_in", (0, 100, 0, 0))
        wood_before_renew = wcan.players[1].stock[1]
        self.assertEqual(reasons(wcan.issue({1: [Order(s1, "renew", sid2)]})), [""])
        while wcan.units[sid2].builders_needed > 12:
            wcan.step()
        # 12 / 24 remaining -> floor(90 * 12 / 24 * 1/2) = 22
        self.assertEqual(wcan.units[sid2].builders_needed, 12)
        self.assertEqual(reasons(wcan.issue({1: [Order(sid2, "cancel_build")]})), [""])
        self.assertIn(sid2, wcan.units)
        self.assertFalse(wcan.units[sid2].renewing)
        self.assertEqual(wcan.units[sid2].builders_needed, 0)
        self.assertEqual(wcan.players[1].stock[1], wood_before_renew - 90 + 22)
        assert_reconciled(self, wcan)

    def test_strict_admission_no_extra_permissions_and_preserved_land_behavior(self):
        rules = water_supply_rules(
            amount=4,
            cost=(0, 60, 0, 0),
            seconds=4.0,
            footprint=2,
            extra_types={
                "alt_fisher": {
                    "hp": 60,
                    "medium": "water",
                    "radius": 0.4,
                    "speed": 1.15,
                    "sight": 7,
                    "group": "worker",
                    "gathers": ["food"],
                    "capacity": 10,
                    "producer": "dock",
                    "cost": [0, 75, 0, 0],
                    "seconds": 30,
                }
            },
        )
        w = World(
            Grid.plain(32, 24, water_y=10),
            [
                Slot(1, team=1, stock=(0, 600, 0, 0), age=2),
                Slot(2, team=1, stock=(0, 300, 0, 0), age=2),
                Slot(3, team=2, stock=(0, 300, 0, 0), age=2),
            ],
            rules=rules,
            hz=4,
            limit_s=300,
            systems={
                "construction": {},
                "harvest": water_harvest_settings(gatherers=("fishing_ship",)),
            },
        )
        w.spawn(1, "mill", (6.0, 6.0))
        dock1 = w.spawn(1, "dock", (10.5, 11.5))
        vil = w.spawn(1, "villager", (13.5, 9.5))
        ship = w.spawn(1, "fishing_ship", (12.5, 15.0))
        alt_ship = w.spawn(1, "alt_fisher", (15.5, 15.0))
        galley = w.spawn(1, "galley", (14.0, 17.0))
        transport = w.spawn(1, "transport", (11.5, 17.0))
        ally_ship = w.spawn(2, "fishing_ship", (16.5, 15.0))
        enemy_ship = w.spawn(3, "fishing_ship", (16.5, 17.0))

        # 1) Fishing ship cannot build normal dock or land buildings/farms.
        self.assertEqual(reasons(w.issue({1: [Order(ship, "build", point=(14.5, 11.5), item="dock")]})), ["locked"])
        self.assertEqual(reasons(w.issue({1: [Order(ship, "build", point=(14.0, 8.0), item="house")]})), ["locked"])
        self.assertEqual(reasons(w.issue({1: [Order(ship, "build", point=(14.0, 8.0), item="farm")]})), ["locked"])

        # 2) Land villager cannot build water supply site; unrelated ships & harvest-excluded boat cannot either.
        self.assertEqual(reasons(w.issue({1: [Order(vil, "build", point=(14.0, 11.0), item="tidal_net")]})), ["locked"])
        self.assertEqual(reasons(w.issue({1: [Order(galley, "build", point=(14.0, 15.0), item="tidal_net")]})), ["locked"])
        self.assertEqual(reasons(w.issue({1: [Order(transport, "build", point=(14.0, 15.0), item="tidal_net")]})), ["locked"])
        self.assertEqual(reasons(w.issue({1: [Order(alt_ship, "build", point=(14.0, 15.0), item="tidal_net")]})), ["locked"])
        self.assertEqual(w.players[1].stock[1], 600)

        # 3) Preserved land behavior: land villager builds coastal dock (deep dock rejected with no_shore) & land farm.
        self.assertEqual(reasons(w.issue({1: [Order(vil, "build", point=(14.5, 13.5), item="dock")]})), ["no_shore"])
        self.assertEqual(reasons(w.issue({1: [Order(vil, "build", point=(14.5, 11.5), item="dock")]})), [""])
        dock_found = newest(w, 1)
        # Fishing ship cannot finish or contribute to a dock foundation!
        self.assertEqual(reasons(w.issue({1: [Order(ship, "finish", dock_found)]})), ["not_building"])
        self.assertEqual(w.construction.contribute(w, ship, dock_found), 0)
        # Land villager can still finish dock and build land farm.
        while w.units[dock_found].builders_needed:
            w.step()
        self.assertEqual(reasons(w.issue({1: [Order(vil, "build", point=(12.0, 7.0), item="farm")]})), [""])
        farm_id = newest(w, 1)
        self.assertEqual(reasons(w.issue({1: [Order(ship, "finish", farm_id)]})), ["not_building"])
        self.assertEqual(w.construction.contribute(w, ship, farm_id), 0)
        while w.units[farm_id].builders_needed:
            w.step()
        self.assertTrue(w.units[farm_id].resource_id)

        # 4) Water supply foundation rejects land worker, unrelated ships, excluded boat, ally & enemy.
        self.assertEqual(reasons(w.issue({1: [Order(ship, "build", point=(14.0, 15.0), item="tidal_net")]})), [""])
        site_id = newest(w, 1)
        for bad_actor in (vil, galley, transport, alt_ship):
            self.assertEqual(reasons(w.issue({1: [Order(bad_actor, "finish", site_id)]})), ["not_building"])
            self.assertEqual(w.construction.contribute(w, bad_actor, site_id), 0)
        self.assertEqual(reasons(w.issue({2: [Order(ally_ship, "finish", site_id)]})), ["unavailable"])
        self.assertEqual(reasons(w.issue({3: [Order(enemy_ship, "finish", site_id)]})), ["unavailable"])
        self.assertEqual(w.construction.contribute(w, ally_ship, site_id), 0)
        self.assertEqual(w.construction.contribute(w, enemy_ship, site_id), 0)

        while w.units[site_id].builders_needed:
            w.step()
        # Drain site and test renewal rejections for wrong units & cross-seat.
        while w.units[ship].order.verb != "idle":
            w.step()
        for bad_actor in (vil, galley, transport, alt_ship):
            self.assertEqual(reasons(w.issue({1: [Order(bad_actor, "renew", site_id)]})), ["not_spent_site"])
        self.assertEqual(reasons(w.issue({2: [Order(ally_ship, "renew", site_id)]})), ["not_spent_site"])
        self.assertEqual(reasons(w.issue({3: [Order(enemy_ship, "renew", site_id)]})), ["not_spent_site"])

        # 5) Sea workers NEVER gain repair permissions (even on water supply sites or ships/docks).
        w.units[dock1].hp = 500
        w.units[site_id].hp = 50
        w.units[galley].hp = 50
        w.units[farm_id].hp = 100
        for target_id in (dock1, site_id, galley, farm_id):
            self.assertEqual(reasons(w.issue({1: [Order(ship, "repair", target_id)]})), ["not_builder"])
            self.assertEqual(reasons(w.issue({1: [Order(alt_ship, "repair", target_id)]})), ["not_builder"])
        # Forced repair order on a water worker is cleared by Construction.plan without healing.
        w.units[ship].assign(Order(ship, "repair", dock1))
        w.step()
        self.assertEqual(w.units[ship].order.verb, "idle")
        self.assertEqual(w.units[dock1].hp, 500)

        # Land villager retains its original repair permission on dock & ship.
        w.units[dock_found].hp = 900
        self.assertEqual(reasons(w.issue({1: [Order(vil, "repair", dock_found)]})), [""])
        w.advance(until=w.time + 2.0)
        self.assertGreater(w.units[dock_found].hp, 900)
        assert_reconciled(self, w)

        # Even if a harvest source allows both land and water gatherers (e.g. shore_fish-style),
        # land villagers still cannot build, finish, or renew a water supply site.
        wm = World(
            Grid.plain(20, 16, water_y=8),
            [Slot(1, stock=(0, 300, 0, 0))],
            rules=rules,
            hz=4,
            systems={
                "construction": {},
                "harvest": water_harvest_settings(gatherers=("villager", "fishing_ship")),
            },
        )
        wm.spawn(1, "dock", (6.5, 9.5))
        mv = wm.spawn(1, "villager", (10.5, 7.5))
        ms = wm.spawn(1, "fishing_ship", (10.5, 10.5))
        self.assertEqual(reasons(wm.issue({1: [Order(mv, "build", point=(12.0, 9.0), item="tidal_net")]})), ["locked"])
        self.assertEqual(reasons(wm.issue({1: [Order(ms, "build", point=(12.0, 9.0), item="tidal_net")]})), [""])
        msite = newest(wm, 1)
        self.assertEqual(reasons(wm.issue({1: [Order(mv, "finish", msite)]})), ["not_building"])
        self.assertEqual(wm.construction.contribute(wm, mv, msite), 0)
        while wm.units[msite].builders_needed:
            wm.step()
        while wm.units[ms].order.verb != "idle":
            wm.step()
        self.assertEqual(reasons(wm.issue({1: [Order(mv, "renew", msite)]})), ["not_spent_site"])
        assert_reconciled(self, wm)

    def test_gates_no_double_charge_age_prereqs_stock_sight_pop_disabled(self):
        rules = water_supply_rules(
            amount=4,
            cost=(0, 80, 15, 0),
            seconds=4.0,
            footprint=2,
            age=2,
            requires=("dock",),
            civilizations={"no_nets": {"disabled": ["tidal_net"]}},
        )
        # Age gate & disabled civ gate.
        w_age = World(
            Grid.plain(24, 20, water_y=6),
            [
                Slot(1, stock=(0, 200, 50, 0), age=1),
                Slot(2, stock=(0, 200, 50, 0), age=2, civ="no_nets"),
            ],
            rules=rules,
            hz=4,
        )
        w_age.spawn(1, "dock", (6.5, 7.5))
        s1 = w_age.spawn(1, "fishing_ship", (10.5, 13.0))
        w_age.spawn(2, "dock", (14.5, 7.5))
        s2 = w_age.spawn(2, "fishing_ship", (14.5, 13.0))
        self.assertEqual(reasons(w_age.issue({1: [Order(s1, "build", point=(12.0, 13.0), item="tidal_net")]})), ["locked"])
        self.assertEqual(reasons(w_age.issue({2: [Order(s2, "build", point=(16.0, 13.0), item="tidal_net")]})), ["locked"])
        self.assertEqual(w_age.players[1].stock, [0, 200, 50, 0])
        self.assertEqual(w_age.players[2].stock, [0, 200, 50, 0])

        # Prerequisite, sight, stock atomicity, double-charge prevention, and population cap.
        w = World(
            Grid.plain(32, 24, water_y=6),
            [Slot(1, stock=(0, 150, 20, 0), age=2, cap=2)],
            rules=rules,
            hz=4,
        )
        ship_a = w.spawn(1, "fishing_ship", (10.5, 14.0))
        ship_b = w.spawn(1, "fishing_ship", (13.5, 14.0))
        # Missing dock prerequisite (and unfinished dock does not satisfy it).
        self.assertEqual(reasons(w.issue({1: [Order(ship_a, "build", point=(12.0, 14.0), item="tidal_net")]})), ["locked"])
        dock_found = w.spawn(1, "dock", (6.5, 7.5), hp=1, foundation=True)
        self.assertEqual(reasons(w.issue({1: [Order(ship_a, "build", point=(12.0, 14.0), item="tidal_net")]})), ["locked"])
        w.kill(w.units[dock_found], 0)
        dock = w.spawn(1, "dock", (6.5, 7.5))

        # Sight check: beyond ship_a's sight (7) even though ship_b is nearby.
        spotter = w.spawn(1, "galley", (24.0, 14.0))
        self.assertEqual(reasons(w.issue({1: [Order(ship_a, "build", point=(22.0, 14.0), item="tidal_net")]})), ["unseen_site"])
        w.kill(w.units[spotter], 0)

        # Population cap: already at cap=2 (2 ships), training another ship fails; building site never alters pop/limit.
        self.assertEqual(reasons(w.issue({1: [Order(dock, "train", item="fishing_ship")]})), ["population"])
        pop_before, limit_before = w.players[1].pop, w.players[1].limit

        # Same-position simultaneous build orders: only first pays & spawns, second is rejected as occupied.
        self.assertEqual(
            reasons(w.issue({1: [
                Order(ship_a, "build", point=(12.0, 14.0), item="tidal_net"),
                Order(ship_b, "build", point=(12.0, 14.0), item="tidal_net"),
            ]})),
            ["", "occupied"],
        )
        site_id = newest(w, 1)
        self.assertEqual(w.players[1].stock, [0, 70, 5, 0])
        self.assertEqual((w.players[1].pop, w.players[1].limit), (pop_before, limit_before))

        # Insufficient multi-resource stock (wood=70 < 80, gold=5 < 15): atomic rejection, stock untouched.
        self.assertEqual(reasons(w.issue({1: [Order(ship_b, "build", point=(15.0, 14.0), item="tidal_net")]})), ["resources"])
        self.assertEqual(w.players[1].stock, [0, 70, 5, 0])

        # Finish, drain, then verify insufficient stock & simultaneous double-renew prevention.
        while w.units[site_id].builders_needed:
            w.step()
        while w.units[ship_a].order.verb != "idle":
            w.step()
        self.assertEqual(reasons(w.issue({1: [Order(ship_a, "renew", site_id)]})), ["resources"])
        self.assertEqual(w.players[1].stock, [4, 70, 5, 0])

        # Give enough stock for exactly one renewal; two simultaneous renew orders charge only once.
        w.players[1].stock[1] += 10
        w.players[1].stock[2] += 10
        w.players[1].log_cost("objective_in", (0, 10, 10, 0))
        self.assertEqual(
            reasons(w.issue({1: [
                Order(ship_a, "renew", site_id),
                Order(ship_b, "renew", site_id),
            ]})),
            ["", "not_spent_site"],
        )
        self.assertEqual(w.players[1].stock, [4, 0, 0, 0])
        self.assertTrue(w.units[site_id].renewing)
        assert_reconciled(self, w)

    def test_obstacles_terrain_walkability_and_blocked_approach(self):
        # Map with land (y<4), shallows row (y=4), water (y>=5), and a 2-tile cliff wall at x=14..15 (y>=4).
        rows = []
        for y in range(18):
            if y < 4:
                rows.append("." * 22)
            elif y == 4:
                line = list("=" * 22)
                line[14] = "#"
                line[15] = "#"
                rows.append("".join(line))
            else:
                line = list("~" * 22)
                line[14] = "#"
                line[15] = "#"
                rows.append("".join(line))
        grid = Grid(rows)
        rules = water_supply_rules(amount=4, cost=(0, 50, 0, 0), seconds=4.0, footprint=2, requires=())
        w = World(grid, [Slot(1, stock=(0, 400, 0, 0))], rules=rules, hz=4, limit_s=200)
        ship = w.spawn(1, "fishing_ship", (8.5, 9.0))
        blocker = w.spawn(1, "galley", (10.5, 9.5))
        fish = w.resource("food", (6.5, 11.5), 20, medium="water")
        self.assertTrue(fish)

        # Reject invalid alignment, land, shallows, cliff, occupied by ship/self, active fish node, out of bounds.
        self.assertEqual(reasons(w.issue({1: [Order(ship, "build", point=(9.5, 9.5), item="tidal_net")]})), ["bad_alignment"])
        self.assertEqual(reasons(w.issue({1: [Order(ship, "build", point=(8.0, 3.0), item="tidal_net")]})), ["occupied"])
        self.assertEqual(reasons(w.issue({1: [Order(ship, "build", point=(8.0, 5.0), item="tidal_net")]})), ["occupied"])
        self.assertEqual(reasons(w.issue({1: [Order(ship, "build", point=(14.0, 9.0), item="tidal_net")]})), ["occupied"])
        self.assertEqual(reasons(w.issue({1: [Order(ship, "build", point=(10.0, 9.0), item="tidal_net")]})), ["occupied"])
        self.assertEqual(reasons(w.issue({1: [Order(ship, "build", point=(8.0, 9.0), item="tidal_net")]})), ["occupied"])
        self.assertEqual(reasons(w.issue({1: [Order(ship, "build", point=(7.0, 11.0), item="tidal_net")]})), ["occupied"])
        edge_ship = w.spawn(1, "fishing_ship", (2.5, 9.0))
        self.assertEqual(reasons(w.issue({1: [Order(edge_ship, "build", point=(0.0, 9.0), item="tidal_net")]})), ["occupied"])
        self.assertEqual(w.players[1].stock[1], 400)

        # Valid placement: ships can sail over it (walkable), land cannot, and overlapping builds are rejected.
        self.assertEqual(reasons(w.issue({1: [Order(ship, "build", point=(9.0, 12.0), item="tidal_net")]})), [""])
        site_id = newest(w, 1)
        self.assertEqual(reasons(w.issue({1: [Order(ship, "build", point=(9.0, 12.0), item="tidal_net")]})), ["occupied"])
        self.assertEqual(reasons(w.issue({1: [Order(ship, "build", point=(10.0, 12.0), item="tidal_net")]})), ["occupied"])
        self.assertTrue(w.grid.straight((7.5, 12.0), (11.5, 12.0), "water"))
        self.assertFalse(w.grid.open(9, 12, "land"))
        self.assertEqual(reasons(w.issue({1: [Order(blocker, "move", point=(7.5, 12.0))]})), [""])
        w.advance(until=10)
        self.assertEqual(w.units[blocker].pos, (7.5, 12.0))
        self.assertEqual(w.units[site_id].builders_needed, 0)

        # Blocked water approach across full 2-tile vertical cliff wall (x=14..15): ship within sight places
        # site at (17, 9) across the cliff barrier, gets blocked trying to reach it, and never finishes from afar.
        ship2 = w.spawn(1, "fishing_ship", (12.5, 9.0))
        self.assertEqual(reasons(w.issue({1: [Order(ship2, "build", point=(17.0, 9.0), item="tidal_net")]})), [""])
        blocked_site = newest(w, 1)
        rem = w.units[blocked_site].builders_needed
        w.advance(until=w.time + 5.0)
        self.assertEqual(w.units[blocked_site].builders_needed, rem)
        self.assertGreater(w.counts["blocked"], 0)
        assert_reconciled(self, w)

    def test_unfinished_renewing_and_active_destruction_reconciliation(self):
        rules = water_supply_rules(amount=10, cost=(0, 70, 0, 0), seconds=4.0, footprint=2)
        w = World(
            Grid.plain(24, 20, water_y=6),
            [Slot(1, stock=(0, 300, 0, 0)), Slot(2)],
            rules=rules,
            hz=4,
            limit_s=300,
            systems={"construction": {}, "harvest": water_harvest_settings()},
        )
        w.spawn(1, "dock", (8.5, 7.5))
        ship = w.spawn(1, "fishing_ship", (10.5, 13.0))
        raider = w.spawn(2, "galley", (15.5, 13.0))

        # 1) Destroy unfinished foundation: spent cost not refunded, tile freed & rebuildable, ship idled.
        self.assertEqual(reasons(w.issue({1: [Order(ship, "build", point=(12.0, 13.0), item="tidal_net")]})), [""])
        f1 = newest(w, 1)
        w.step()
        w.kill(w.units[f1], raider)
        self.assertNotIn(f1, w.grid.walkable)
        self.assertNotIn(str(f1), w.construction.state()["sites"])
        w.step()
        self.assertEqual(w.units[ship].order.verb, "idle")
        self.assertEqual(w.players[1].stock[1], 230)

        # Immediately rebuild on the exact same freed water tiles.
        self.assertEqual(reasons(w.issue({1: [Order(ship, "build", point=(12.0, 13.0), item="tidal_net")]})), [""])
        f2 = newest(w, 1)
        while w.units[f2].builders_needed:
            w.step()
        node2 = w.nodes[w.units[f2].resource_id]

        # 2) Destroy active site mid-harvest while ship holds partial cargo:
        # uncollected stock is booked as destroyed, held cargo is delivered, nothing lost/leaked.
        while w.units[ship].cargo < 3:
            w.step()
        held = w.units[ship].cargo
        rem_stock = node2.amount
        self.assertGreater(rem_stock, 0)
        w.kill(w.units[f2], raider)
        self.assertEqual(node2.amount, 0)
        row2 = w.harvest.state()["nodes"][str(node2.id)]
        self.assertEqual(row2["destroyed"], rem_stock)
        self.assertEqual(row2["collected"] + row2["destroyed"], 10)
        while w.units[ship].order.verb != "idle":
            w.step()
        self.assertEqual(w.players[1].stock[0], held)
        self.assertEqual(w.units[ship].cargo, 0)

        # 3) Build, drain, start renewing, destroy mid-renewal: renewal cost stays spent, conservation holds.
        self.assertEqual(reasons(w.issue({1: [Order(ship, "build", point=(12.0, 13.0), item="tidal_net")]})), [""])
        f3 = newest(w, 1)
        while w.units[f3].builders_needed:
            w.step()
        while w.units[ship].order.verb != "idle":
            w.step()
        self.assertEqual(w.players[1].stock[0], held + 10)
        self.assertEqual(reasons(w.issue({1: [Order(ship, "renew", f3)]})), [""])
        w.step()
        w.kill(w.units[f3], raider)
        self.assertNotIn(str(f3), w.construction.state()["sites"])
        w.step()
        self.assertEqual(w.units[ship].order.verb, "idle")
        self.assertEqual(w.players[1].stock[1], 300 - 4 * 70)
        assert_reconciled(self, w)

    def test_deterministic_fork_and_session_replay(self):
        rules = water_supply_rules(amount=4, cost=(0, 65, 0, 0), seconds=4.0, footprint=2)
        systems = {"construction": {"extra_builder_rate": "1/3"}, "harvest": water_harvest_settings()}

        # 1) Fork mid-build and mid-renewal -> exact checksum & state parity.
        w = World(
            Grid.plain(24, 20, water_y=6),
            [Slot(1, stock=(0, 300, 0, 0)), Slot(2)],
            rules=rules,
            hz=4,
            limit_s=300,
            systems=systems,
        )
        w.spawn(1, "dock", (8.5, 7.5))
        s1 = w.spawn(1, "fishing_ship", (10.5, 13.0))
        s2 = w.spawn(1, "fishing_ship", (13.5, 13.0))
        self.assertEqual(reasons(w.issue({1: [Order(s1, "build", point=(12.0, 13.0), item="tidal_net")]})), [""])
        site_id = newest(w, 1)
        w.advance(until=1.5)
        forked = w.fork()
        for target_w in (w, forked):
            self.assertEqual(reasons(target_w.issue({1: [Order(s2, "finish", site_id)]})), [""])
            while target_w.units[site_id].builders_needed:
                target_w.step()
            while any(target_w.units[k].order.verb != "idle" for k in (s1, s2)):
                target_w.step()
            self.assertEqual(reasons(target_w.issue({1: [Order(s2, "renew", site_id)]})), [""])
            target_w.advance(until=target_w.time + 2.0)
        self.assertEqual(w.checksum(), forked.checksum())
        self.assertEqual(w.events, forked.events)
        assert_reconciled(self, w)

        # 2) Session scenario dumps/loads deterministic replay across build, takeover, gather, renew.
        scenario = {
            "schema": "sim.scenario.v1",
            "map": {"width": 24, "height": 20, "water_y": 6},
            "hz": 4,
            "limit_s": 300,
            "slots": [{"id": 1, "stock": [0, 300, 0, 0]}, {"id": 2}],
            "systems": systems,
            "units": [
                {"label": "d", "owner": 1, "kind": "dock", "pos": [8.5, 7.5]},
                {"label": "s1", "owner": 1, "kind": "fishing_ship", "pos": [10.5, 13.0]},
                {"label": "s2", "owner": 1, "kind": "fishing_ship", "pos": [13.5, 13.0]},
            ],
        }
        sess = Session.scenario(scenario, rules=rules, manual=[1, 2])
        own = {u.pos: u.id for u in sess.observe(1).own if u.kind == "fishing_ship"}
        u1, u2 = own[(10.5, 13.0)], own[(13.5, 13.0)]
        sess.step({1: [Order(u1, "build", point=(12.0, 13.0), item="tidal_net")], 2: []})
        site = next(u.id for u in sess.observe(1).own if u.kind == "tidal_net")
        sess.step({1: [Order(u1, "idle"), Order(u2, "finish", site)], 2: []})
        while not next(u.finished for u in sess.observe(1).own if u.id == site):
            sess.step({1: [], 2: []})
        while next(u.order.verb for u in sess.observe(1).own if u.id == u2) != "idle":
            sess.step({1: [], 2: []})
        sess.step({1: [Order(u1, "renew", site)], 2: []})
        while not next(u.finished for u in sess.observe(1).own if u.id == site):
            sess.step({1: [], 2: []})
        while next(u.order.verb for u in sess.observe(1).own if u.id == u1) != "idle":
            sess.step({1: [], 2: []})

        raw = sess.dumps()
        reloaded = Session.loads(raw, expected=sess.checksum)
        self.assertEqual(reloaded.checksum, sess.checksum)
        self.assertEqual(reloaded.observe(1).stock, (8, 170, 0, 0))
        assert_reconciled(self, reloaded._world)


if __name__ == "__main__":
    unittest.main()
