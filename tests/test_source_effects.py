"""Synthetic tests for per-source worker_effects (worker kind, civilization, technology)."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.economy import audit
from sim.harvest import Harvest, MICRO, SourceSpec, WorkerEffects, WorkerModifier, default_config
from sim.match import openings
from sim.session import Session
from sim.settlement import Decisions, Governor, _gather_capacity


def _rules_with(
    *,
    rates: dict[str, float] | None = None,
    civs: dict[str, dict] | None = None,
    techs: dict[str, dict] | None = None,
) -> Rules:
    data = Rules.load().export()
    data["label"] = "synthetic-source-effects"
    if rates:
        data["rates"].update(rates)
    if civs:
        data["civilizations"] = civs
    for name, row in (techs or {}).items():
        data["techs"][name] = row
    return Rules.from_dict(data)


def _cfg(**source_patches: dict) -> dict:
    cfg = default_config()
    for name, patch in source_patches.items():
        if name in cfg["sources"]:
            cfg["sources"][name].update(patch)
        else:
            cfg["sources"][name] = dict(patch)
    return cfg


class ConfigValidationAndCompatTests(unittest.TestCase):
    def test_no_worker_effects_preserves_export_fingerprint_and_state(self):
        base_cfg = default_config()
        h_plain = Harvest(base_cfg)
        self.assertNotIn("worker_effects", h_plain.export()["sources"]["hunt"])

        empty_cfg = deepcopy(base_cfg)
        empty_cfg["sources"]["hunt"]["worker_effects"] = {}
        empty_cfg["sources"]["berry"]["worker_effects"] = None
        h_empty = Harvest(empty_cfg)
        self.assertEqual(h_empty.export(), h_plain.export())
        self.assertEqual(h_empty.fingerprint, h_plain.fingerprint)
        self.assertEqual(Harvest.from_state(empty_cfg, h_plain.state()).checksum(), h_plain.checksum())

        fx_cfg = _cfg(
            hunt={
                "gatherer_capacities": {"villager": 16},
                "worker_effects": {
                    "villager": {
                        "civilizations": {"A": {"rate": 1.25, "add_capacity": 3}},
                        "technologies": {"wheel": {"multiply_capacity": 1.25}},
                    }
                },
            }
        )
        h_fx = Harvest(fx_cfg)
        self.assertNotEqual(h_fx.fingerprint, h_plain.fingerprint)
        exported = h_fx.export()
        self.assertEqual(
            exported["sources"]["hunt"]["worker_effects"],
            {
                "villager": {
                    "civilizations": {"A": {"rate": 1.25, "add_capacity": 3}},
                    "technologies": {"wheel": {"multiply_capacity": 1.25}},
                }
            },
        )
        # Input and export mutation isolation.
        fx_cfg["sources"]["hunt"]["worker_effects"]["villager"]["civilizations"]["A"]["rate"] = 9.0
        exported["sources"]["hunt"]["worker_effects"]["villager"]["technologies"]["wheel"]["multiply_capacity"] = 9.0
        self.assertEqual(h_fx.sources["hunt"].multiplier_for("villager", civ="A"), 1.28 * 1.25)
        self.assertEqual(h_fx.sources["hunt"].capacity_for("villager", 10, civ="A", techs=("wheel",)), 24)

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "harvest_fx.json"
            path.write_text(json.dumps(h_fx.export()), encoding="utf8")
            reloaded = Harvest.load(path)
            self.assertEqual(reloaded.export(), h_fx.export())
            self.assertEqual(reloaded.fingerprint, h_fx.fingerprint)

            dup_path = Path(tmp) / "dup.json"
            dup_text = json.dumps(h_fx.export()).replace(
                '"A": {"rate": 1.25, "add_capacity": 3}',
                '"A": {"rate": 1.25}, "A": {"rate": 1.5}',
            )
            dup_path.write_text(dup_text, encoding="utf8")
            self.assertRaises(ValueError, Harvest.load, dup_path)

    def test_validation_rejects_invalid_values_unknown_duplicates_and_bad_targets(self):
        bad_pos_numbers = [
            True, False, 0, 0.0, -0.0, -1, -0.25,
            float("nan"), float("inf"), float("-inf"),
            "1.25", None, [1.25], 10**400,
        ]
        for bad in bad_pos_numbers:
            with self.subTest(rate=bad):
                cfg = _cfg(hunt={"worker_effects": {"villager": {"civilizations": {"A": {"rate": bad}}}}})
                self.assertRaises(ValueError, Harvest, cfg)
            with self.subTest(multiply_capacity=bad):
                cfg = _cfg(hunt={
                    "gatherer_capacities": {"villager": 15},
                    "worker_effects": {"villager": {"technologies": {"t": {"multiply_capacity": bad}}}},
                })
                self.assertRaises(ValueError, Harvest, cfg)

        bad_add_caps = [True, False, -1, 1.0, 1.5, float("nan"), float("inf"), "3", None]
        for bad in bad_add_caps:
            with self.subTest(add_capacity=bad):
                cfg = _cfg(hunt={
                    "gatherer_capacities": {"villager": 15},
                    "worker_effects": {"villager": {"civilizations": {"A": {"add_capacity": bad}}}},
                })
                self.assertRaises(ValueError, Harvest, cfg)

        # add_capacity = 0 is a valid non-negative integer when gatherer_capacities exists.
        ok_zero = Harvest(_cfg(hunt={
            "gatherer_capacities": {"villager": 15},
            "worker_effects": {"villager": {"civilizations": {"A": {"add_capacity": 0}}}},
        }))
        self.assertEqual(ok_zero.sources["hunt"].capacity_for("villager", 10, civ="A"), 15)

        bad_structures = [
            {"worker_effects": ["villager"]},
            {"worker_effects": {"": {"civilizations": {"A": {"rate": 1.2}}}}},
            {"worker_effects": {1: {"civilizations": {"A": {"rate": 1.2}}}}},
            {"worker_effects": {"villager": {}}},
            {"worker_effects": {"villager": {"civilizations": {}}}},
            {"worker_effects": {"villager": {"civilizations": [], "technologies": {}}}},
            {"worker_effects": {"villager": {"unknown_sec": {"A": {"rate": 1.2}}}}},
            {"worker_effects": {"villager": {"civilizations": {"": {"rate": 1.2}}}}},
            {"worker_effects": {"villager": {"civilizations": {1: {"rate": 1.2}}}}},
            {"worker_effects": {"villager": {"civilizations": {"A": {}}}}},
            {"worker_effects": {"villager": {"civilizations": {"A": {"speed": 1.2}}}}},
            {"worker_effects": {"villager": {"technologies": {"t": {"rate": 1.1, "extra": 2}}}}},
            # Disallowed worker kind not in hunt.gatherers ("villager").
            {"worker_effects": {"fishing_ship": {"civilizations": {"A": {"rate": 1.2}}}}},
            # Capacity change without source gatherer_capacities for that worker kind.
            {"worker_effects": {"villager": {"civilizations": {"A": {"add_capacity": 2}}}}},
            {"worker_effects": {"villager": {"civilizations": {"A": {"add_capacity": 0}}}}},
            {"worker_effects": {"villager": {"technologies": {"t": {"multiply_capacity": 1.0}}}}},
            # Capacity exists for fishing_ship only, not villager.
            {
                "gatherers": ["villager", "fishing_ship"],
                "gatherer_capacities": {"fishing_ship": 20},
                "worker_effects": {"villager": {"civilizations": {"A": {"add_capacity": 2}}}},
            },
        ]
        for patch in bad_structures:
            with self.subTest(patch=patch):
                self.assertRaises(ValueError, Harvest, _cfg(hunt=patch))

        # Duplicate keys in direct dataclass construction are rejected.
        m = WorkerModifier(rate=1.2)
        self.assertRaises(ValueError, WorkerEffects, civilizations=(("A", m), ("A", m)))
        self.assertRaises(ValueError, WorkerEffects, technologies=(("t", m), ("t", m)))
        fx = WorkerEffects(civilizations=(("A", m),))
        self.assertRaises(
            ValueError,
            SourceSpec,
            name="hunt",
            kinds=("food",),
            worker_effects=(("villager", fx), ("villager", fx)),
        )

        # Runtime argument type checks on capacity_for / multiplier_for.
        spec = ok_zero.sources["hunt"]
        self.assertRaises(ValueError, spec.multiplier_for, "villager", civ=1)
        self.assertRaises(ValueError, spec.multiplier_for, "villager", techs="t")
        self.assertRaises(ValueError, spec.multiplier_for, "villager", techs={"t"})
        self.assertRaises(ValueError, spec.capacity_for, "villager", True)
        self.assertRaises(ValueError, spec.capacity_for, "villager", 0)
        self.assertRaises(ValueError, spec.capacity_for, "villager", 10, techs=(1,))

    def test_stepwise_formula_order_dedup_floor_positive_and_default_compat(self):
        cfg = _cfg(
            hunt={
                "rate_multiplier": 1.0,
                "gatherer_multipliers": {"villager": 1.2},
                "gatherer_capacities": {"villager": 10},
                "worker_effects": {
                    "villager": {
                        "civilizations": {
                            "A": {"rate": 1.25, "add_capacity": 4},
                            "tiny": {"multiply_capacity": 0.01},
                            "both": {"multiply_capacity": 1.25, "add_capacity": 3},
                        },
                        "technologies": {
                            "t_add": {"rate": 1.1, "add_capacity": 4},
                            "t_mul": {"rate": 1.5, "multiply_capacity": 1.5},
                            "t_dbl": {"multiply_capacity": 2.0},
                        },
                    }
                },
            },
            berry={
                "rate_multiplier": 0.9,
                "worker_effects": {
                    "villager": {
                        "civilizations": {"A": {"rate": 1.25}},
                        "technologies": {"t_add": {"rate": 1.1}},
                    }
                },
            },
        )
        h = Harvest(cfg)
        hunt = h.sources["hunt"]
        berry = h.sources["berry"]

        # Legacy positional calls remain compatible.
        self.assertAlmostEqual(hunt.multiplier_for("villager"), 1.2)
        self.assertEqual(hunt.capacity_for("villager", 10), 10)
        self.assertEqual(berry.capacity_for("villager", 13), 13)

        # Civ applies before techs: (10 + 4) * 1.5 -> floor(21 + 0.5) = 21 (not 10*1.5+4 = 19).
        self.assertEqual(hunt.capacity_for("villager", 99, civ="A", techs=("t_mul",)), 21)

        # Actual tech research order matters and each tech applies at most once.
        self.assertEqual(hunt.capacity_for("villager", 99, techs=("t_add", "t_mul")), 21)
        self.assertEqual(hunt.capacity_for("villager", 99, techs=("t_mul", "t_add")), 19)
        self.assertEqual(hunt.capacity_for("villager", 99, techs=("t_add", "t_mul", "t_add")), 21)
        self.assertAlmostEqual(
            hunt.multiplier_for("villager", civ="A", techs=("t_add", "t_mul", "t_add")),
            1.2 * 1.25 * 1.1 * 1.5,
        )

        # Single modifier with both factor and delta: floor(10 * 1.25 + 3 + 0.5) = 16.
        self.assertEqual(hunt.capacity_for("villager", 99, civ="both"), 16)

        # Always stays positive (>= 1) at each step.
        self.assertEqual(hunt.capacity_for("villager", 99, civ="tiny"), 1)
        self.assertEqual(hunt.capacity_for("villager", 99, civ="tiny", techs=("t_dbl",)), 2)

        # Rate-only source keeps unit's own base capacity (including unit-level tech upgrades).
        self.assertEqual(berry.capacity_for("villager", 13, civ="A", techs=("t_add",)), 13)
        self.assertAlmostEqual(berry.multiplier_for("villager", civ="A", techs=("t_add",)), 0.9 * 1.25 * 1.1)


class RuntimeHarvestEffectsTests(unittest.TestCase):
    def test_same_worker_different_sources_and_rate_only_preserves_unit_capacity(self):
        rules = _rules_with(
            rates={"food": 0.40},
            civs={"A": {"label": "Civ A"}},
            techs={
                "unit_pack": {
                    "producer": "town_center",
                    "age": 1,
                    "seconds": 0.25,
                    "cost": [0, 0, 0, 0],
                    "effects": [{"targets": ["villager"], "add": {"capacity": 4}, "multiply": {"work_multiplier": 1.2}}],
                },
                "source_wheel": {
                    "producer": "town_center",
                    "age": 1,
                    "seconds": 0.25,
                    "cost": [0, 0, 0, 0],
                },
            },
        )
        cfg = _cfg(
            hunt={
                "prep_seconds": 0,
                "rate_multiplier": 1.0,
                "decay_start": "none",
                "decay_rate": 0,
                "gatherer_capacities": {"villager": 15},
                "worker_effects": {
                    "villager": {
                        "civilizations": {"A": {"rate": 1.25, "add_capacity": 3}},
                        "technologies": {"source_wheel": {"multiply_capacity": 1.25}},
                    }
                },
            },
            berry={
                "rate_multiplier": 1.0,
                "worker_effects": {
                    "villager": {
                        "civilizations": {"A": {"rate": 1.5}},
                    }
                },
            },
        )
        w = World(
            Grid.plain(24, 16),
            [Slot(1, civ="A", techs=("unit_pack", "source_wheel"))],
            rules=rules,
            hz=4,
            limit_s=120,
            systems={"harvest": cfg},
        )
        w.spawn(1, "town_center", (6, 8))
        v_hunt = w.spawn(1, "villager", (8.2, 7.6))
        v_berry = w.spawn(1, "villager", (8.2, 8.4))
        n_hunt = w.resource("food", (8.8, 7.6), 60, source="hunt")
        n_berry = w.resource("food", (8.8, 8.4), 60, source="berry")

        # Harvest.capacity default (w=None) vs world-aware (w=w).
        self.assertEqual(w.harvest.capacity(w.units[v_hunt], w.nodes[n_hunt], 14), 15)
        # Hunt starts from 15 (+3 civ = 18, *1.25 tech = floor(23.0) = 23), NOT double-counting unit_pack (+4).
        self.assertEqual(w.harvest.capacity(w.units[v_hunt], w.nodes[n_hunt], 14, w=w), 23)
        # Berry has rate-only worker_effects -> preserves unit capacity 14 (10 + 4 from unit_pack).
        self.assertEqual(w.harvest.capacity(w.units[v_berry], w.nodes[n_berry], 14, w=w), 14)

        w.issue({1: [
            Order(v_hunt, "gather", w.resource_handle(1, n_hunt)),
            Order(v_berry, "gather", w.resource_handle(1, n_berry)),
        ]})
        w.step()
        # Base = round(0.40 * 1.2 * 1_000_000) = 480_000.
        # Hunt: round(480_000 * 1.25) = 600_000; Berry: round(480_000 * 1.5) = 720_000.
        self.assertEqual(w.units[v_hunt].work, 600_000)
        self.assertEqual(w.units[v_berry].work, 720_000)

        # Verify actual delivery amounts match 23 (hunt) and 14 (berry).
        deliveries: dict[int, list[int]] = {v_hunt: [], v_berry: []}
        for _ in range(200):
            before_hunt = w.units[v_hunt].cargo
            before_berry = w.units[v_berry].cargo
            w.step()
            if before_hunt and w.units[v_hunt].cargo == 0:
                deliveries[v_hunt].append(before_hunt)
            if before_berry and w.units[v_berry].cargo == 0:
                deliveries[v_berry].append(before_berry)
            if deliveries[v_hunt] and deliveries[v_berry]:
                break
        self.assertEqual(deliveries[v_hunt][0], 23)
        self.assertEqual(deliveries[v_berry][0], 14)
        audit(w)

    def test_same_source_different_workers_isolated(self):
        rules = _rules_with(
            rates={"food": 0.40},
            civs={"maritime": {"label": "Maritime"}},
            techs={
                "nets": {"producer": "dock", "age": 1, "seconds": 0.5, "cost": [0, 0, 0, 0]},
            },
        )
        cfg = _cfg(
            shore_fish={
                "rate_multiplier": 1.0,
                "gatherer_multipliers": {"villager": 1.0, "fishing_ship": 1.0},
                "gatherer_capacities": {"villager": 8, "fishing_ship": 12},
                "worker_effects": {
                    "villager": {
                        "civilizations": {"maritime": {"rate": 1.25, "add_capacity": 2}},
                    },
                    "fishing_ship": {
                        "technologies": {"nets": {"rate": 1.5, "multiply_capacity": 1.5}},
                    },
                },
            }
        )
        w = World(
            Grid.plain(24, 18, water_y=10),
            [Slot(1, civ="maritime", techs=("nets",))],
            rules=rules,
            hz=4,
            limit_s=120,
            systems={"harvest": cfg},
        )
        w.spawn(1, "town_center", (6, 7))
        w.spawn(1, "dock", (6.5, 12.5))
        v = w.spawn(1, "villager", (9.5, 9.5))
        ship = w.spawn(1, "fishing_ship", (9.8, 11.0))
        n_shore = w.resource("food", (9.8, 10.3), 80, medium="water", source="shore_fish")
        h_shore = w.resource_handle(1, n_shore)

        self.assertEqual(w.harvest.capacity(w.units[v], w.nodes[n_shore], 10, w=w), 10)
        self.assertEqual(w.harvest.capacity(w.units[ship], w.nodes[n_shore], 15, w=w), 18)

        w.issue({1: [Order(v, "gather", h_shore), Order(ship, "gather", h_shore)]})
        w.step()
        # Villager gets civ 1.25x (500_000); ship gets nets 1.5x (600_000).
        self.assertEqual(w.units[v].work, 500_000)
        self.assertEqual(w.units[ship].work, 600_000)
        audit(w)

    def test_two_civilizations_and_multi_tech_research_order_isolation(self):
        rules = _rules_with(
            rates={"food": 1.0},
            civs={
                "A": {"label": "Civ A"},
                "B": {"label": "Civ B"},
            },
            techs={
                "t_add": {"producer": "town_center", "age": 1, "seconds": 0.5, "cost": [0, 0, 0, 0]},
                "t_mul": {"producer": "town_center", "age": 1, "seconds": 0.5, "cost": [0, 0, 0, 0]},
            },
        )
        cfg = _cfg(
            hunt={
                "prep_seconds": 0,
                "rate_multiplier": 1.0,
                "decay_start": "none",
                "decay_rate": 0,
                "gatherer_capacities": {"villager": 10},
                "worker_effects": {
                    "villager": {
                        "civilizations": {
                            "A": {"rate": 1.2, "add_capacity": 2},
                            "B": {"rate": 0.8, "add_capacity": 0},
                        },
                        "technologies": {
                            "t_add": {"rate": 1.25, "add_capacity": 4},
                            "t_mul": {"rate": 1.5, "multiply_capacity": 1.5},
                        },
                    }
                },
            }
        )
        w = World(
            Grid.plain(36, 20),
            [Slot(1, civ="A"), Slot(2, civ="B"), Slot(3)],
            rules=rules,
            hz=4,
            limit_s=120,
            systems={"harvest": cfg},
        )
        tc1 = w.spawn(1, "town_center", (5, 6))
        tc2 = w.spawn(2, "town_center", (26, 6))
        w.spawn(3, "town_center", (16, 15))
        v1 = w.spawn(1, "villager", (7.2, 6.0))
        v2 = w.spawn(2, "villager", (28.2, 6.0))
        v3 = w.spawn(3, "villager", (18.2, 15.0))
        n1 = w.resource("food", (7.8, 6.0), 100, source="hunt")
        n2 = w.resource("food", (28.8, 6.0), 100, source="hunt")
        n3 = w.resource("food", (18.8, 15.0), 100, source="hunt")

        # Initial civ-only capacities: A=12, B=10, neutral=10.
        self.assertEqual(w.harvest.capacity(w.units[v1], w.nodes[n1], 10, w=w), 12)
        self.assertEqual(w.harvest.capacity(w.units[v2], w.nodes[n2], 10, w=w), 10)
        self.assertEqual(w.harvest.capacity(w.units[v3], w.nodes[n3], 10, w=w), 10)

        # Seat 1 researches t_add then t_mul; Seat 2 researches t_mul then t_add; Seat 3 researches none.
        w.issue({
            1: [Order(tc1, "research", item="t_add"), Order(v1, "gather", w.resource_handle(1, n1))],
            2: [Order(tc2, "research", item="t_mul"), Order(v2, "gather", w.resource_handle(2, n2))],
            3: [Order(v3, "gather", w.resource_handle(3, n3))],
        })
        w.step()
        # Before first tech finishes: work rates reflect civ only (1_200_000, 800_000, 1_000_000).
        self.assertEqual(w.units[v1].work, 1_200_000)
        self.assertEqual(w.units[v2].work, 800_000)
        self.assertEqual(w.units[v3].work, 1_000_000)

        w.step()  # First tech finishes at tick 2 (0.5s * 4hz).
        self.assertEqual(w.players[1].techs, ["t_add"])
        self.assertEqual(w.players[2].techs, ["t_mul"])
        self.assertEqual(w.players[3].techs, [])
        # Capacities after first tech: Seat 1 = 12 + 4 = 16; Seat 2 = floor(10 * 1.5 + 0.5) = 15; Seat 3 = 10.
        self.assertEqual(w.harvest.capacity(w.units[v1], w.nodes[n1], 10, w=w), 16)
        self.assertEqual(w.harvest.capacity(w.units[v2], w.nodes[n2], 10, w=w), 15)
        self.assertEqual(w.harvest.capacity(w.units[v3], w.nodes[n3], 10, w=w), 10)

        # Queue second tech in opposite order.
        w.issue({
            1: [Order(tc1, "research", item="t_mul")],
            2: [Order(tc2, "research", item="t_add")],
        })
        w.step()
        w.step()
        self.assertEqual(w.players[1].techs, ["t_add", "t_mul"])
        self.assertEqual(w.players[2].techs, ["t_mul", "t_add"])
        # Seat 1: 10 -> +2(A)=12 -> +4(t_add)=16 -> *1.5(t_mul)=24.
        # Seat 2: 10 -> +0(B)=10 -> *1.5(t_mul)=15 -> +4(t_add)=19.
        # Seat 3 untouched: 10.
        self.assertEqual(w.harvest.capacity(w.units[v1], w.nodes[n1], 10, w=w), 24)
        self.assertEqual(w.harvest.capacity(w.units[v2], w.nodes[n2], 10, w=w), 19)
        self.assertEqual(w.harvest.capacity(w.units[v3], w.nodes[n3], 10, w=w), 10)

        # Verify next tick work reflects stacked rates (1.2*1.25*1.5=2.25 vs 0.8*1.5*1.25=1.5 vs 1.0).
        w1_before = w.units[v1].work + w.units[v1].cargo * 4 * MICRO
        w2_before = w.units[v2].work + w.units[v2].cargo * 4 * MICRO
        w3_before = w.units[v3].work + w.units[v3].cargo * 4 * MICRO
        w.step()
        self.assertEqual((w.units[v1].work + w.units[v1].cargo * 4 * MICRO) - w1_before, 2_250_000)
        self.assertEqual((w.units[v2].work + w.units[v2].cargo * 4 * MICRO) - w2_before, 1_500_000)
        self.assertEqual((w.units[v3].work + w.units[v3].cargo * 4 * MICRO) - w3_before, 1_000_000)
        audit(w)

    def test_prep_decay_and_delivery_not_accelerated(self):
        rules = _rules_with(rates={"food": 1.0}, civs={"fast": {"label": "Fast"}})
        cfg = _cfg(
            hunt={
                "prep_seconds": 1.0,
                "rate_multiplier": 1.0,
                "decay_start": "after_prep",
                "decay_rate": 1.0,
                "gatherer_capacities": {"villager": 4},
                "worker_effects": {
                    "villager": {"civilizations": {"fast": {"rate": 4.0}}},
                },
            }
        )

        def run_one(civ: str):
            w = World(Grid.plain(24, 16), [Slot(1, civ=civ)], rules=rules, hz=4, limit_s=60,
                      systems={"harvest": cfg})
            w.spawn(1, "town_center", (6, 8))
            v = w.spawn(1, "villager", (8.2, 8.0))
            nid = w.resource("food", (8.8, 8.0), 40, source="hunt")
            w.issue({1: [Order(v, "gather", w.resource_handle(1, nid))]})
            # 4 ticks = 1.0s prep: neither civ collects during prep, and decay has not started early.
            for _ in range(4):
                w.step()
            prep_cargo = w.units[v].cargo
            prep_work = w.units[v].work
            prep_amount = w.nodes[nid].amount
            # Next 4 ticks (1.0s after prep): decay loses exactly 1 unit regardless of civ rate.
            for _ in range(4):
                w.step()
            st = w.harvest.state()["nodes"][str(nid)]
            # Let unit finish first delivery and measure travel+delivery duration from hitting cap 4.
            audit(w)
            return prep_cargo, prep_work, prep_amount, st["decayed"], w.units[v].cargo, w.players[1].stock[0]

        base_res = run_one("")
        fast_res = run_one("fast")
        # Prep identical (4 full ticks with 0 cargo/work and 0 decay).
        self.assertEqual(base_res[:3], (0, 0, 40))
        self.assertEqual(fast_res[:3], (0, 0, 40))
        # Decay identical (1 unit over 1.0s).
        self.assertEqual(base_res[3], 1)
        self.assertEqual(fast_res[3], 1)
        # Fast civ fills cap=4 in 4 ticks (1 unit/tick) and does NOT deliver on the 4th tick;
        # delivery still requires its own tick after reaching capacity.
        self.assertEqual(fast_res[4], 4)
        self.assertEqual(fast_res[5], 0)
        # Base civ only collects 1 unit in those 4 ticks.
        self.assertEqual(base_res[4], 1)
        self.assertEqual(base_res[5], 0)

    def test_excess_cargo_preserved_on_switch_and_capacity_drop_tech(self):
        rules = _rules_with(
            rates={"food": 2.0},
            civs={"A": {"label": "Civ A"}},
            techs={"shrink": {"producer": "town_center", "age": 1, "seconds": 0.25, "cost": [0, 0, 0, 0]}},
        )
        cfg = _cfg(
            hunt={
                "prep_seconds": 0,
                "rate_multiplier": 1.0,
                "decay_start": "none",
                "decay_rate": 0,
                "gatherer_capacities": {"villager": 16},
                "worker_effects": {
                    "villager": {
                        "civilizations": {"A": {"add_capacity": 4}},
                        "technologies": {"shrink": {"multiply_capacity": 0.5}},
                    }
                },
            },
            berry={"rate_multiplier": 1.0, "gatherer_capacities": {"villager": 6}},
        )
        w = World(Grid.plain(24, 16), [Slot(1, civ="A")], rules=rules, hz=4, limit_s=120,
                  systems={"harvest": cfg})
        tc = w.spawn(1, "town_center", (6, 8))
        v = w.spawn(1, "villager", (8.2, 8.0))
        n_hunt = w.resource("food", (8.8, 8.0), 80, source="hunt")
        n_berry = w.resource("food", (8.8, 8.4), 30, source="berry")
        h_hunt = w.resource_handle(1, n_hunt)
        h_berry = w.resource_handle(1, n_berry)

        # 1) Carry 15 on hunt (cap 20), switch to berry (cap 6): delivers full 15 without loss.
        w.issue({1: [Order(v, "gather", h_hunt)]})
        while w.units[v].cargo < 15:
            w.step()
        w.issue({1: [Order(v, "gather", h_berry)]})
        self.assertEqual(w.units[v].cargo, 15)
        w.step()
        self.assertEqual(w.players[1].stock[0], 15)
        self.assertEqual(w.units[v].cargo, 0)
        self.assertEqual(w.nodes[n_berry].amount, 30)

        # 2) Carry 14 on hunt (cap 20), then complete shrink tech (cap drops to 10): delivers full 14.
        w.issue({1: [Order(v, "gather", h_hunt)]})
        while w.units[v].cargo < 14:
            w.step()
        w.issue({1: [Order(tc, "research", item="shrink")]})
        w.step()  # finishes shrink after gather -> cargo 14 or 15, now cap = 10
        carried = w.units[v].cargo
        self.assertGreaterEqual(carried, 14)
        self.assertEqual(w.harvest.capacity(w.units[v], w.nodes[n_hunt], 10, w=w), 10)
        w.step()  # delivers full excess cargo without clipping
        self.assertEqual(w.players[1].stock[0], 15 + carried)
        self.assertEqual(w.units[v].cargo, 0)
        audit(w)

    def test_session_save_reload_and_fork_determinism(self):
        rules = _rules_with(
            rates={"food": 1.0},
            civs={"A": {"label": "A"}, "B": {"label": "B"}},
            techs={"t1": {"producer": "town_center", "age": 1, "seconds": 1.0, "cost": [0, 0, 0, 0]}},
        )
        cfg = _cfg(
            hunt={
                "prep_seconds": 0.5,
                "rate_multiplier": 1.0,
                "decay_start": "after_prep",
                "decay_rate": 0.25,
                "gatherer_capacities": {"villager": 12},
                "worker_effects": {
                    "villager": {
                        "civilizations": {"A": {"rate": 1.25, "add_capacity": 4}, "B": {"rate": 1.1}},
                        "technologies": {"t1": {"rate": 1.2, "multiply_capacity": 1.25}},
                    }
                },
            }
        )
        scenario = {
            "schema": "sim.scenario.v1",
            "map": {"width": 32, "height": 20},
            "hz": 4,
            "limit_s": 120,
            "slots": [{"id": 1, "civ": "A"}, {"id": 2, "civ": "B"}],
            "systems": {"harvest": cfg},
            "units": [
                {"label": "tc1", "owner": 1, "kind": "town_center", "pos": [5, 10]},
                {"label": "tc2", "owner": 2, "kind": "town_center", "pos": [26, 10]},
                {"label": "v1", "owner": 1, "kind": "villager", "pos": [7.2, 10.0]},
                {"label": "v2", "owner": 2, "kind": "villager", "pos": [28.2, 10.0]},
            ],
            "nodes": [
                {"label": "d1", "kind": "food", "pos": [7.8, 10.0], "amount": 80, "source": "hunt"},
                {"label": "d2", "kind": "food", "pos": [28.8, 10.0], "amount": 80, "source": "hunt"},
            ],
            "orders": [
                {"owner": 1, "actor": "v1", "verb": "gather", "target": "d1"},
                {"owner": 2, "actor": "v2", "verb": "gather", "target": "d2"},
                {"owner": 1, "actor": "tc1", "verb": "research", "item": "t1"},
            ],
        }
        s = Session.scenario(scenario, rules=rules, manual=[1, 2])
        for _ in range(12):
            s.step({1: [], 2: []})
        h_state = s._world.harvest.state()
        other_cfg = deepcopy(cfg)
        other_cfg["sources"]["hunt"]["worker_effects"]["villager"]["civilizations"]["A"]["add_capacity"] = 5
        self.assertRaises(ValueError, Harvest.from_state, other_cfg, h_state)
        self.assertEqual(Harvest.from_state(cfg, h_state).checksum(), s._world.harvest.checksum())

        reloaded = Session.loads(s.dumps(), expected=s.checksum)
        self.assertEqual(reloaded.checksum, s.checksum)
        reloaded.control(manual=(1, 2))
        for _ in range(28):
            s.step({1: [], 2: []})
            reloaded.step({1: [], 2: []})
        self.assertEqual(reloaded.checksum, s.checksum)
        audit(s._world)
        audit(reloaded._world)

        forked_w = s._world.fork()
        for world in (s._world, forked_w):
            world.advance(until=world.time + 10)
            audit(world)
        self.assertEqual(forked_w.checksum(), s._world.checksum())


class SettlementAndVisibilityTests(unittest.TestCase):
    def test_settlement_slots_use_view_civ_techs_and_never_leak_unseen_sources(self):
        rules = _rules_with(
            civs={"A": {"label": "A"}, "B": {"label": "B"}},
            techs={
                "source_pack": {"producer": "town_center", "age": 1, "seconds": 0.5, "cost": [0, 0, 0, 0]},
                "unit_pack": {
                    "producer": "town_center",
                    "age": 1,
                    "seconds": 0.5,
                    "cost": [0, 0, 0, 0],
                    "effects": [{"targets": ["villager"], "add": {"capacity": 10}}],
                },
            },
        )
        cfg = _cfg(
            hunt={
                "gatherer_capacities": {"villager": 10},
                "worker_effects": {
                    "villager": {
                        "civilizations": {"A": {"add_capacity": 10}},
                        "technologies": {"source_pack": {"multiply_capacity": 1.5}},
                    }
                },
            },
            berry={
                "worker_effects": {
                    "villager": {"civilizations": {"A": {"rate": 1.25}}},
                }
            },
        )
        book = openings()
        book["economy"]["workers_per_site"] = 8
        book["labor"] = [[100, 0, 0, 0]] * 4
        book["systems"] = {"harvest": cfg}

        # Positional compatibility of _gather_capacity preserved.
        h = Harvest(cfg)
        self.assertEqual(
            _gather_capacity(h.sources["hunt"], rules.types["villager"], "villager", "food", "land"),
            10,
        )
        self.assertEqual(
            _gather_capacity(
                h.sources["hunt"], rules.types["villager"], "villager", "food", "land",
                civ="A", techs=("source_pack",),
            ),
            30,
        )

        w = World(
            Grid.plain(60, 32),
            [Slot(1, civ="A"), Slot(2, civ="B")],
            rules=rules,
            hz=2,
            limit_s=120,
            systems={"harvest": cfg},
        )
        tc1 = w.spawn(1, "town_center", (10, 12))
        w.spawn(2, "town_center", (48, 12))
        for i in range(6):
            w.spawn(1, "villager", (9.5 + i * 0.6, 15.0))
            w.spawn(2, "villager", (47.5 + i * 0.6, 15.0))
        # Each seat sees its own 60-food hunt and 60-food berry, plus an unseen distant hunt in the middle.
        n_hunt1 = w.resource("food", (12.5, 13.5), 60, source="hunt")
        n_berry1 = w.resource("food", (13.5, 11.5), 60, source="berry")
        n_hunt2 = w.resource("food", (50.5, 13.5), 60, source="hunt")
        n_hidden = w.resource("food", (30.0, 28.0), 60, source="hunt")

        bot1 = Governor(w.grid.rows, rules, book, "balanced", (10, 12), [(48, 12)], 100)
        bot2 = Governor(w.grid.rows, rules, book, "balanced", (48, 12), [(10, 12)], 100)

        v1 = w.observe(1)
        v2 = w.observe(2)
        # Hidden node must not leak into either seat's resources or harvest_sources.
        self.assertIsNone(w.resource_handle(1, n_hidden))
        self.assertIsNone(w.resource_handle(2, n_hidden))
        self.assertEqual(len(v1.harvest_sources), 2)
        self.assertEqual(len(v2.harvest_sources), 1)

        d1 = Decisions(bot1, v1)
        d2 = Decisions(bot2, v2)
        h1_hunt = w.resource_handle(1, n_hunt1)
        h1_berry = w.resource_handle(1, n_berry1)
        h2_hunt = w.resource_handle(2, n_hunt2)
        # Seat 1 (civ A): hunt cap=20 -> 60/20 = 3 slots; berry (rate-only) unit cap=10 -> 6 slots.
        self.assertEqual(d1.slots[h1_hunt], 3)
        self.assertEqual(d1.slots[h1_berry], 6)
        # Seat 2 (civ B): hunt cap=10 -> 60/10 = 6 slots (unaffected by Seat 1's civ A).
        self.assertEqual(d2.slots[h2_hunt], 6)
        self.assertEqual(set(d1.slots), {h1_hunt, h1_berry})
        self.assertEqual(set(d2.slots), {h2_hunt})

        # Seat 1 researches source_pack (hunt cap 20 -> 30) and unit_pack (villager cap 10 -> 20).
        w.issue({1: [Order(tc1, "research", item="source_pack")]})
        w.step()
        w.issue({1: [Order(tc1, "research", item="unit_pack")]})
        w.step()
        self.assertEqual(w.players[1].techs, ["source_pack", "unit_pack"])

        d1_after = Decisions(bot1, w.observe(1))
        d2_after = Decisions(bot2, w.observe(2))
        # Seat 1: hunt uses source cap 30 -> 2 slots (no unit_pack double-count); berry uses unit cap 20 -> 3 slots.
        self.assertEqual(d1_after.slots[h1_hunt], 2)
        self.assertEqual(d1_after.slots[h1_berry], 3)
        # Seat 2 remains 6 slots (no cross-seat leakage).
        self.assertEqual(d2_after.slots[h2_hunt], 6)

        orders1 = bot1(w.observe(1))
        orders2 = bot2(w.observe(2))
        self.assertFalse(any(why for _, _, why in w.issue({1: orders1, 2: orders2})))
        audit(w)


if __name__ == "__main__":
    unittest.main()
