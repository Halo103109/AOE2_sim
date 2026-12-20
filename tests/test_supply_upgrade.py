"""Synthetic tests for proportional scaling of existing renewable supplies on tech completion."""
from __future__ import annotations

from copy import deepcopy
from fractions import Fraction
import json
from pathlib import Path
import tempfile
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.accounting import summarize
from sim.economy import audit
from sim.harvest import Harvest, default_config
from sim.session import Session


def _rules_with_farm_techs(
    *,
    farm_base: int = 175,
    farm_seconds: float = 2.0,
    food_rate: float = 2.0,
    techs: dict[str, dict] | None = None,
    extra_types: dict[str, dict] | None = None,
    extra_supplies: dict[str, list] | None = None,
) -> Rules:
    data = Rules.load().export()
    data["rates"]["food"] = food_rate
    data["supplies"]["farm"] = ["food", farm_base]
    data["types"]["farm"]["seconds"] = farm_seconds
    for name, row in (extra_types or {}).items():
        data["types"][name] = row
    for name, pair in (extra_supplies or {}).items():
        data["supplies"][name] = pair
    default_techs = {
        "plow_1": {
            "producer": "mill",
            "age": 1,
            "seconds": 2.0,
            "cost": [75, 75, 0, 0],
            "supplies": {"farm": 75},
        },
        "plow_2": {
            "producer": "mill",
            "age": 1,
            "seconds": 2.0,
            "cost": [125, 125, 0, 0],
            "requires": ["plow_1"],
            "supplies": {"farm": 125},
        },
        "zero_supply_tech": {
            "producer": "mill",
            "age": 1,
            "seconds": 1.0,
            "cost": [10, 0, 0, 0],
            "supplies": {"farm": 0},
        },
        "rate_only_tech": {
            "producer": "mill",
            "age": 1,
            "seconds": 1.0,
            "cost": [10, 0, 0, 0],
            "rates": {"food": 1.1},
        },
    }
    data["techs"].update(default_techs)
    if techs:
        data["techs"].update(techs)
    return Rules.from_dict(data)


def _harvest_cfg(*, scale: bool = False, source_overrides: dict[str, dict] | None = None) -> dict:
    cfg = default_config()
    for name, patch in (source_overrides or {}).items():
        if name in cfg["sources"]:
            cfg["sources"][name].update(patch)
        else:
            cfg["sources"][name] = dict(patch)
    if scale:
        cfg["scale_existing_supplies"] = True
    return cfg


def _upgrade_events(w: World) -> list[dict]:
    return [ev for ev in w.events if ev["event"] == "harvest_supply_upgraded"]


class SupplyUpgradeConfigTests(unittest.TestCase):
    def test_default_off_export_fingerprint_and_validation(self):
        base_cfg = default_config()
        h_default = Harvest(base_cfg)
        self.assertFalse(h_default.scale_existing_supplies)
        self.assertNotIn("scale_existing_supplies", h_default.export())

        explicit_false = {**default_config(), "scale_existing_supplies": False}
        h_false = Harvest(explicit_false)
        self.assertFalse(h_false.scale_existing_supplies)
        self.assertEqual(h_false.export(), h_default.export())
        self.assertEqual(h_false.fingerprint, h_default.fingerprint)

        enabled_cfg = _harvest_cfg(scale=True)
        h_true = Harvest(enabled_cfg)
        self.assertTrue(h_true.scale_existing_supplies)
        self.assertIs(h_true.export()["scale_existing_supplies"], True)
        self.assertNotEqual(h_true.fingerprint, h_default.fingerprint)

        # File round-trip and fork/deepcopy preserve scale_existing_supplies.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "harvest_scale.json"
            path.write_text(json.dumps(h_true.export()), encoding="utf8")
            reloaded = Harvest.load(path)
        self.assertTrue(reloaded.scale_existing_supplies)
        self.assertEqual(reloaded.fingerprint, h_true.fingerprint)
        self.assertTrue(h_true.fork().scale_existing_supplies)
        self.assertTrue(deepcopy(h_true).scale_existing_supplies)

        # from_settings supports both full config and shorthand with default_config.
        h_short = Harvest.from_settings({"scale_existing_supplies": True, "farm_sources": {"farm": "farm"}})
        self.assertTrue(h_short.scale_existing_supplies)
        self.assertEqual(h_short.fingerprint, h_true.fingerprint)
        self.assertEqual(dict(h_short.farm_sources), {"farm": "farm"})

        h_short_off = Harvest.from_settings({"scale_existing_supplies": False})
        self.assertEqual(h_short_off.fingerprint, h_default.fingerprint)

        # Non-bool values rejected in both Harvest and from_settings.
        for bad in (None, 0, 1, "true", [], {}):
            with self.subTest(bad=bad):
                self.assertRaises(ValueError, Harvest, {**default_config(), "scale_existing_supplies": bad})
                self.assertRaises(ValueError, Harvest.from_settings, {"scale_existing_supplies": bad})
        # Direct Harvest() without schema/sources still fails.
        self.assertRaises(ValueError, Harvest, {"scale_existing_supplies": True})

    def test_default_off_preserves_old_semantics_and_checksum(self):
        rules = _rules_with_farm_techs()

        def run(settings):
            w = World(Grid.plain(24, 16), [Slot(1, stock=(200, 200, 0, 0))], rules=rules, hz=4,
                      limit_s=60, systems={"harvest": settings})
            w.spawn(1, "town_center", (5, 8))
            mill = w.spawn(1, "mill", (10, 8))
            farm = w.spawn(1, "farm", (14, 8))
            v = w.spawn(1, "villager", (14.0, 8.0))
            nid = w.units[farm].resource_id
            w.issue({1: [Order(v, "gather", w.resource_handle(1, nid)), Order(mill, "research", item="plow_1")]})
            w.advance(until=4.0)
            audit(w)
            return w, nid

        w_omit, n1 = run({"farm_sources": {"farm": "farm"}})
        w_false, n2 = run({**default_config(), "scale_existing_supplies": False, "farm_sources": {"farm": "farm"}})
        self.assertEqual(w_omit.harvest.export(), w_false.harvest.export())
        self.assertEqual(w_omit.harvest.fingerprint, w_false.harvest.fingerprint)
        self.assertEqual(w_omit.harvest.checksum(), w_false.harvest.checksum())
        self.assertEqual(w_omit.harvest.state(), w_false.harvest.state())
        self.assertEqual(w_omit.nodes[n1].amount, w_false.nodes[n2].amount)
        self.assertEqual(w_omit.players[1].stock, w_false.players[1].stock)
        self.assertEqual(w_omit.events, w_false.events)
        self.assertEqual(_upgrade_events(w_omit), [])
        self.assertNotIn("upgraded", w_omit.harvest.state()["nodes"][str(n1)])
        st = w_omit.harvest.state()["nodes"][str(n1)]
        self.assertEqual(w_omit.nodes[n1].amount + st["collected"], 175)


class SupplyUpgradeRoundingTests(unittest.TestCase):
    def test_deterministic_half_up_rounding_and_no_op_cases(self):
        # 100 -> 173: remaining 50 -> 50 * 173 / 100 = 86.5 -> half-up = 87 (banker's would give 86).
        # 100 -> 175: remaining 50 -> 50 * 175 / 100 = 87.5 -> half-up = 88.
        # 100 -> 110: remaining 4 -> 4.4 -> 4 (delta=0 -> no-op), remaining 5 -> 5.5 -> 6.
        rules = _rules_with_farm_techs(
            farm_base=100,
            food_rate=10.0,
            techs={
                "even_half": {"producer": "mill", "age": 1, "seconds": 0.5, "cost": [0, 0, 0, 0], "supplies": {"farm": 73}},
                "odd_half": {"producer": "mill", "age": 1, "seconds": 0.5, "cost": [0, 0, 0, 0], "supplies": {"farm": 75}},
                "tiny_bump": {"producer": "mill", "age": 1, "seconds": 0.5, "cost": [0, 0, 0, 0], "supplies": {"farm": 10}},
            },
        )

        def check_case(tech_name: str, remaining: int, expected_after: int, expected_events: int):
            w = World(
                Grid.plain(24, 16),
                [Slot(1, stock=(100, 100, 0, 0))],
                rules=rules,
                hz=4,
                limit_s=30,
                systems={"harvest": {**_harvest_cfg(scale=True), "farm_sources": {"farm": "farm"}}},
            )
            w.spawn(1, "town_center", (5, 8))
            mill = w.spawn(1, "mill", (10, 8))
            farm = w.spawn(1, "farm", (14, 8))
            v = w.spawn(1, "villager", (14.0, 8.0))
            nid = w.units[farm].resource_id
            to_take = 100 - remaining
            if to_take > 0:
                w.nodes[nid].amount -= to_take
                w.harvest.on_collect(w, w.units[v], w.nodes[nid], to_take)
            w.issue({1: [Order(mill, "research", item=tech_name)]})
            w.advance(until=1.0)
            self.assertEqual(w.nodes[nid].amount, expected_after)
            evs = _upgrade_events(w)
            self.assertEqual(len(evs), expected_events)
            row = w.harvest.state()["nodes"][str(nid)]
            if expected_events:
                self.assertEqual(evs[0]["before"], remaining)
                self.assertEqual(evs[0]["after"], expected_after)
                self.assertEqual(evs[0]["added"], expected_after - remaining)
                self.assertEqual(row["upgraded"], expected_after - remaining)
                self.assertEqual(row["renewed"], 0)
            else:
                self.assertNotIn("upgraded", row)
            w.harvest.audit(w)

        check_case("even_half", 50, 87, 1)
        check_case("odd_half", 50, 88, 1)
        check_case("tiny_bump", 4, 4, 0)
        check_case("tiny_bump", 5, 6, 1)
        check_case("zero_supply_tech", 50, 50, 0)
        check_case("rate_only_tech", 50, 50, 0)

        # Direct non-increasing supply check (old >= new) is a strict no-op.
        w = World(
            Grid.plain(20, 14),
            [Slot(1)],
            rules=rules,
            hz=4,
            systems={"harvest": {**_harvest_cfg(scale=True), "farm_sources": {"farm": "farm"}}},
        )
        farm = w.spawn(1, "farm", (8, 8))
        nid = w.units[farm].resource_id
        res = w.harvest.on_supply_upgrade(w, w.players[1], "shrink", {"farm": ("food", 100)}, {"farm": ("food", 80)})
        self.assertEqual(res, ())
        self.assertEqual(w.nodes[nid].amount, 100)
        self.assertEqual(_upgrade_events(w), [])
        w.harvest.audit(w)


class SupplyUpgradeRuntimeTests(unittest.TestCase):
    def test_partial_full_empty_destroyed_unregistered_and_wild_same_tick(self):
        rules = _rules_with_farm_techs(farm_base=175, food_rate=2.0)
        w = World(
            Grid.plain(36, 20),
            [Slot(1, stock=(200, 200, 0, 0))],
            rules=rules,
            hz=4,
            limit_s=1500,
            systems={"harvest": _harvest_cfg(scale=True)},  # register selectively to test unregistered farm too
        )
        w.spawn(1, "town_center", (5, 8))
        mill = w.spawn(1, "mill", (9, 8))

        f_full = w.spawn(1, "farm", (13, 6))
        f_partial = w.spawn(1, "farm", (13, 10))
        f_empty = w.spawn(1, "farm", (17, 6))
        f_same_tick_empty = w.spawn(1, "farm", (17, 10))
        f_destroyed = w.spawn(1, "farm", (21, 6))
        f_unreg = w.spawn(1, "farm", (21, 10))

        n_full = w.units[f_full].resource_id
        n_partial = w.units[f_partial].resource_id
        n_empty = w.units[f_empty].resource_id
        n_same_empty = w.units[f_same_tick_empty].resource_id
        n_destroyed = w.units[f_destroyed].resource_id
        n_unreg = w.units[f_unreg].resource_id
        n_wild = w.resource("food", (25.5, 8.0), 100, source="berry")

        for nid in (n_full, n_partial, n_empty, n_same_empty, n_destroyed):
            w.harvest.register(w, w.nodes[nid], "farm")

        v_partial = w.spawn(1, "villager", (13.0, 10.0))
        v_same = w.spawn(1, "villager", (17.0, 10.0))

        # 1) f_empty: harvest all 175 -> depleted before research.
        v_drain = w.spawn(1, "villager", (17.0, 6.0))
        w.issue({1: [Order(v_drain, "gather", w.resource_handle(1, n_empty))]})
        while w.nodes[n_empty].amount > 0:
            w.step()
        self.assertTrue(w.harvest.state()["nodes"][str(n_empty)]["depleted"])
        while w.units[v_drain].cargo > 0:
            w.step()

        # 2) f_destroyed: destroy before research.
        w.kill(w.units[f_destroyed], 0)
        self.assertEqual(w.nodes[n_destroyed].amount, 0)
        self.assertEqual(w.harvest.state()["nodes"][str(n_destroyed)]["destroyed"], 175)

        # 3) f_partial: harvest down to ~102 remaining; f_same_tick_empty: drain down to exact 4 remaining.
        w.issue({1: [Order(v_partial, "gather", w.resource_handle(1, n_partial))]})
        while w.nodes[n_partial].amount > 102:
            w.step()
        w.issue({1: [Order(v_partial, "idle"), Order(v_same, "gather", w.resource_handle(1, n_same_empty))]})
        while w.nodes[n_same_empty].amount > 4:
            w.step()
        w.issue({1: [Order(v_same, "idle")]})
        # Walk both villagers back onto their farms; reset v_same work so 4 units take exactly 8 ticks (2 ticks/unit).
        w.issue({1: [Order(v_same, "move", point=(17.0, 10.0)), Order(v_partial, "move", point=(13.0, 10.0))]})
        while (
            abs(w.units[v_same].x - 17.0) > 0.2
            or abs(w.units[v_same].y - 10.0) > 0.2
            or abs(w.units[v_partial].x - 13.0) > 0.2
            or abs(w.units[v_partial].y - 10.0) > 0.2
        ):
            w.step()
        w.issue({1: [Order(v_same, "idle"), Order(v_partial, "idle")]})
        # Ensure v_same has room for all 4 remaining units so it won't leave for drop-off mid-research.
        if w.units[v_same].cargo > 6:
            w.units[v_same].returning = True
            w.issue({1: [Order(v_same, "gather", w.resource_handle(1, n_same_empty))]})
            while w.units[v_same].cargo > 0:
                w.step()
            w.issue({1: [Order(v_same, "move", point=(17.0, 10.0))]})
            while abs(w.units[v_same].x - 17.0) > 0.2 or abs(w.units[v_same].y - 10.0) > 0.2:
                w.step()
            w.issue({1: [Order(v_same, "idle")]})
        self.assertEqual(w.nodes[n_same_empty].amount, 4)
        w.units[v_same].work = 0

        # Start 8-tick plow_1 research while v_partial gathers and v_same empties n_same_empty on tick 8!
        receipts = w.issue({1: [
            Order(mill, "research", item="plow_1"),
            Order(v_partial, "gather", w.resource_handle(1, n_partial)),
            Order(v_same, "gather", w.resource_handle(1, n_same_empty)),
        ]})
        self.assertFalse(any(r[2] for r in receipts), receipts)

        # Step 7 ticks (1 tick before completion).
        for _ in range(7):
            w.step()
        self.assertNotIn("plow_1", w.players[1].techs)
        self.assertEqual(w.nodes[n_full].amount, 175)
        self.assertEqual(w.nodes[n_same_empty].amount, 1)  # last unit still present right before completion tick!
        self.assertEqual(_upgrade_events(w), [])

        cargo_partial_before_tick = w.units[v_partial].cargo
        stock_before_tick = tuple(w.players[1].stock)
        partial_before_tick = w.nodes[n_partial].amount
        w.step()
        tech_tick = w.tick
        self.assertIn("plow_1", w.players[1].techs)

        # f_same_tick_empty hit 0 on tick 8 BEFORE produce() and was NOT revived!
        self.assertEqual(w.nodes[n_same_empty].amount, 0)
        self.assertTrue(w.harvest.state()["nodes"][str(n_same_empty)]["depleted"])

        collected_in_tick8 = w.units[v_partial].cargo - cargo_partial_before_tick
        partial_at_upgrade = partial_before_tick - collected_in_tick8
        expected_partial = (2 * partial_at_upgrade * 250 + 175) // (2 * 175)

        self.assertEqual(w.nodes[n_full].amount, 250)
        self.assertEqual(w.nodes[n_partial].amount, expected_partial)
        self.assertEqual(w.nodes[n_empty].amount, 0)
        self.assertEqual(w.nodes[n_destroyed].amount, 0)
        self.assertEqual(w.nodes[n_unreg].amount, 175)  # unregistered farm NOT scaled
        self.assertEqual(w.nodes[n_wild].amount, 100)   # wild berry NOT scaled

        # Cargo and player stock were NOT converted/scaled.
        self.assertEqual(tuple(w.players[1].stock), stock_before_tick)
        self.assertGreater(w.units[v_partial].cargo, 0)

        # Check auditable events emitted on the exact same tick as `researched`.
        researched_ev = next(e for e in w.events if e["event"] == "researched" and e["item"] == "plow_1")
        self.assertEqual(researched_ev["tick"], tech_tick)
        evs = _upgrade_events(w)
        self.assertEqual(len(evs), 2)
        self.assertEqual({e["actor"] for e in evs}, {n_full, n_partial})
        for ev in evs:
            self.assertEqual(ev["tick"], tech_tick)
            self.assertEqual(ev["owner"], 1)
            self.assertEqual(ev["kind_name"], "farm")
            self.assertEqual(ev["tech"], "plow_1")
            self.assertEqual(ev["source"], "farm")
            self.assertEqual(ev["resource"], "food")
            self.assertEqual(ev["old_supply"], 175)
            self.assertEqual(ev["new_supply"], 250)
            self.assertEqual(ev["after"] - ev["before"], ev["added"])
            self.assertGreater(ev["added"], 0)

        # World.renewed (reseeding count) and Harvest node renewed remain 0.
        self.assertEqual(sum(w.renewed.values()), 0)
        st = w.harvest.state()["nodes"]
        self.assertEqual(st[str(n_full)]["renewed"], 0)
        self.assertEqual(st[str(n_full)]["upgraded"], 75)
        self.assertEqual(st[str(n_partial)]["renewed"], 0)
        self.assertEqual(st[str(n_partial)]["upgraded"], expected_partial - partial_at_upgrade)

        # Deliver remaining cargo and verify full reconciliation.
        w.issue({1: [Order(v_partial, "idle")]})
        while w.units[v_same].cargo > 0:
            w.step()
        w.issue({1: [Order(v_partial, "gather", w.resource_handle(1, n_partial))]})
        while w.units[v_partial].cargo > 0:
            w.step()
        audit(w)
        report = summarize(w)
        self.assertTrue(report["reconciliation"]["ok"], report["reconciliation"]["errors"])
        self.assertEqual(report["players"]["1"]["entities"]["summary"]["renewed"], 0)

    def test_preserves_prep_and_decay_state_on_custom_farm_source(self):
        rules = _rules_with_farm_techs(farm_base=100, food_rate=0.4)
        cfg = _harvest_cfg(
            scale=True,
            source_overrides={
                "farm": {
                    "prep_seconds": 2.0,
                    "decay_start": "after_prep",
                    "decay_rate": 0.5,
                }
            },
        )
        w = World(
            Grid.plain(28, 16),
            [Slot(1, stock=(200, 200, 0, 0))],
            rules=rules,
            hz=4,
            limit_s=60,
            systems={"harvest": {**cfg, "farm_sources": {"farm": "farm"}}},
        )
        w.spawn(1, "town_center", (5, 8))
        mill = w.spawn(1, "mill", (9, 8))
        f_prep = w.spawn(1, "farm", (14, 6))
        f_decay = w.spawn(1, "farm", (14, 11))
        n_prep = w.units[f_prep].resource_id
        n_decay = w.units[f_decay].resource_id
        v_prep = w.spawn(1, "villager", (14.0, 6.0))
        v_decay = w.spawn(1, "villager", (14.0, 11.0))

        # Work f_decay past 2.0s prep and into active decay.
        w.issue({1: [Order(v_decay, "gather", w.resource_handle(1, n_decay))]})
        w.advance(until=2.5)
        w.issue({1: [Order(v_decay, "idle")]})
        w.advance(until=3.5)
        w.issue({1: [Order(v_prep, "gather", w.resource_handle(1, n_prep))]})
        w.advance(until=4.5)
        w.issue({1: [Order(v_prep, "idle")]})

        st_before = w.harvest.state()["nodes"]
        self.assertEqual(st_before[str(n_prep)]["prep_left"], [1, 1])
        self.assertFalse(st_before[str(n_prep)]["decay_active"])
        self.assertEqual(st_before[str(n_decay)]["prep_left"], [0, 1])
        self.assertTrue(st_before[str(n_decay)]["decay_active"])
        decay_started_tick = st_before[str(n_decay)]["decay_started_tick"]
        self.assertEqual(decay_started_tick, 8)
        self.assertEqual(st_before[str(n_decay)]["decayed"], 1)

        # Research plow_1 (2.0s = 8 ticks).
        w.issue({1: [Order(mill, "research", item="plow_1")]})
        for _ in range(7):
            w.step()
        st_pre_tick = w.harvest.state()["nodes"][str(n_decay)]
        rem_decay_pre = w.nodes[n_decay].amount
        acc_pre = Fraction(*st_pre_tick["decay_acc"])
        decayed_pre = st_pre_tick["decayed"]

        # Step completion tick: produce() scales first, then finish() applies 1 tick of decay.
        w.step()
        self.assertIn("plow_1", w.players[1].techs)
        st_after = w.harvest.state()["nodes"]

        self.assertEqual(w.nodes[n_prep].amount, 175)
        self.assertEqual(st_after[str(n_prep)]["prep_left"], [1, 1])
        self.assertFalse(st_after[str(n_prep)]["decay_active"])
        self.assertIsNone(st_after[str(n_prep)]["decay_started_tick"])

        expected_scaled = (2 * rem_decay_pre * 175 + 100) // (2 * 100)
        total_acc = acc_pre + Fraction(1, 8)
        whole_decay = int(total_acc)
        self.assertEqual(st_after[str(n_decay)]["decay_started_tick"], decay_started_tick)
        self.assertTrue(st_after[str(n_decay)]["decay_active"])
        self.assertEqual(st_after[str(n_decay)]["decayed"], decayed_pre + whole_decay)
        self.assertEqual(Fraction(*st_after[str(n_decay)]["decay_acc"]), total_acc - whole_decay)
        self.assertEqual(w.nodes[n_decay].amount, expected_scaled - whole_decay)
        audit(w)
        self.assertTrue(summarize(w)["reconciliation"]["ok"])

    def test_preserves_growth_ripe_state_and_save_reload_after_upgrade(self):
        rules = _rules_with_farm_techs(farm_base=100, food_rate=10.0)
        cfg = _harvest_cfg(
            scale=True,
            source_overrides={
                "farm": {
                    "growth": {"rate": 2.0, "capacity": 50, "initial": 5},
                }
            },
        )
        w = World(
            Grid.plain(24, 16),
            [Slot(1, stock=(200, 200, 0, 0))],
            rules=rules,
            hz=4,
            limit_s=120,
            systems={"harvest": {**cfg, "farm_sources": {"farm": "farm"}}},
        )
        w.spawn(1, "town_center", (5, 8))
        mill = w.spawn(1, "mill", (9, 8))
        farm = w.spawn(1, "farm", (14, 8))
        v = w.spawn(1, "villager", (14.0, 8.0))
        nid = w.units[farm].resource_id

        # Harvest down to 20 remaining, then idle until all 20 are ripe.
        w.issue({1: [Order(v, "gather", w.resource_handle(1, nid))]})
        while w.nodes[nid].amount > 20:
            w.step()
        w.issue({1: [Order(v, "idle")]})
        self.assertEqual(w.nodes[nid].amount, 20)
        for _ in range(44):
            w.step()
        ripe_before = w.harvest.state()["nodes"][str(nid)]["ripe"]
        self.assertEqual(Fraction(ripe_before[1], ripe_before[2]), 20)

        # Complete plow_1 (100 -> 175): remaining scales 20 -> 35 (+15); ripe is NOT reset.
        w.issue({1: [Order(mill, "research", item="plow_1")]})
        for _ in range(7):
            w.step()
        w.step()
        self.assertIn("plow_1", w.players[1].techs)
        self.assertEqual(w.nodes[nid].amount, 35)
        ripe_at_upgrade = w.harvest.state()["nodes"][str(nid)]["ripe"]
        # Ripe grew by 1 tick (0.5) on the upgrade tick from 20 -> 20.5 (never reset to initial=5).
        self.assertEqual(Fraction(ripe_at_upgrade[1], ripe_at_upgrade[2]), Fraction(41, 2))

        # Advance until all 35 are ripe (> pre-upgrade remaining 20) and test Harvest state round-trip!
        for _ in range(40):
            w.step()
        st = w.harvest.state()
        self.assertEqual(Fraction(st["nodes"][str(nid)]["ripe"][1], st["nodes"][str(nid)]["ripe"][2]), 35)
        restored = Harvest.from_state(cfg, json.loads(json.dumps(st)))
        self.assertEqual(restored.checksum(), w.harvest.checksum())
        restored.audit(w)
        audit(w)
        self.assertTrue(summarize(w)["reconciliation"]["ok"])

    def test_multiple_sequential_upgrades_and_second_renewable_supply(self):
        fish_trap_spec = {
            "hp": 100,
            "footprint": 1,
            "medium": "water",
            "cost": [0, 100, 0, 0],
            "seconds": 2.0,
            "requires": ["dock"],
        }
        rules = _rules_with_farm_techs(
            farm_base=175,
            food_rate=4.0,
            extra_types={"fish_trap": fish_trap_spec},
            extra_supplies={"fish_trap": ["food", 200]},
            techs={
                "nets_1": {
                    "producer": "dock",
                    "age": 1,
                    "seconds": 1.0,
                    "cost": [50, 50, 0, 0],
                    "supplies": {"fish_trap": 100},
                }
            },
        )
        cfg = _harvest_cfg(scale=True)
        w = World(
            Grid.plain(32, 20, water_y=12),
            [Slot(1, stock=(400, 400, 0, 0))],
            rules=rules,
            hz=4,
            limit_s=180,
            systems={"harvest": {**cfg, "farm_sources": {"farm": "farm", "fish_trap": "deep_fish"}}},
        )
        w.spawn(1, "town_center", (5, 6))
        mill = w.spawn(1, "mill", (10, 6))
        dock = w.spawn(1, "dock", (5.5, 13.5))
        farm = w.spawn(1, "farm", (14, 6))
        trap = w.spawn(1, "fish_trap", (10.5, 14.5))
        v = w.spawn(1, "villager", (14.0, 6.0))
        n_farm = w.units[farm].resource_id
        n_trap = w.units[trap].resource_id

        # Harvest farm down to 100 remaining, then idle villager.
        w.issue({1: [Order(v, "gather", w.resource_handle(1, n_farm))]})
        while w.nodes[n_farm].amount > 100:
            w.step()
        w.issue({1: [Order(v, "idle")]})
        self.assertEqual(w.nodes[n_farm].amount, 100)

        # Upgrade 1: plow_1 (farm 175 -> 250). Farm 100 -> 143 (+43); fish_trap untouched at 200.
        w.issue({1: [Order(mill, "research", item="plow_1")]})
        while "plow_1" not in w.players[1].techs:
            w.step()
        self.assertEqual(w.nodes[n_farm].amount, 143)
        self.assertEqual(w.nodes[n_trap].amount, 200)

        # Harvest farm down to 100 remaining again (collected 43 more).
        w.issue({1: [Order(v, "gather", w.resource_handle(1, n_farm))]})
        while w.nodes[n_farm].amount > 100:
            w.step()
        w.issue({1: [Order(v, "idle")]})
        self.assertEqual(w.nodes[n_farm].amount, 100)

        # Upgrade 2: plow_2 (farm 250 -> 375). Farm 100 -> 150 (+50); total upgraded = 93.
        w.issue({1: [Order(mill, "research", item="plow_2")]})
        while "plow_2" not in w.players[1].techs:
            w.step()
        self.assertEqual(w.nodes[n_farm].amount, 150)
        self.assertEqual(w.nodes[n_trap].amount, 200)
        self.assertEqual(w.harvest.state()["nodes"][str(n_farm)]["upgraded"], 93)

        # Upgrade 3: nets_1 (fish_trap 200 -> 300). Only fish_trap scales (200 -> 300); farm stays 150.
        w.issue({1: [Order(dock, "research", item="nets_1")]})
        while "nets_1" not in w.players[1].techs:
            w.step()
        self.assertEqual(w.nodes[n_farm].amount, 150)
        self.assertEqual(w.nodes[n_trap].amount, 300)
        self.assertEqual(w.harvest.state()["nodes"][str(n_trap)]["upgraded"], 100)
        self.assertEqual(len(_upgrade_events(w)), 3)

        # Drain farm completely and verify full conservation & accounting.
        w.issue({1: [Order(v, "gather", w.resource_handle(1, n_farm))]})
        while w.nodes[n_farm].amount > 0 or w.units[v].cargo > 0:
            w.step()
        st_farm = w.harvest.state()["nodes"][str(n_farm)]
        self.assertEqual(st_farm["initial_amount"] + st_farm["upgraded"], 175 + 93)
        self.assertEqual(st_farm["collected"], 175 + 93)
        audit(w)
        report = summarize(w)
        self.assertTrue(report["reconciliation"]["ok"], report["reconciliation"]["errors"])

    def test_other_players_allied_and_enemy_farms_untouched_and_fog_safe(self):
        # Asymmetric 2v1: seats 1 & 2 (team 1) vs seat 3 (solo enemy).
        rules = _rules_with_farm_techs(farm_base=175)
        w = World(
            Grid.plain(48, 20),
            [
                Slot(1, team=1, stock=(200, 200, 0, 0)),
                Slot(2, team=1, stock=(200, 200, 0, 0)),
                Slot(3, stock=(200, 200, 0, 0)),
            ],
            rules=rules,
            hz=4,
            limit_s=60,
            systems={"harvest": {**_harvest_cfg(scale=True), "farm_sources": {"farm": "farm"}}},
        )
        mill1 = w.spawn(1, "mill", (6, 6))
        f1 = w.spawn(1, "farm", (10, 6))
        f2 = w.spawn(2, "farm", (10, 14))
        f3 = w.spawn(3, "farm", (40, 10))
        n1 = w.units[f1].resource_id
        n2 = w.units[f2].resource_id
        n3 = w.units[f3].resource_id

        obs3_before = w.observe(3)
        w.issue({1: [Order(mill1, "research", item="plow_1")]})
        w.advance(until=3.0)

        self.assertEqual(w.nodes[n1].amount, 250)
        self.assertEqual(w.nodes[n2].amount, 175)  # ally farm untouched
        self.assertEqual(w.nodes[n3].amount, 175)  # enemy farm untouched
        evs = _upgrade_events(w)
        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[0]["owner"], 1)
        self.assertEqual(evs[0]["actor"], n1)

        # Enemy in fog of war learns nothing about seat 1's farm or its upgrade (only its own farm's last_seen_tick advances).
        obs3_after = w.observe(3)
        self.assertEqual(tuple(r[:5] for r in obs3_after.resources), tuple(r[:5] for r in obs3_before.resources))
        self.assertEqual(obs3_after.harvest_sources, obs3_before.harvest_sources)
        audit(w)
        self.assertTrue(summarize(w)["reconciliation"]["ok"])

    def test_post_upgrade_new_foundation_and_reseeded_farms_no_double_bonus(self):
        rules = _rules_with_farm_techs(farm_base=175, farm_seconds=4.0, food_rate=10.0)
        w = World(
            Grid.plain(32, 20),
            [Slot(1, stock=(300, 400, 0, 0))],
            rules=rules,
            hz=4,
            limit_s=600,
            systems={"harvest": {**_harvest_cfg(scale=True), "farm_sources": {"farm": "farm"}}},
        )
        w.spawn(1, "town_center", (5, 8))
        mill = w.spawn(1, "mill", (9, 8))
        f_existing = w.spawn(1, "farm", (13, 6))
        f_renewing = w.spawn(1, "farm", (13, 12))
        n_existing = w.units[f_existing].resource_id
        n_renewing = w.units[f_renewing].resource_id

        v_build = w.spawn(1, "villager", (17.5, 6.0))
        v_renew = w.spawn(1, "villager", (13.0, 12.0))
        v_after = w.spawn(1, "villager", (17.5, 12.0))

        # Empty f_renewing completely first.
        w.issue({1: [Order(v_renew, "gather", w.resource_handle(1, n_renewing))]})
        while w.nodes[n_renewing].amount > 0 or w.units[v_renew].cargo > 0:
            w.step()
        self.assertEqual(w.nodes[n_renewing].amount, 0)

        # Start simultaneously: plow_1 (2s), new foundation (4s), renewing f_renewing (4s).
        receipts = w.issue({1: [
            Order(mill, "research", item="plow_1"),
            Order(v_build, "build", point=(19, 6), item="farm"),
            Order(v_renew, "renew", f_renewing),
        ]})
        self.assertFalse(any(r[2] for r in receipts), receipts)
        f_foundation = next(u.id for u in w.units.values() if u.kind == "farm" and u.id not in (f_existing, f_renewing))

        while "plow_1" not in w.players[1].techs:
            w.step()
        self.assertEqual(w.nodes[n_existing].amount, 250)
        self.assertEqual(w.nodes[n_renewing].amount, 0)
        self.assertTrue(w.units[f_renewing].renewing)
        self.assertEqual(w.units[f_foundation].resource_id, 0)
        self.assertEqual(len(_upgrade_events(w)), 1)

        while w.units[f_foundation].builders_needed or w.units[f_renewing].builders_needed:
            w.step()
            idle_orders = []
            if not w.units[f_foundation].builders_needed and w.units[v_build].order.verb != "idle":
                idle_orders.append(Order(v_build, "idle"))
            if not w.units[f_renewing].builders_needed and w.units[v_renew].order.verb != "idle":
                idle_orders.append(Order(v_renew, "idle"))
            if idle_orders:
                w.issue({1: idle_orders})

        n_foundation = w.units[f_foundation].resource_id
        st = w.harvest.state()["nodes"]
        self.assertEqual(st[str(n_foundation)]["initial_amount"], 250)
        self.assertEqual(w.nodes[n_foundation].amount + st[str(n_foundation)]["collected"], 250)
        self.assertEqual(w.nodes[n_renewing].amount + st[str(n_renewing)]["collected"] - 175, 250)
        self.assertNotIn("upgraded", st[str(n_foundation)])
        self.assertNotIn("upgraded", st[str(n_renewing)])
        self.assertEqual(st[str(n_renewing)]["renewed"], 250)

        # Build another brand-new farm AFTER tech completion -> gets 250 once.
        self.assertEqual(w.issue({1: [Order(v_after, "build", point=(19, 12), item="farm")]})[0][2], "")
        f_after = next(
            u.id for u in w.units.values()
            if u.kind == "farm" and u.id not in (f_existing, f_renewing, f_foundation)
        )
        while w.units[f_after].builders_needed:
            w.step()
        n_after = w.units[f_after].resource_id
        self.assertEqual(w.nodes[n_after].amount, 250)
        self.assertNotIn("upgraded", w.harvest.state()["nodes"][str(n_after)])
        self.assertEqual(len(_upgrade_events(w)), 1)

        # Exhaust f_existing (upgraded 175 -> 250) and reseed -> gets 250 renewed + preserves upgraded=75.
        w.issue({1: [Order(v_build, "gather", w.resource_handle(1, n_existing))]})
        while w.nodes[n_existing].amount > 0 or w.units[v_build].cargo > 0:
            w.step()
        self.assertEqual(w.issue({1: [Order(v_build, "renew", f_existing)]})[0][2], "")
        while w.units[f_existing].builders_needed:
            w.step()
        w.issue({1: [Order(v_build, "idle")]})
        self.assertEqual(w.nodes[n_existing].amount, 250)
        st_ex = w.harvest.state()["nodes"][str(n_existing)]
        self.assertEqual(st_ex["initial_amount"], 175)
        self.assertEqual(st_ex["upgraded"], 75)
        self.assertEqual(st_ex["renewed"], 250)
        self.assertEqual(st_ex["collected"], 250)

        audit(w)
        report = summarize(w)
        self.assertTrue(report["reconciliation"]["ok"], report["reconciliation"]["errors"])
        self.assertEqual(report["players"]["1"]["entities"]["summary"]["renewed"], 2)

    def test_mid_research_session_save_load_old_save_compat_and_accounting(self):
        rules = _rules_with_farm_techs(farm_base=175, food_rate=4.0)
        harvest_settings = {**_harvest_cfg(scale=True), "farm_sources": {"farm": "farm"}}
        scenario = {
            "schema": "sim.scenario.v1",
            "seed": 7,
            "hz": 4,
            "limit_s": 120,
            "map": {"width": 24, "height": 16},
            "systems": {"harvest": harvest_settings},
            "slots": [
                {"id": 1, "stock": [200, 200, 0, 0]},
                {"id": 2, "stock": [200, 200, 0, 0]},
            ],
            "units": [
                {"label": "tc1", "owner": 1, "kind": "town_center", "pos": [5, 8]},
                {"label": "mill1", "owner": 1, "kind": "mill", "pos": [10, 8]},
                {"label": "farm1", "owner": 1, "kind": "farm", "pos": [14, 8]},
                {"label": "v1", "owner": 1, "kind": "villager", "pos": [14.0, 8.0]},
                {"label": "farm2", "owner": 2, "kind": "farm", "pos": [20, 8]},
            ],
        }

        s = Session.scenario(scenario, rules=rules, manual=[1, 2])
        farm1_id = next(u.id for u in s._world.units.values() if u.owner == 1 and u.kind == "farm")
        mill1_id = next(u.id for u in s._world.units.values() if u.owner == 1 and u.kind == "mill")
        v1_id = next(u.id for u in s._world.units.values() if u.owner == 1 and u.kind == "villager")
        n_farm1 = s._world.units[farm1_id].resource_id
        n_farm2 = next(u.resource_id for u in s._world.units.values() if u.owner == 2 and u.kind == "farm")

        # Gather farm1 for 5 seconds (~20 food collected + delivered).
        h_farm1 = s._world.resource_handle(1, n_farm1)
        s.step({1: [{"actor": v1_id, "verb": "gather", "target": h_farm1}], 2: []}, ticks=20)
        self.assertLess(s._world.nodes[n_farm1].amount, 175)

        # Queue plow_1 (8 ticks) and advance ONLY 4 ticks (mid-research).
        s.step({1: [{"actor": mill1_id, "verb": "research", "item": "plow_1"}], 2: []}, ticks=4)
        self.assertNotIn("plow_1", s._world.players[1].techs)
        self.assertEqual(len(s._world.units[mill1_id].queue), 1)

        # Save mid-research, reload via Session.loads, and step both past completion.
        blob = s.dumps()
        reloaded = Session.loads(blob, expected=s.checksum)
        self.assertEqual(reloaded.checksum, s.checksum)
        reloaded.control(manual=(1, 2))

        for _ in range(8):
            s.step({1: [], 2: []}, ticks=4)
            reloaded.step({1: [], 2: []}, ticks=4)
        self.assertEqual(reloaded.checksum, s.checksum)

        for sess in (s, reloaded):
            w = sess._world
            self.assertIn("plow_1", w.players[1].techs)
            self.assertEqual(w.nodes[n_farm2].amount, 175)
            evs = _upgrade_events(w)
            self.assertEqual(len(evs), 1)
            self.assertEqual(evs[0]["owner"], 1)
            self.assertEqual(evs[0]["actor"], n_farm1)
            self.assertGreater(evs[0]["added"], 0)
            audit(w)
            rep = summarize(w)
            self.assertTrue(rep["reconciliation"]["ok"], rep["reconciliation"]["errors"])
            econ1 = rep["players"]["1"]["economy"]
            self.assertTrue(econ1["balanced"])
            self.assertEqual(econ1["stock_diff"]["total"], 0)
            self.assertEqual(econ1["cargo_diff"]["total"], 0)
            self.assertEqual(econ1["spent_by_category"]["research"]["food"], 75)
            self.assertEqual(econ1["spent_by_category"]["research"]["wood"], 75)

        # Harvest state JSON round-trip AFTER upgrade (with upgraded > 0) + invalid upgraded checks.
        after_state = s._world.harvest.state()
        self.assertIn("upgraded", after_state["nodes"][str(n_farm1)])
        self.assertGreater(after_state["nodes"][str(n_farm1)]["upgraded"], 0)
        restored_h = Harvest.from_state(_harvest_cfg(scale=True), json.loads(json.dumps(after_state)))
        self.assertEqual(restored_h.checksum(), s._world.harvest.checksum())
        restored_h.audit(s._world)

        for bad_up in (-1, True, False, 1.5, "5", None):
            with self.subTest(bad_upgraded=bad_up):
                corrupt = deepcopy(after_state)
                corrupt["nodes"][str(n_farm1)]["upgraded"] = bad_up
                self.assertRaises(ValueError, Harvest.from_state, _harvest_cfg(scale=True), corrupt)

        unknown_key_state = deepcopy(after_state)
        unknown_key_state["nodes"][str(n_farm1)]["extra_field"] = 1
        self.assertRaises(ValueError, Harvest.from_state, _harvest_cfg(scale=True), unknown_key_state)

        # Old-save compatibility: state dict without `upgraded` loads cleanly on both old and enabled configs.
        legacy_node_state = deepcopy(after_state)
        del legacy_node_state["nodes"][str(n_farm1)]["upgraded"]
        h_enabled_old = Harvest.from_state(_harvest_cfg(scale=True), legacy_node_state)
        self.assertNotIn("upgraded", h_enabled_old.state()["nodes"][str(n_farm1)])

        old_cfg = default_config()
        h_old = Harvest(old_cfg)
        w_old = World(Grid.plain(16, 16), [Slot(1)], rules=rules, hz=4)
        f_old = w_old.spawn(1, "farm", (8, 8))
        n_old = w_old.units[f_old].resource_id
        h_old.register(w_old, w_old.nodes[n_old], "farm")
        old_saved = json.loads(json.dumps(h_old.state()))
        self.assertNotIn("upgraded", old_saved["nodes"][str(n_old)])
        h_old_reloaded = Harvest.from_state(old_cfg, old_saved)
        self.assertEqual(h_old_reloaded.state(), old_saved)
        self.assertEqual(h_old_reloaded.checksum(), h_old.checksum())
        h_old_reloaded.audit(w_old)


if __name__ == "__main__":
    unittest.main()
