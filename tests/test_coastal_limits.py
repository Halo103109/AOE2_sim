"""Pre-load Limits budget tests for coastal scenarios, factories, and session reloads."""
from __future__ import annotations

from collections.abc import Mapping
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sim import Order, Rules, coastal
from sim.session import Limits, ReplayError, Session
from sim.session.codec import digest


def _mutate_archive(game: Session, change) -> str:
    wrapper = json.loads(game.dumps())
    body = wrapper["payload"]
    change(body)
    wrapper["sha256"] = digest(body)
    return json.dumps(wrapper)


class _OnePassMapping(Mapping):
    """Mapping that tracks key reads to confirm config is not re-read inconsistently."""

    def __init__(self, data: dict):
        self._data = dict(data)
        self.iter_calls = 0

    def __getitem__(self, key):
        return self._data[key]

    def __iter__(self):
        self.iter_calls += 1
        return iter(self._data)

    def __len__(self):
        return len(self._data)


class CoastalPreloadLimitsTests(unittest.TestCase):
    def test_extreme_dimensions_and_counts_rejected_before_expansion_default_limits(self):
        extreme_cases = [
            ("lure_width", coastal.preset("lure", width=10**9, height=32), "cell budget"),
            ("lure_height", coastal.preset("lure", width=52, height=10**9), "cell budget"),
            ("blockade_grid", coastal.preset("blockade", width=10**6, height=10**6), "cell budget"),
            ("landing_grid", coastal.preset("landing", width=10**8, height=10**8), "cell budget"),
            ("lure_offense_count", coastal.preset("lure", offense_count=10**9), "budget"),
            ("lure_defense_count", coastal.preset("lure", defense_count=10**9), "budget"),
            ("blockade_train_count", coastal.preset("blockade", train_count=10**9), "budget"),
            ("blockade_offense_threat", coastal.preset("blockade", threat=True, offense_count=10**9), "budget"),
            ("blockade_offense_no_threat", coastal.preset("blockade", threat=False, offense_count=10**9), "budget"),
            ("blockade_defense_count", coastal.preset("blockade", defense_count=10**9), "budget"),
            ("landing_offense_count", coastal.preset("landing", offense_count=10**9), "budget"),
            ("landing_defense_count", coastal.preset("landing", defense_count=10**9), "budget"),
            ("landing_train_count", coastal.preset("landing", train_count=10**9), "budget"),
        ]
        for label, cfg, pattern in extreme_cases:
            with self.subTest(case=label):
                with (
                    patch("sim.coastal._build_rows", side_effect=AssertionError("allocated map rows")),
                    patch("sim.coastal.Grid", side_effect=AssertionError("allocated Grid")),
                    patch("sim.coastal.reset_scenario", side_effect=AssertionError("allocated World")),
                ):
                    with self.assertRaisesRegex(ReplayError, pattern):
                        coastal.build_scenario(cfg)
                    with self.assertRaisesRegex(ReplayError, pattern):
                        coastal.controllers(cfg)
                    with self.assertRaisesRegex(ReplayError, pattern):
                        coastal.setup(cfg)

                with patch("sim.coastal.setup", side_effect=AssertionError("entered setup")):
                    with self.assertRaisesRegex(ReplayError, pattern):
                        Session.create("coastal-v1", cfg.to_dict(), factories=coastal.FACTORIES)
                    with self.assertRaisesRegex(ReplayError, pattern):
                        coastal.session(cfg)

    def test_small_cell_budgets_for_all_modes_raw_defaults_and_map_rows(self):
        # Default preset dimensions: lure 52x32=1664, blockade 52x34=1768, landing 56x36=2016.
        for kind, expected_cells in (("lure", 52 * 32), ("blockade", 52 * 34), ("landing", 56 * 36)):
            with self.subTest(kind=kind):
                tight = Limits(cells=expected_cells - 1)
                exact = Limits(cells=expected_cells)
                # Raw minimal dict relies on preset defaults; check must resolve identically.
                raw_min = {"kind": kind}
                with patch("sim.coastal.setup", side_effect=AssertionError("entered setup")):
                    with self.assertRaisesRegex(ReplayError, "cell budget"):
                        Session.create(
                            "coastal-v1",
                            raw_min,
                            factories=coastal.factories(tight),
                            limits=tight,
                        )
                    with self.assertRaisesRegex(ReplayError, "cell budget"):
                        coastal.session(raw_min, limits=tight)
                game = Session.create(
                    "coastal-v1",
                    raw_min,
                    factories=coastal.factories(exact),
                    limits=exact,
                )
                self.assertEqual(len(game.terrain) * len(game.terrain[0]), expected_cells)

        # Custom map_rows (44x30 = 1320 < preset 52x32 = 1664) must check actual map_rows size.
        custom_rows = tuple(["." * 44] * 14 + ["~" * 44] * 16)
        cfg_rows = coastal.preset(
            "lure", map_rows=custom_rows, water_y=14, fort_pos=(28.0, 11.0), limit_s=20.0
        )
        with (
            patch("sim.coastal._build_rows", side_effect=AssertionError("allocated map rows")),
            patch("sim.coastal.Grid", side_effect=AssertionError("allocated Grid")),
        ):
            with self.assertRaisesRegex(ReplayError, "cell budget"):
                coastal.setup(cfg_rows, limits=Limits(cells=1319))
        w_ok, _ = coastal.setup(cfg_rows, limits=Limits(cells=1320))
        self.assertEqual((w_ok.grid.width, w_ok.grid.height), (44, 30))

        # Raw dict with oversized map_rows rejects before CoastalConfig validates all rows.
        raw_rows = {"kind": "lure", "map_rows": ["." * 10] * 5}
        with (
            patch("sim.coastal.CoastalConfig.from_dict", side_effect=AssertionError("parsed oversized rows")),
            self.assertRaisesRegex(ReplayError, "cell budget"),
        ):
            coastal.check_limits(raw_rows, limits=Limits(cells=40))

        # Ragged map_rows rejects before Grid allocation.
        ragged = {"kind": "lure", "map_rows": ["." * 10, "." * 12]}
        with (
            patch("sim.coastal.Grid", side_effect=AssertionError("allocated Grid")),
            self.assertRaises(ValueError),
        ):
            coastal.setup(ragged, limits=Limits(cells=200))

    def test_exact_entity_and_order_bounds_for_lure_blockade_and_landing(self):
        # 1. lure: 1v1 threat=True -> 2 slots + 1 fort + 1 lure + 2 raiders = 6 entities, 3 orders.
        lure_cfg = coastal.preset("lure", limit_s=15.0)
        with patch("sim.coastal.setup", side_effect=AssertionError("entered setup")):
            with self.assertRaisesRegex(ReplayError, "entity budget"):
                coastal.session(lure_cfg, limits=Limits(entities=5))
            with self.assertRaisesRegex(ReplayError, "order budget"):
                coastal.session(lure_cfg, limits=Limits(orders=2))
        w_lure, _ = coastal.setup(lure_cfg, limits=Limits(entities=6, orders=3))
        self.assertEqual(len(w_lure.players) + len(w_lure.units) + len(w_lure.nodes), 6)

        # lure threat=False -> 5 entities.
        lure_clear = coastal.preset("lure", threat=False, limit_s=15.0)
        with patch("sim.coastal._build_rows", side_effect=AssertionError("allocated rows")):
            with self.assertRaisesRegex(ReplayError, "entity budget"):
                coastal.setup(lure_clear, limits=Limits(entities=4))
        w_clear, _ = coastal.setup(lure_clear, limits=Limits(entities=5))
        self.assertEqual(len(w_clear.players) + len(w_clear.units) + len(w_clear.nodes), 5)

        # lure multi-seat non-contiguous 3v2: 5 slots + 1 fort + 3 raiders + 2 lures = 11 entities.
        lure_multi = coastal.preset(
            "lure", offense=(3, 19, 25), defense=(42, 77), offense_count=1, defense_count=1
        )
        with patch("sim.coastal._build_rows", side_effect=AssertionError("allocated rows")):
            with self.assertRaisesRegex(ReplayError, "entity budget"):
                coastal.setup(lure_multi, limits=Limits(entities=10))
        w_lure_multi, _ = coastal.setup(lure_multi, limits=Limits(entities=11, orders=5))
        self.assertEqual(len(w_lure_multi.players) + len(w_lure_multi.units), 11)

        # 2. blockade: 1v1 threat=True, train_count=2 -> 2 slots + (1 dock + 1 house + 2 trained) + 3 = 9.
        blk_cfg = coastal.preset("blockade", limit_s=15.0)
        with patch("sim.coastal.setup", side_effect=AssertionError("entered setup")):
            with self.assertRaisesRegex(ReplayError, "entity budget"):
                coastal.session(blk_cfg, limits=Limits(entities=8))
            with self.assertRaisesRegex(ReplayError, "order budget"):
                coastal.session(blk_cfg, limits=Limits(orders=3))
        game_blk = coastal.session(blk_cfg, limits=Limits(entities=9, orders=4))
        coastal.advance(game_blk, steps=1)

        # blockade threat=False, train_count=2 -> 2 slots + (1 + 1 + 2) = 6; runs all the way cleanly.
        blk_free = coastal.preset("blockade", threat=False, limit_s=115.0)
        with patch("sim.coastal.setup", side_effect=AssertionError("entered setup")):
            with self.assertRaisesRegex(ReplayError, "entity budget"):
                coastal.session(blk_free, limits=Limits(entities=5))
        game_free = coastal.session(blk_free, limits=Limits(entities=6))
        coastal.advance(game_free)
        self.assertEqual(coastal.summarize(game_free)["shipbuilding"]["ships_trained"], 2)

        # blockade multi-seat per-seat scaling: 2 defense seats, train_count=6 -> 2 houses/seat.
        # 3 slots + 2 * (1 dock + 2 houses + 6 trained) + 3 blockaders = 24 entities, 5 orders.
        blk_multi = coastal.preset("blockade", offense=(5,), defense=(11, 27), train_count=6)
        with patch("sim.coastal._build_rows", side_effect=AssertionError("allocated rows")):
            with self.assertRaisesRegex(ReplayError, "entity budget"):
                coastal.build_scenario(blk_multi, limits=Limits(entities=23))
            # Per-seat count (1+2+6=9) exceeds a budget of 8 even for 1 seat.
            with self.assertRaisesRegex(ReplayError, "per-seat|entity budget"):
                coastal.build_scenario(
                    coastal.preset("blockade", defense=(11,), train_count=6),
                    limits=Limits(entities=8),
                )
        coastal.check_limits(blk_multi, limits=Limits(entities=24, orders=5))

        # Custom rules: housing=1 inflates houses_per_seat; housing=1000 still counts train_count.
        tight_house = coastal.adjust_rules(overrides={"house": {"housing": 1}})
        with patch("sim.coastal._build_rows", side_effect=AssertionError("allocated rows")):
            with self.assertRaisesRegex(ReplayError, "entity budget"):
                # train_count=4 -> houses_per_seat=(4+4)//1=8 -> per_def=1+8+4=13 -> total=18.
                coastal.setup(
                    coastal.preset("blockade", train_count=4),
                    rules=tight_house,
                    limits=Limits(entities=17),
                )
        huge_house = coastal.adjust_rules(overrides={"house": {"housing": 1000}})
        with patch("sim.coastal._build_rows", side_effect=AssertionError("allocated rows")):
            with self.assertRaisesRegex(ReplayError, "entity budget"):
                # Even with 1 house, train_count=12 planned ships exceeds Limits(entities=15).
                coastal.setup(
                    coastal.preset("blockade", train_count=12, threat=False),
                    rules=huge_house,
                    limits=Limits(entities=14),
                )

        # 3. landing: 1v1 -> 2 slots + 3 structs + 3 def + 1 trans + 3 party + 1 bombard = 13, 7 orders.
        land_cfg = coastal.preset("landing", limit_s=15.0)
        with patch("sim.coastal.setup", side_effect=AssertionError("entered setup")):
            with self.assertRaisesRegex(ReplayError, "entity budget"):
                coastal.session(land_cfg, limits=Limits(entities=12))
            with self.assertRaisesRegex(ReplayError, "order budget"):
                coastal.session(land_cfg, limits=Limits(orders=6))
        w_land, _ = coastal.setup(land_cfg, limits=Limits(entities=13, orders=7))
        self.assertEqual(len(w_land.players) + len(w_land.units) + len(w_land.nodes), 13)

        # landing 2v1 non-contiguous (3, 19) vs (42,) -> adds 1 slot + 1 escort = 15 entities, 8 orders.
        land_2v1 = coastal.preset("landing", offense=(3, 19), defense=(42,), limit_s=15.0)
        with patch("sim.coastal._build_rows", side_effect=AssertionError("allocated rows")):
            with self.assertRaisesRegex(ReplayError, "entity budget"):
                coastal.setup(land_2v1, limits=Limits(entities=14))
        w_land_2v1, _ = coastal.setup(land_2v1, limits=Limits(entities=15, orders=8))
        self.assertEqual(len(w_land_2v1.players) + len(w_land_2v1.units), 15)

        # landing offense_count clamped by transport=10: 12 fits in 20, but 25 > 20 rejects.
        coastal.check_limits(coastal.preset("landing", offense_count=12), limits=Limits(entities=20))
        with self.assertRaisesRegex(ReplayError, "entity budget"):
            coastal.check_limits(coastal.preset("landing", offense_count=25), limits=Limits(entities=20))

    def test_slots_budget_and_single_read_config_consistency(self):
        raw_many_seats = {"kind": "lure", "offense": list(range(1, 15)), "defense": [100]}
        with (
            patch("sim.coastal.CoastalConfig.from_dict", side_effect=AssertionError("parsed too many seats")),
            self.assertRaisesRegex(ReplayError, "entity budget"),
        ):
            coastal.check_limits(raw_many_seats, limits=Limits(entities=10))

        # Combined offense + defense exceeding entity budget rejects before _seats.
        raw_combined = {"kind": "lure", "offense": [1, 2, 3, 4], "defense": [5, 6, 7, 8]}
        with (
            patch("sim.coastal.CoastalConfig.from_dict", side_effect=AssertionError("parsed too many seats")),
            self.assertRaisesRegex(ReplayError, "slots"),
        ):
            coastal.check_limits(raw_combined, limits=Limits(entities=7))

        # A Mapping passed to build_scenario is snapshot-read once for both check and plan.
        mapping = _OnePassMapping(coastal.preset("lure", limit_s=10.0).to_dict())
        scenario = coastal.build_scenario(mapping, limits=Limits(cells=2000, entities=20))
        self.assertEqual(mapping.iter_calls, 1)
        self.assertEqual(scenario["schema"], "sim.scenario.v1")

        # Invalid limits argument type is rejected cleanly.
        with self.assertRaises(TypeError):
            coastal.factories(limits="not-limits")  # type: ignore[arg-type]

    def test_default_factories_custom_budget_reload_and_tampered_archives(self):
        self.assertIs(coastal.FACTORIES["coastal-v1"], coastal.factory)

        # Default FACTORIES reload + tampered archive protection without calling setup.
        base_game = coastal.session(coastal.preset("blockade", limit_s=20.0))
        coastal.advance(base_game, steps=2)
        with patch.object(Rules, "load", side_effect=AssertionError("read external rules")):
            reloaded_default = Session.loads(base_game.dumps(), factories=coastal.FACTORIES)
        self.assertEqual(reloaded_default.checksum, base_game.checksum)

        tamper_mutations = (
            ("huge_width", lambda b: b["start"]["config"].update(width=10**9)),
            ("huge_train", lambda b: b["start"]["config"].update(train_count=10**9)),
            ("huge_offense", lambda b: b["start"]["config"].update(offense_count=10**9)),
            ("huge_defense", lambda b: b["start"]["config"].update(defense_count=10**9)),
        )
        for name, mutate in tamper_mutations:
            with self.subTest(tamper=name):
                blob = _mutate_archive(base_game, mutate)
                with patch("sim.coastal.setup", side_effect=AssertionError("entered setup")):
                    with self.assertRaisesRegex(ReplayError, "budget"):
                        Session.loads(blob, factories=coastal.FACTORIES)

        # Custom budget Session creation, disk save/load, and tighter reload rejection.
        budget = Limits(cells=2500, entities=32, orders=500, ticks=500, frames=100)
        cfg = coastal.preset("landing", offense=(3, 19), defense=(42,), limit_s=20.0)
        game = coastal.session(cfg, limits=budget)
        coastal.advance(game, steps=2)
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "coastal-budget.json"
            sig = game.save(path)
            with patch.object(Rules, "load", side_effect=AssertionError("read external rules")):
                restored = Session.load(
                    path,
                    expected=sig,
                    factories=coastal.factories(budget),
                    limits=budget,
                )
            self.assertEqual(restored.checksum, game.checksum)

            # Reloading the same valid recording under tighter budgets must fail before setup.
            for tight in (Limits(cells=1000), Limits(entities=10), Limits(orders=5)):
                with self.subTest(tight=tight):
                    with patch("sim.coastal.setup", side_effect=AssertionError("entered setup")):
                        with self.assertRaisesRegex(ReplayError, "budget"):
                            Session.load(
                                path,
                                factories=coastal.factories(tight),
                                limits=tight,
                            )

    def test_1v1_2v1_takeover_mirror_and_command_receipts_unchanged_under_limits(self):
        budget = Limits(cells=3000, entities=32, orders=500)
        for offense, defense in (((2,), (7,)), ((3, 19), (42,))):
            with self.subTest(offense=offense, defense=defense):
                cfg_fwd = coastal.preset("landing", offense=offense, defense=defense, reverse=False, limit_s=20.0)
                cfg_rev = coastal.preset("landing", offense=offense, defense=defense, reverse=True, limit_s=20.0)
                g_fwd = coastal.session(cfg_fwd, limits=budget)
                g_rev = coastal.session(cfg_rev, limits=budget)
                self.assertEqual(g_fwd.terrain, tuple(row[::-1] for row in g_rev.terrain))

                coastal.advance(g_fwd, steps=2)
                blob = g_fwd.dumps()
                restored = Session.loads(blob, factories=coastal.factories(budget), limits=budget)
                self.assertEqual(restored.checksum, g_fwd.checksum)

                # Manual takeover on defender seat verifies command acceptance and raw-ID rejection.
                def_seat = defense[0]
                restored.control(manual=[def_seat])
                view_def = restored.observe(def_seat)
                own_actor = next(u for u in view_def.own if not u.inside)
                raw_enemy_id = restored.observe(offense[0]).own[0].id
                with self.assertRaises(ValueError):
                    restored.step({def_seat: [Order(own_actor.id, "attack", raw_enemy_id)]})

                restored.step({def_seat: [Order(own_actor.id, "guard")]})
                receipts = restored.receipts(def_seat)
                self.assertEqual(len(receipts), 1)
                self.assertTrue(receipts[0].accepted)
                self.assertEqual(receipts[0].verb, "guard")

                # Re-save and reload after manual step.
                again = Session.loads(restored.dumps(), factories=coastal.factories(budget), limits=budget)
                self.assertEqual(again.checksum, restored.checksum)


if __name__ == "__main__":
    unittest.main()
