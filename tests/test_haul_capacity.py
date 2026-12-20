"""Regression tests for per-source gatherer_capacities and farm auto-gather work resets."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from sim import Grid, Order, Rules, Slot, World, reset
from sim.economy import audit
from sim.harvest import Harvest, MICRO, default_config
from sim.model import Node
from sim.session import Session


def _cfg_with_capacities(caps: dict[str, dict[str, int]] | None = None, **overrides) -> dict:
    cfg = default_config()
    for src, mapping in (caps or {}).items():
        cfg["sources"][src]["gatherer_capacities"] = dict(mapping)
    for src, patch in overrides.items():
        cfg["sources"][src].update(patch)
    return cfg


class GathererCapacityConfigTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = Rules.load()

    def test_old_config_export_and_fingerprint_unchanged(self):
        base_cfg = default_config()
        h_plain = Harvest(base_cfg)
        self.assertNotIn("gatherer_capacities", h_plain.export()["sources"]["hunt"])

        empty_cfg = deepcopy(base_cfg)
        empty_cfg["sources"]["hunt"]["gatherer_capacities"] = {}
        empty_cfg["sources"]["berry"]["gatherer_capacities"] = None
        h_empty = Harvest(empty_cfg)
        self.assertEqual(h_empty.export(), h_plain.export())
        self.assertEqual(h_empty.fingerprint, h_plain.fingerprint)

        cap_cfg = _cfg_with_capacities({"hunt": {"villager": 24}})
        h_cap = Harvest(cap_cfg)
        self.assertNotEqual(h_cap.fingerprint, h_plain.fingerprint)
        self.assertEqual(h_cap.export()["sources"]["hunt"]["gatherer_capacities"], {"villager": 24})

        # Input/export mutation isolation and JSON file round-trip.
        cap_cfg["sources"]["hunt"]["gatherer_capacities"]["villager"] = 999
        exported = h_cap.export()
        exported["sources"]["hunt"]["gatherer_capacities"]["villager"] = 888
        self.assertEqual(h_cap.sources["hunt"].gatherer_capacities, (("villager", 24),))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "harvest_cap.json"
            path.write_text(json.dumps(h_cap.export()), encoding="utf8")
            reloaded = Harvest.load(path)
        self.assertEqual(reloaded.export(), h_cap.export())
        self.assertEqual(reloaded.fingerprint, h_cap.fingerprint)

    def test_gatherer_capacities_validation_and_capacity_method(self):
        bad_entries = [
            {"villager": True},
            {"villager": False},
            {"villager": 0},
            {"villager": -3},
            {"villager": 12.0},
            {"villager": "12"},
            {"villager": None},
            {"": 12},
            {1: 12},
            {"fishing_ship": 20},  # disallowed by hunt.gatherers = ["villager"]
            [12],
            12,
        ]
        for bad in bad_entries:
            with self.subTest(bad=bad):
                cfg = default_config()
                cfg["sources"]["hunt"]["gatherer_capacities"] = bad
                self.assertRaises(ValueError, Harvest, cfg)

        cfg = _cfg_with_capacities({
            "hunt": {"villager": 25},
            "shore_fish": {"villager": 7},
        })
        w = World(Grid.plain(24, 18, water_y=12), [Slot(1)], rules=self.rules, hz=4,
                  systems={"harvest": cfg})
        v = w.spawn(1, "villager", (6.5, 6.5))
        ship = w.spawn(1, "fishing_ship", (6.5, 14.5))
        n_hunt = w.resource("food", (7.5, 6.5), 60, source="hunt")
        n_shore = w.resource("food", (7.5, 13.5), 60, medium="water", source="shore_fish")
        n_plain = w.resource("food", (9.5, 6.5), 60)

        h = w.harvest
        cap_v_hunt = h.capacity(w.units[v], w.nodes[n_hunt], 10)
        self.assertIs(type(cap_v_hunt), int)
        self.assertEqual(cap_v_hunt, 25)
        # Missing unit kind in gatherer_capacities falls back to base.
        self.assertEqual(h.capacity(w.units[ship], w.nodes[n_shore], 15), 15)
        self.assertEqual(h.capacity(w.units[v], w.nodes[n_shore], 10), 7)
        # Unregistered node falls back to base.
        self.assertEqual(h.capacity(w.units[v], w.nodes[n_plain], 10), 10)

        for bad_base in (0, -1, True, False, 10.0, "10", None):
            with self.subTest(bad_base=bad_base):
                self.assertRaises(ValueError, h.capacity, w.units[v], w.nodes[n_hunt], bad_base)
        self.assertRaises(ValueError, h.capacity, w.units[v], n_hunt, 10)
        self.assertRaises(ValueError, h.capacity, w.units[v], Node(-999, "food", (1, 1), 10, "land"), 0)


class GathererCapacityRuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = Rules.load()

    def test_higher_capacity_haul_and_one_tick_delivery_contract(self):
        # Fast food rate so trips finish quickly while keeping synthetic test numbers.
        rules_data = self.rules.export()
        rules_data["rates"]["food"] = 2.0
        fast_rules = Rules.from_dict(rules_data)

        cfg = _cfg_with_capacities(
            {"hunt": {"villager": 16}},
            hunt={"prep_seconds": 0, "rate_multiplier": 1.0, "decay_start": "none", "decay_rate": 0},
        )
        w = World(Grid.plain(24, 16), [Slot(1)], rules=fast_rules, hz=4, limit_s=100,
                  systems={"harvest": cfg})
        w.spawn(1, "town_center", (6, 8))
        # Adjacent to both TC (sep <= 0.85) and hunt node (dist <= 1.0) to observe exact tick contract.
        v = w.spawn(1, "villager", (8.2, 8.0))
        n_hunt = w.resource("food", (8.8, 8.0), 40, source="hunt")
        w.issue({1: [Order(v, "gather", w.resource_handle(1, n_hunt))]})

        # Collects past default villager capacity (10) up to 16 without delivering early.
        while w.units[v].cargo < 16:
            w.step()
            self.assertEqual(w.players[1].stock[0], 0)
        self.assertEqual(w.units[v].cargo, 16)
        self.assertEqual(w.counts["delivery"], 0)
        self.assertEqual(w.nodes[n_hunt].amount, 24)

        # Delivery takes the next tick (existing 1-tick delivery contract unchanged).
        w.step()
        self.assertEqual(w.players[1].stock[0], 16)
        self.assertEqual(w.units[v].cargo, 0)
        self.assertEqual(w.counts["delivery"], 1)
        audit(w)

    def test_lower_capacity_caps_single_tick_extraction_and_per_kind_defaults(self):
        rules_data = self.rules.export()
        rules_data["rates"]["food"] = 10.0  # 10 units per 1s tick at hz=1 -> exceeds cap 3 in 1 tick
        fast_rules = Rules.from_dict(rules_data)

        cfg = _cfg_with_capacities({
            "shore_fish": {"villager": 3},  # fishing_ship omitted -> uses unit capacity 15
        }, shore_fish={"rate_multiplier": 1.0, "gatherer_multipliers": {}})
        w = World(Grid.plain(24, 18, water_y=10), [Slot(1)], rules=fast_rules, hz=1, limit_s=60,
                  systems={"harvest": cfg})
        w.spawn(1, "town_center", (5, 7))
        w.spawn(1, "dock", (5.5, 11.5))
        v = w.spawn(1, "villager", (9.5, 9.5))
        ship = w.spawn(1, "fishing_ship", (9.8, 11.0))
        n_shore = w.resource("food", (9.8, 10.3), 40, medium="water", source="shore_fish")
        h_shore = w.resource_handle(1, n_shore)
        w.issue({1: [Order(v, "gather", h_shore), Order(ship, "gather", h_shore)]})

        w.step()
        # Villager capped at 3 in a single tick; ship takes 10 (still below its 15 unit capacity).
        self.assertEqual(w.units[v].cargo, 3)
        self.assertEqual(w.units[ship].cargo, 10)
        w.step()
        # Villager starts returning with 3; ship caps at 15 (taking only 5 more, not 10).
        self.assertTrue(w.units[v].returning)
        self.assertEqual(w.units[v].cargo, 3)
        self.assertEqual(w.units[ship].cargo, 15)
        w.advance(until=20)
        self.assertEqual(w.nodes[n_shore].amount, 0)
        self.assertEqual(w.players[1].stock[0], 40)
        audit(w)

    def test_switch_when_over_or_at_capacity_preserves_and_delivers_excess(self):
        rules_data = self.rules.export()
        rules_data["rates"]["food"] = 2.0
        fast_rules = Rules.from_dict(rules_data)

        cfg = _cfg_with_capacities(
            {"hunt": {"villager": 22}, "berry": {"villager": 6}},
            hunt={"prep_seconds": 0, "rate_multiplier": 1.0, "decay_start": "none", "decay_rate": 0},
            berry={"rate_multiplier": 1.0},
        )
        w = World(Grid.plain(24, 16), [Slot(1)], rules=fast_rules, hz=4, limit_s=120,
                  systems={"harvest": cfg})
        w.spawn(1, "town_center", (6, 8))
        v = w.spawn(1, "villager", (8.2, 8.0))
        n_hunt = w.resource("food", (8.8, 8.0), 50, source="hunt")
        n_berry = w.resource("food", (8.8, 8.4), 30, source="berry")
        n_plain = w.resource("food", (8.8, 7.6), 30)

        h_hunt = w.resource_handle(1, n_hunt)
        h_berry = w.resource_handle(1, n_berry)
        h_plain = w.resource_handle(1, n_plain)

        # 1) Collect 15 food on hunt (cap 22), then switch to lower-cap berry (cap 6, same kind).
        w.issue({1: [Order(v, "gather", h_hunt)]})
        while w.units[v].cargo < 15:
            w.step()
        self.assertEqual(w.units[v].cargo, 15)
        w.issue({1: [Order(v, "gather", h_berry)]})
        # Cargo must NOT be clipped on command or before delivery.
        self.assertEqual(w.units[v].cargo, 15)
        w.step()
        # Adjacent to TC: delivers all 15 without touching berry.
        self.assertEqual(w.players[1].stock[0], 15)
        self.assertEqual(w.units[v].cargo, 0)
        self.assertEqual(w.nodes[n_berry].amount, 30)

        # 2) Collect up to exact berry capacity (6), then switch to higher-cap hunt (cap 22)
        #    before delivering: must keep gathering up to 22 without returning early.
        while w.units[v].cargo < 6:
            w.step()
        self.assertEqual(w.units[v].cargo, 6)
        w.issue({1: [Order(v, "gather", h_hunt)]})
        while w.units[v].cargo < 14:
            w.step()
            self.assertEqual(w.players[1].stock[0], 15)
        self.assertEqual(w.units[v].cargo, 14)

        # 3) Switch from hunt (carrying 14) to UNREGISTERED food node (unit cap 10):
        #    must deliver full 14 first, then collect from plain node up to 10.
        w.issue({1: [Order(v, "gather", h_plain)]})
        w.step()
        self.assertEqual(w.players[1].stock[0], 29)
        self.assertEqual(w.units[v].cargo, 0)
        self.assertEqual(w.nodes[n_plain].amount, 30)
        while w.units[v].cargo < 10:
            w.step()
        self.assertEqual(w.units[v].cargo, 10)
        # Switch at exact capacity (10 == unit cap 10) to berry (cap 6): delivers 10 first.
        w.issue({1: [Order(v, "gather", h_berry)]})
        w.step()
        self.assertEqual(w.players[1].stock[0], 39)
        self.assertEqual(w.units[v].cargo, 0)
        audit(w)

    def test_over_capacity_without_depot_holds_cargo_without_clipping(self):
        rules_data = self.rules.export()
        rules_data["rates"]["food"] = 2.0
        fast_rules = Rules.from_dict(rules_data)

        cfg = _cfg_with_capacities(
            {"hunt": {"villager": 18}, "berry": {"villager": 5}},
            hunt={"prep_seconds": 0, "rate_multiplier": 1.0, "decay_start": "none", "decay_rate": 0},
            berry={"rate_multiplier": 1.0},
        )
        w = World(Grid.plain(20, 14), [Slot(1)], rules=fast_rules, hz=4, limit_s=60,
                  systems={"harvest": cfg})
        v = w.spawn(1, "villager", (8.2, 7.0))
        n_hunt = w.resource("food", (8.8, 7.0), 30, source="hunt")
        n_berry = w.resource("food", (8.8, 7.3), 20, source="berry")
        w.issue({1: [Order(v, "gather", w.resource_handle(1, n_hunt))]})
        while w.units[v].cargo < 12:
            w.step()
        w.issue({1: [Order(v, "gather", w.resource_handle(1, n_berry))]})
        for _ in range(8):
            w.step()
            self.assertEqual(w.units[v].cargo, 12)
            self.assertEqual(w.nodes[n_berry].amount, 20)
        audit(w)

    def test_multiplayer_fork_and_session_roundtrip_with_gatherer_capacities(self):
        scenario = {
            "schema": "sim.scenario.v1",
            "map": {"width": 32, "height": 20},
            "limit_s": 120,
            "slots": [
                {"id": 1, "team": 1},
                {"id": 2, "team": 1},
                {"id": 3},
            ],
            "systems": {
                "harvest": _cfg_with_capacities(
                    {"hunt": {"villager": 18}, "berry": {"villager": 5}},
                    hunt={"prep_seconds": 0.5},
                ),
            },
            "units": [
                {"label": "tc1", "owner": 1, "kind": "town_center", "pos": [5, 5]},
                {"label": "tc2", "owner": 2, "kind": "town_center", "pos": [5, 15]},
                {"label": "tc3", "owner": 3, "kind": "town_center", "pos": [26, 10]},
                {"label": "v1", "owner": 1, "kind": "villager", "pos": [14.5, 9.5]},
                {"label": "v2", "owner": 2, "kind": "villager", "pos": [14.5, 10.5]},
                {"label": "v3", "owner": 3, "kind": "villager", "pos": [15.5, 10.0]},
            ],
            "nodes": [
                {"label": "deer", "kind": "food", "pos": [15.0, 10.0], "amount": 50, "source": "hunt"},
                {"label": "bush", "kind": "food", "pos": [13.5, 10.0], "amount": 30, "source": "berry"},
            ],
            "orders": [
                {"owner": 1, "actor": "v1", "verb": "gather", "target": "deer"},
                {"owner": 2, "actor": "v2", "verb": "gather", "target": "deer"},
                {"owner": 3, "actor": "v3", "verb": "gather", "target": "deer"},
            ],
        }

        # State/fingerprint compatibility and fork parity.
        w = reset(scenario)
        w.advance(until=25)
        h_state = w.harvest.state()
        other_cfg = _cfg_with_capacities({"hunt": {"villager": 19}, "berry": {"villager": 5}},
                                         hunt={"prep_seconds": 0.5})
        self.assertRaises(ValueError, Harvest.from_state, other_cfg, h_state)
        restored_h = Harvest.from_state(scenario["systems"]["harvest"], h_state)
        self.assertEqual(restored_h.checksum(), w.harvest.checksum())

        forked = w.fork()
        for world in (w, forked):
            # Seat 1 switches mid-haul from hunt (cap 18) to berry (cap 5).
            v1 = next(u.id for u in world.units.values() if u.owner == 1 and u.kind == "villager")
            bush_id = next(n.id for n in world.nodes.values() if world.harvest.source(n.id) == "berry")
            world.issue({1: [Order(v1, "gather", world.resource_handle(1, bush_id))]})
            world.advance(until=90)
            audit(world)
        self.assertEqual(w.checksum(), forked.checksum())

        # Session dumps/loads round-trip keeps exact checksum and capacity behavior.
        s = Session.scenario(scenario, manual=[1, 2, 3])
        for _ in range(40):
            s.step({1: [], 2: [], 3: []})
        rebuilt = Session.loads(s.dumps(), expected=s.checksum)
        self.assertEqual(rebuilt.checksum, s.checksum)
        rebuilt.control(manual=(1, 2, 3))
        for _ in range(40):
            s.step({1: [], 2: [], 3: []})
            rebuilt.step({1: [], 2: [], 3: []})
        self.assertEqual(rebuilt.checksum, s.checksum)


class FarmAutoGatherWorkResetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = Rules.load()

    def _custom_rules(self, *, wood_rate=1.0, food_rate=0.4, farm_amount=3, farm_seconds=1.0):
        data = self.rules.export()
        data["rates"]["wood"] = wood_rate
        data["rates"]["food"] = food_rate
        data["supplies"]["farm"] = ["food", farm_amount]
        data["types"]["farm"]["seconds"] = farm_seconds
        return Rules.from_dict(data)

    def test_built_farm_clears_wood_fractional_work_and_preserves_integer_cargo(self):
        # At hz=4: wood_rate=1.0 -> 0.25/tick (3 ticks = 0.75 work, 7 ticks = 1 cargo + 0.75 work).
        # food_rate=0.4 -> 0.10/tick (10 ticks per 1 food; with leaked 0.75 wood work it would take only 3 ticks!).
        rules = self._custom_rules(wood_rate=1.0, food_rate=0.4, farm_amount=10, farm_seconds=1.0)
        w = World(Grid.plain(28, 18), [Slot(1, stock=(0, 200, 0, 0))], rules=rules, hz=4, limit_s=120)
        w.spawn(1, "town_center", (6, 8))
        w.spawn(1, "mill", (3, 14))
        # Adjacent to TC so wood cargo delivery takes 1 tick once built.
        v_with_cargo = w.spawn(1, "villager", (8.2, 8.0))
        v_zero_cargo = w.spawn(1, "villager", (8.2, 11.5))
        tree1 = w.resource("wood", (8.8, 8.0), 50)
        tree2 = w.resource("wood", (8.8, 11.5), 50)

        w.issue({1: [Order(v_with_cargo, "gather", w.resource_handle(1, tree1)),
                     Order(v_zero_cargo, "gather", w.resource_handle(1, tree2))]})
        # 3 ticks: both have 0.75 wood work (3_000_000 micro-units), 0 cargo.
        for _ in range(3):
            w.step()
        self.assertEqual(w.units[v_zero_cargo].work, 3 * MICRO)
        self.assertEqual(w.units[v_zero_cargo].cargo, 0)
        # v_zero_cargo starts building a farm right away; v_with_cargo chops 4 more ticks -> 1 wood cargo + 0.75 work.
        self.assertEqual(
            w.issue({1: [Order(v_zero_cargo, "build", point=(11, 12), item="farm")]})[0][2], "",
        )
        for _ in range(4):
            w.step()
        self.assertEqual(w.units[v_with_cargo].cargo, 1)
        self.assertEqual(w.units[v_with_cargo].cargo_kind, "wood")
        self.assertEqual(w.units[v_with_cargo].work, 3 * MICRO)
        self.assertEqual(
            w.issue({1: [Order(v_with_cargo, "build", point=(11, 7), item="farm")]})[0][2], "",
        )

        # Wait until both farms are finished.
        farms = [u for u in w.units.values() if u.kind == "farm"]
        self.assertEqual(len(farms), 2)
        farm_zero = next(f for f in farms if f.pos == (11, 12))
        farm_cargo = next(f for f in farms if f.pos == (11, 7))
        # Wait until farm_zero finishes, capturing farm_cargo on its exact completion tick too.
        cargo_on_complete = None
        while farm_zero.builders_needed or farm_cargo.builders_needed:
            was_zero_building = bool(farm_zero.builders_needed)
            was_cargo_building = bool(farm_cargo.builders_needed)
            w.step()
            if was_zero_building and not farm_zero.builders_needed:
                self.assertEqual(w.units[v_zero_cargo].order, Order(v_zero_cargo, "gather", farm_zero.resource_id))
                self.assertEqual(w.units[v_zero_cargo].mine, farm_zero.resource_id)
                self.assertEqual(w.units[v_zero_cargo].work, 0)
            if was_cargo_building and not farm_cargo.builders_needed:
                cargo_on_complete = (
                    w.units[v_with_cargo].order,
                    w.units[v_with_cargo].mine,
                    w.units[v_with_cargo].work,
                    w.units[v_with_cargo].cargo,
                    w.units[v_with_cargo].cargo_kind,
                )
        self.assertEqual(
            cargo_on_complete,
            (Order(v_with_cargo, "gather", farm_cargo.resource_id), farm_cargo.resource_id, 0, 1, "wood"),
        )

        # Verify v_zero_cargo does NOT get food after 3 work ticks (needs full 10 ticks at 0.4/s, hz=4).
        # Note: farm_zero may have completed slightly before farm_cargo, so check remaining ticks precisely.
        while hypot_gt_radius(w, v_zero_cargo, farm_zero.resource_id):
            w.step()
            self.assertEqual(w.units[v_zero_cargo].work, 0)
        ticks_done = w.units[v_zero_cargo].work // round(0.4 * MICRO)
        self.assertEqual(w.units[v_zero_cargo].work, ticks_done * round(0.4 * MICRO))
        for _ in range(9 - ticks_done):
            w.step()
            self.assertEqual(w.units[v_zero_cargo].cargo, 0)
        w.step()
        self.assertEqual(w.units[v_zero_cargo].cargo, 1)
        self.assertEqual(w.units[v_zero_cargo].cargo_kind, "food")

        # Integer wood cargo was preserved through building and delivered once auto-gather began.
        w.advance(until=w.time + 15)
        self.assertEqual(w.players[1].stock[1], 200 - 120 + 1)
        self.assertGreater(w.players[1].stock[0] + w.units[v_with_cargo].cargo, 0)

        # Switching v_zero_cargo back to original tree1/tree2 clears food work because u.mine was updated.
        w.units[v_zero_cargo].work = 2 * MICRO
        w.issue({1: [Order(v_zero_cargo, "gather", w.resource_handle(1, tree2))]})
        self.assertEqual(w.units[v_zero_cargo].mine, tree2)
        self.assertEqual(w.units[v_zero_cargo].work, 0)
        audit(w)

    def test_renewed_farm_does_not_inherit_old_crop_or_wood_progress(self):
        # food_rate=0.6 at hz=4 -> 0.15/tick. 1 unit at tick 7 leaves 0.05; 2 units at tick 14 leaves 0.10;
        # 3 units at tick 20 -> 3.00 exact. Use food_rate=0.7 at hz=4 -> 0.175/tick:
        # 1 unit at tick 6 (1.05 -> rem 0.05), 2 units at tick 12 (2.10 -> rem 0.10),
        # 3 units at tick 18 (3.15 -> rem 0.15), wait - use food_rate=1.4 at hz=4 (0.35/tick):
        # 1 unit at tick 3 (1.05 -> rem 0.05), 2 units at tick 6 (2.10 -> rem 0.10),
        # or 1 unit with food_rate=1.75 at hz=4 (0.4375/tick): 3 ticks = 1.3125 -> 1 unit + rem 0.3125!
        # Even simpler: food_rate=1.5 at hz=4 (0.375/tick), farm_amount=1 -> 3 ticks = 1.125 -> 1 unit + 0.125;
        # farm_amount=2 -> 6 ticks = 2.25; farm_amount=1 with food_rate=3.0 at hz=4 (0.75/tick) ->
        # 2 ticks = 1.50 -> 1 unit + 0.50 (2_000_000 micro-units) left over on exhaustion!
        rules = self._custom_rules(wood_rate=1.0, food_rate=3.0, farm_amount=1, farm_seconds=1.0)
        w = World(Grid.plain(28, 18), [Slot(1, stock=(0, 300, 0, 0))], rules=rules, hz=4, limit_s=120)
        w.spawn(1, "town_center", (6, 8))
        w.spawn(1, "mill", (3, 14))
        farm = w.spawn(1, "farm", (11, 8))
        node_id = w.units[farm].resource_id
        v = w.spawn(1, "villager", (9.2, 8.0))

        # 1) Same villager harvests farm until spent, leaving fractional old-crop work (0.50 = 2_000_000).
        w.issue({1: [Order(v, "gather", w.resource_handle(1, node_id))]})
        while w.nodes[node_id].amount:
            w.step()
        self.assertEqual(w.units[v].mine, node_id)
        self.assertEqual(w.units[v].work, 2 * MICRO)
        # Wait for delivery and idle.
        while w.units[v].order.verb != "idle":
            w.step()
        self.assertEqual(w.players[1].stock[0], 1)
        self.assertEqual(w.units[v].work, 2 * MICRO)

        # Renew by the SAME villager (whose u.mine is already node_id!).
        self.assertEqual(w.issue({1: [Order(v, "renew", farm)]})[0][2], "")
        while w.units[farm].renewing:
            w.step()
        self.assertEqual(w.units[v].order, Order(v, "gather", node_id))
        self.assertEqual(w.units[v].mine, node_id)
        self.assertEqual(w.units[v].work, 0)

        # Next food unit MUST take 2 ticks (0.75 + 0.75 = 1.50 >= 1.0), NOT 1 tick (0.50 + 0.75)!
        w.step()
        self.assertEqual(w.units[v].cargo, 0)
        self.assertEqual(w.nodes[node_id].amount, 1)
        w.step()
        self.assertEqual(w.units[v].cargo, 1)
        self.assertEqual(w.nodes[node_id].amount, 0)

        # Wait until v delivers & idles again (v.work == 2 * MICRO, v.mine == node_id).
        while w.units[v].order.verb != "idle":
            w.step()
        self.assertEqual(w.units[v].work, 2 * MICRO)

        # 2) Different villager b with wood cargo + wood work renews the farm:
        #    b clears wood work & delivers wood cargo; v's stale old-crop work is also cleared.
        b = w.spawn(1, "villager", (8.2, 9.5))
        tree = w.resource("wood", (8.8, 9.5), 40)
        w.issue({1: [Order(b, "gather", w.resource_handle(1, tree))]})
        for _ in range(7):  # 1 wood cargo + 0.75 wood work
            w.step()
        self.assertEqual(w.units[b].cargo, 1)
        self.assertEqual(w.units[b].cargo_kind, "wood")
        self.assertEqual(w.units[b].work, 3 * MICRO)
        self.assertEqual(w.issue({1: [Order(b, "renew", farm)]})[0][2], "")
        while w.units[farm].renewing:
            w.step()
        self.assertEqual(w.units[b].mine, node_id)
        self.assertEqual(w.units[b].work, 0)
        self.assertEqual(w.units[b].cargo, 1)
        self.assertEqual(w.units[b].cargo_kind, "wood")
        # Previous farmer v also had its old-crop work cleared so reassigning v won't inherit old crop.
        self.assertEqual(w.units[v].work, 0)
        self.assertEqual(w.units[v].mine, 0)

        # Switch b idle and send v back to the renewed farm: v starts from 0 work (needs 2 ticks).
        w.issue({1: [Order(b, "idle"), Order(v, "gather", w.resource_handle(1, node_id))]})
        self.assertEqual(w.units[v].work, 0)
        while hypot_gt_radius(w, v, node_id):
            w.step()
        w.step()
        self.assertEqual(w.units[v].cargo, 0)
        w.step()
        self.assertEqual(w.units[v].cargo, 1)
        audit(w)

    def test_unswitched_resume_and_illegal_commands_preserve_work_and_semantics(self):
        rules = self._custom_rules(wood_rate=1.0, food_rate=0.4, farm_amount=10, farm_seconds=1.0)
        w = World(Grid.plain(24, 16), [Slot(1, stock=(0, 200, 0, 0))], rules=rules, hz=4, limit_s=120)
        w.spawn(1, "town_center", (5, 8))
        farm = w.spawn(1, "farm", (13, 8))
        v = w.spawn(1, "villager", (8.2, 8.0))
        v2 = w.spawn(1, "villager", (13.0, 8.0))
        tree = w.resource("wood", (8.8, 8.0), 40)
        h_tree = w.resource_handle(1, tree)
        h_farm = w.resource_handle(1, w.units[farm].resource_id)

        # Build up 0.75 wood work on tree, then issue illegal gather commands (field_busy, unknown_resource).
        w.issue({1: [Order(v, "gather", h_tree), Order(v2, "gather", h_farm)]})
        for _ in range(3):
            w.step()
        self.assertEqual(w.units[v].mine, tree)
        self.assertEqual(w.units[v].work, 3 * MICRO)
        self.assertEqual(w.issue({1: [Order(v, "gather", h_farm)]})[0][2], "field_busy")
        self.assertEqual(w.issue({1: [Order(v, "gather", -999)]})[0][2], "unknown_resource")
        self.assertEqual(w.units[v].mine, tree)
        self.assertEqual(w.units[v].work, 3 * MICRO)

        # Interrupt via idle, then resume the SAME node -> fractional work is preserved (1 tick finishes 1 wood).
        w.issue({1: [Order(v, "idle")]})
        w.step()
        self.assertEqual(w.units[v].work, 3 * MICRO)
        w.issue({1: [Order(v, "gather", h_tree)]})
        self.assertEqual(w.units[v].work, 3 * MICRO)
        w.step()
        self.assertEqual(w.units[v].cargo, 1)
        self.assertEqual(w.units[v].work, 0)
        audit(w)

    def test_combined_high_cap_hunt_to_built_farm_delivers_excess_and_resets_work(self):
        rules = self._custom_rules(wood_rate=1.0, food_rate=2.0, farm_amount=20, farm_seconds=1.0)
        cfg = _cfg_with_capacities(
            {"hunt": {"villager": 20}, "farm": {"villager": 6}},
            hunt={"prep_seconds": 0, "rate_multiplier": 1.0, "decay_start": "none", "decay_rate": 0},
        )
        w = World(Grid.plain(28, 18), [Slot(1, stock=(0, 200, 0, 0))], rules=rules, hz=4, limit_s=120,
                  systems={"harvest": {**cfg, "farm_sources": {"farm": "farm"}}})
        w.spawn(1, "town_center", (6, 8))
        w.spawn(1, "mill", (3, 14))
        v = w.spawn(1, "villager", (8.2, 8.0))
        n_hunt = w.resource("food", (8.8, 8.0), 40, source="hunt")
        w.issue({1: [Order(v, "gather", w.resource_handle(1, n_hunt))]})
        # 29 ticks at 2.0/s, hz=4 (0.5/tick) -> 14 food cargo + 0.5 (2_000_000) fractional hunt work.
        for _ in range(29):
            w.step()
        self.assertEqual(w.units[v].cargo, 14)
        self.assertEqual(w.units[v].work, 2 * MICRO)

        self.assertEqual(w.issue({1: [Order(v, "build", point=(11, 8), item="farm")]})[0][2], "")
        farm = next(u for u in w.units.values() if u.kind == "farm")
        while farm.builders_needed:
            w.step()
        self.assertEqual(w.units[v].mine, farm.resource_id)
        self.assertEqual(w.units[v].work, 0)
        self.assertEqual(w.units[v].cargo, 14)

        # Auto-gather on farm (cap 6) sees 14 >= 6 -> delivers all 14 food first, then harvests up to 6.
        while w.players[1].stock[0] < 14:
            w.step()
            self.assertEqual(w.nodes[farm.resource_id].amount, 20)
        self.assertEqual(w.players[1].stock[0], 14)
        while w.units[v].cargo < 6:
            w.step()
        self.assertEqual(w.units[v].cargo, 6)
        w.advance(until=w.time + 10)
        self.assertGreaterEqual(w.players[1].stock[0], 20)
        audit(w)


def hypot_gt_radius(w: World, uid: int, node_id: int) -> bool:
    u = w.units[uid]
    n = w.nodes[node_id]
    radius = 1 + (w.spec(w.units[n.farm]).footprint / 2 if n.farm in w.units else 0)
    return ((u.x - n.pos[0]) ** 2 + (u.y - n.pos[1]) ** 2) ** 0.5 > radius + 1e-8


if __name__ == "__main__":
    unittest.main()
