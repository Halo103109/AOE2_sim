"""Real-engine behavior, control-isolation, contrast, and replay tests for coastal scenarios."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from sim import Order, Rules, coastal, reset
from sim.economy import audit
from sim.run import run
from sim.session import Session

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
STANDARD_RULES = Path(__file__).resolve().parents[1] / "standard.json"


class CoastalBehaviorTests(unittest.TestCase):
    def test_demo_json_examples_are_valid_scenario_v1_and_runnable(self):
        allowed_keys = {
            "schema",
            "map",
            "slots",
            "seed",
            "hz",
            "victory",
            "limit_s",
            "units",
            "nodes",
            "orders",
        }
        for kind in coastal.SCENARIO_KINDS:
            with self.subTest(kind=kind):
                path = EXAMPLES / f"coastal_{kind}.json"
                data = json.loads(path.read_text(encoding="utf8"))
                self.assertEqual(data["schema"], "sim.scenario.v1")
                self.assertLessEqual(set(data), allowed_keys)
                self.assertEqual(data, coastal.build_scenario(coastal.preset(kind)))
                world = reset(path)
                run(world, interval=1.0, until=10.0)
                audit(world)
                game = Session.scenario(path)
                coastal.advance(game, steps=3)
                restored = Session.loads(game.dumps(), expected=game.checksum)
                self.assertEqual(restored.referee_events(), game.referee_events())

    def test_lure_threat_vs_no_threat_control(self):
        w_threat, b_threat = coastal.setup(coastal.preset("lure", threat=True))
        run(w_threat, b_threat, interval=1.0)
        m_threat = coastal.summarize(w_threat)

        w_clear, b_clear = coastal.setup(coastal.preset("lure", threat=False))
        run(w_clear, b_clear, interval=1.0)
        m_clear = coastal.summarize(w_clear)

        # With shore castle, attackers are lured into range and take castle fire & losses.
        self.assertGreater(m_threat["fire_sources"]["fort_damage"], 0.0)
        self.assertGreater(m_threat["fire_sources"]["shots_by_kind"].get("castle", 0), 0)
        self.assertGreater(m_threat["losses"]["ship_losses_by_seat"]["2"], 0)
        self.assertEqual(m_threat["losses"]["ship_losses_by_seat"]["7"], 0)

        # Without shore castle, fort fire is zero and attackers sink the lone lure.
        self.assertEqual(m_clear["fire_sources"]["fort_damage"], 0.0)
        self.assertNotIn("castle", m_clear["fire_sources"]["shots_by_kind"])
        self.assertEqual(m_clear["losses"]["ship_losses_by_seat"]["2"], 0)
        self.assertEqual(m_clear["losses"]["ship_losses_by_seat"]["7"], 1)

        # Empty series must serialize as JSON null and timeouts never count as wins.
        self.assertTrue(m_threat["unfinished"])
        self.assertTrue(m_threat["timed_out"])
        self.assertEqual(m_threat["winners"], [])
        self.assertIsNone(m_threat["shipbuilding"]["mean_train_time_s"])
        self.assertIsNone(m_threat["shipbuilding"]["mean_exit_delay_s"])
        self.assertIsNone(m_threat["ship_to_land"]["first_hit_s"])
        self.assertIsNone(m_threat["amphibious"]["first_board_s"])
        self.assertIsNone(m_threat["amphibious"]["first_unload_s"])
        self.assertIsNone(m_threat["amphibious"]["mean_transit_s"])

    def test_blockade_sequential_exposure_vs_unblocked_port(self):
        w_blk, b_blk = coastal.setup(coastal.preset("blockade", threat=True))
        run(w_blk, b_blk, interval=1.0)
        m_blk = coastal.summarize(w_blk)

        w_free, b_free = coastal.setup(coastal.preset("blockade", threat=False))
        run(w_free, b_free, interval=1.0)
        m_free = coastal.summarize(w_free)

        # Under blockade, ships train sequentially and are sunk one-by-one before exiting.
        self.assertEqual(m_blk["shipbuilding"]["ships_queued"], 2)
        self.assertEqual(m_blk["shipbuilding"]["ships_trained"], 2)
        self.assertEqual(m_blk["shipbuilding"]["sunk_before_exit"], 2)
        self.assertEqual(m_blk["shipbuilding"]["ships_exited"], 0)
        self.assertIsNone(m_blk["shipbuilding"]["mean_exit_delay_s"])
        self.assertIsNone(m_blk["shipbuilding"]["first_ship_exit_s"])
        self.assertEqual(m_blk["losses"]["ship_losses_by_seat"]["7"], 2)
        # Verify the two ships were spawned sequentially (not simultaneously).
        trained_ticks = [ev["tick"] for ev in w_blk.events if ev["event"] == "trained"]
        self.assertEqual(len(trained_ticks), 2)
        self.assertGreaterEqual((trained_ticks[1] - trained_ticks[0]) / w_blk.hz, 40.0)

        # Without blockade, both trained ships launch and clear harbor with finite delays.
        self.assertEqual(m_free["shipbuilding"]["ships_trained"], 2)
        self.assertEqual(m_free["shipbuilding"]["ships_exited"], 2)
        self.assertEqual(m_free["shipbuilding"]["sunk_before_exit"], 0)
        self.assertIsNotNone(m_free["shipbuilding"]["mean_launch_delay_s"])
        self.assertIsNotNone(m_free["shipbuilding"]["mean_exit_delay_s"])
        self.assertGreater(m_free["shipbuilding"]["mean_exit_delay_s"], 0.0)
        self.assertEqual(m_free["losses"]["total"], 0)

    def test_landing_bombardment_embarkation_and_army_pull(self):
        w_full, b_full = coastal.setup(coastal.preset("landing", threat=True))
        initial_def_x = [u.x for u in w_full.units.values() if u.owner == 7 and u.kind == "pikeman"]
        run(w_full, b_full, interval=1.0)
        m_full = coastal.summarize(w_full)

        w_no_bomb, b_no_bomb = coastal.setup(coastal.preset("landing", threat=False))
        run(w_no_bomb, b_no_bomb, interval=1.0)
        m_no_bomb = coastal.summarize(w_no_bomb)

        # Coastal bombardment deals real ship-to-land damage and destroys shore structures.
        self.assertGreater(m_full["ship_to_land"]["total_damage"], 0.0)
        self.assertGreater(m_full["ship_to_land"]["to_structures"], 0.0)
        self.assertIsNotNone(m_full["ship_to_land"]["first_hit_s"])
        self.assertGreater(m_full["losses"]["structure_losses_by_seat"]["7"], 0)

        # Transport completes real embarkation and landing in both variants.
        for metrics in (m_full, m_no_bomb):
            self.assertEqual(metrics["amphibious"]["boarded"], 3)
            self.assertEqual(metrics["amphibious"]["unloaded"], 3)
            self.assertIsNotNone(metrics["amphibious"]["first_board_s"])
            self.assertIsNotNone(metrics["amphibious"]["first_unload_s"])
            self.assertGreater(metrics["amphibious"]["mean_transit_s"], 0.0)
            self.assertEqual(len(metrics["amphibious"]["landing_positions"]), 3)

        # Defender land army was physically pulled eastward toward the landing zone.
        pikeman_deaths = [
            ev["pos"][0] for ev in w_full.events if ev["event"] == "death" and ev["kind_name"] == "pikeman"
        ]
        self.assertEqual(len(pikeman_deaths), 3)
        self.assertGreater(
            sum(pikeman_deaths) / len(pikeman_deaths),
            sum(initial_def_x) / len(initial_def_x) + 3.0,
        )

        # Without bombardment threat, ship-to-land damage is strictly 0 and shore structures survive.
        self.assertEqual(m_no_bomb["ship_to_land"]["total_damage"], 0.0)
        self.assertEqual(m_no_bomb["ship_to_land"]["hits"], 0)
        self.assertIsNone(m_no_bomb["ship_to_land"]["first_hit_s"])
        self.assertEqual(m_no_bomb["losses"]["structure_losses_by_seat"]["7"], 0)

    def test_metrics_cross_check_against_events_and_victory_flag(self):
        # Decisive last_standing match must clear unfinished flag and report real winners.
        cfg = coastal.preset("lure", victory="last_standing", threat=False, limit_s=60.0)
        w, bots = coastal.setup(cfg)
        run(w, bots, interval=1.0)
        m = coastal.summarize(w)
        self.assertEqual(m["status"], "win")
        self.assertEqual(m["winners"], [2])
        self.assertFalse(m["unfinished"])
        self.assertFalse(m["timed_out"])

        # Cross-check totals directly against raw authoritative engine events.
        raw_deaths = sum(1 for ev in w.events if ev["event"] == "death")
        raw_damage = round(sum(ev["damage"] for ev in w.events if ev["event"] == "damage"), 4)
        self.assertEqual(m["losses"]["total"], raw_deaths)
        self.assertEqual(m["fire_sources"]["total_damage"], raw_damage)
        # Ensure strict JSON serialization (no NaN/Infinity).
        json.dumps(m, allow_nan=False)


class CoastalIsolationAndSeatsTests(unittest.TestCase):
    def test_hidden_threat_does_not_leak_before_sight(self):
        # In lure, the shore castle starts outside seat 2's initial sight (dist > 8).
        w_a, b_a = coastal.setup(coastal.preset("lure", threat=True))
        w_b, b_b = coastal.setup(coastal.preset("lure", threat=False))
        for bot in (*b_a.values(), *b_b.values()):
            self.assertFalse(hasattr(bot, "world"))
            self.assertNotIn("threat", bot.brief)

        # Until castle enters seat 2's sight, seat 2's view and emitted orders match identically.
        saw_castle = False
        for step in range(1, 15):
            va, vb = w_a.observe(2), w_b.observe(2)
            if any(c.kind == "castle" for c in va.visible):
                saw_castle = True
                break
            self.assertEqual(va, vb)
            oa, ob = b_a[2](va), b_b[2](vb)
            self.assertEqual(oa, ob)
            w_a.advance({2: oa, 7: b_a[7](w_a.observe(7))}, until=step * 0.5)
            w_b.advance({2: ob, 7: b_b[7](w_b.observe(7))}, until=step * 0.5)
        self.assertTrue(saw_castle, "castle should eventually enter sight as raiders pursue")

    def test_hidden_enemy_spawn_does_not_steer_blind_controller(self):
        cfg = coastal.preset("blockade", threat=False, limit_s=10.0)
        w1, b1 = coastal.setup(cfg)
        w2, b2 = deepcopy((w1, b1))
        # Spawn a hidden enemy ship far outside defender seat 7's sight.
        w2.spawn(2, "galley", (48.5, 30.5))
        for sec in range(1, 9):
            v1, v2 = w1.observe(7), w2.observe(7)
            self.assertEqual(v1, v2)
            o1, o2 = b1[7](v1), b2[7](v2)
            self.assertEqual(o1, o2)
            w1.advance({7: o1}, until=float(sec))
            w2.advance({7: o2}, until=float(sec))

    def test_multi_seat_2v1_non_contiguous_ids_and_side_swap_symmetry(self):
        for kind in coastal.SCENARIO_KINDS:
            with self.subTest(kind=kind, check="mirror"):
                w_fwd, b_fwd = coastal.setup(coastal.preset(kind, reverse=False))
                w_rev, b_rev = coastal.setup(coastal.preset(kind, reverse=True))
                self.assertEqual(w_fwd.grid.rows, tuple(row[::-1] for row in w_rev.grid.rows))
                run(w_fwd, b_fwd, interval=1.0)
                run(w_rev, b_rev, interval=1.0)
                m_fwd, m_rev = coastal.summarize(w_fwd), coastal.summarize(w_rev)
                self.assertEqual(m_fwd["losses"]["by_seat"], m_rev["losses"]["by_seat"])
                self.assertEqual(m_fwd["fire_sources"]["damage_by_kind"], m_rev["fire_sources"]["damage_by_kind"])
                self.assertEqual(m_fwd["shipbuilding"]["ships_trained"], m_rev["shipbuilding"]["ships_trained"])
                self.assertEqual(m_fwd["amphibious"]["unloaded"], m_rev["amphibious"]["unloaded"])

            for offense, defense in (((3, 19), (42,)), ((5,), (11, 27))):
                with self.subTest(kind=kind, offense=offense, defense=defense):
                    cfg = coastal.preset(kind, offense=offense, defense=defense)
                    w, bots = coastal.setup(cfg)
                    expected_seats = sorted((*offense, *defense))
                    self.assertEqual(sorted(w.players), expected_seats)
                    for seat in expected_seats:
                        self.assertTrue(w.observe(seat).own, f"seat {seat} should own active units")
                    run(w, bots, interval=1.0)
                    audit(w)


class CoastalCustomizationAndSessionTests(unittest.TestCase):
    def test_customize_ship_kinds_fort_range_terrain_dock_pos_and_steps(self):
        # 1. Fort range adjustment via public Rules override stops castle from hitting lure lane.
        short_rules = coastal.adjust_rules(fort_kind="castle", fort_reach=2.0)
        w_short, b_short = coastal.setup(coastal.preset("lure"), rules=short_rules)
        run(w_short, b_short, interval=1.0)
        self.assertEqual(coastal.summarize(w_short, rules=short_rules)["fire_sources"]["fort_damage"], 0.0)

        # 2. Tech upgrade (fletching) and standard.json war_galley + naval_drill.
        std_rules = Rules.load(STANDARD_RULES)
        cfg_wg = coastal.preset(
            "lure",
            offense_ship="war_galley",
            defense_ship="war_galley",
            offense_techs=("naval_drill",),
            defense_techs=("naval_drill", "fletching"),
        )
        w_wg, b_wg = coastal.setup(cfg_wg, rules=std_rules)
        run(w_wg, b_wg, interval=1.0)
        m_wg = coastal.summarize(w_wg, rules=std_rules)
        self.assertEqual(m_wg["losses"]["by_seat"]["2"].get("war_galley"), 2)
        self.assertGreater(m_wg["fire_sources"]["fort_damage"], 0.0)

        # 3. Fire ship blockade with relocated dock position.
        cfg_dock = coastal.preset(
            "blockade",
            offense_ship="fire_ship",
            defense_ship="fire_ship",
            dock_pos=(20.5, 17.5),
            limit_s=95.0,
        )
        w_dock, b_dock = coastal.setup(cfg_dock)
        run(w_dock, b_dock, interval=1.0)
        m_dock = coastal.summarize(w_dock)
        self.assertEqual(m_dock["shipbuilding"]["ships_trained"], 2)
        self.assertGreater(m_dock["losses"]["ship_losses_by_seat"]["7"], 0)

        # 4. Alternative terrains (straight, cove, and custom map_rows).
        for kind in coastal.SCENARIO_KINDS:
            for terrain in ("straight", "cove"):
                with self.subTest(kind=kind, terrain=terrain):
                    w_t, b_t = coastal.setup(coastal.preset(kind, terrain=terrain, limit_s=40.0))
                    run(w_t, b_t, interval=1.0)
                    audit(w_t)
        custom_rows = tuple(["." * 44] * 14 + ["~" * 44] * 16)
        w_custom, b_custom = coastal.setup(
            coastal.preset("lure", map_rows=custom_rows, water_y=14, fort_pos=(28.0, 11.0), limit_s=30.0)
        )
        run(w_custom, b_custom, interval=1.0)
        audit(w_custom)
        self.assertGreater(coastal.summarize(w_custom)["fire_sources"]["fort_damage"], 0.0)

    def test_illegal_placements_and_invalid_options_are_rejected(self):
        for bad_cfg in (
            # Castle placed on water
            coastal.preset("lure", fort_pos=(32.0, 20.0)),
            # Misaligned even-footprint castle (.5 instead of integer)
            coastal.preset("lure", fort_pos=(32.5, 13.5)),
            # Dock placed on land
            coastal.preset("blockade", dock_pos=(16.5, 10.5)),
            # Dock floating in open water not touching shore
            coastal.preset("blockade", dock_pos=(16.5, 24.5)),
            # Land unit specified as ship
            coastal.preset("lure", offense_ship="knight"),
            # Non-transport specified as transport
            coastal.preset("landing", transport_kind="galley"),
        ):
            with self.assertRaises(ValueError):
                coastal.build_scenario(bad_cfg)

        with self.assertRaises(ValueError):
            coastal.CoastalConfig(kind="lure", offense=(2, 7), defense=(7,))
        with self.assertRaises(ValueError):
            coastal.adjust_rules(fort_kind="castle", fort_reach=0.5)

    def test_session_save_restore_fork_manual_takeover_and_reproducibility(self):
        cfg = coastal.preset("landing", limit_s=40.0, interval_s=2.0)
        game_a = coastal.session(cfg)
        game_b = coastal.session(cfg)

        # Bounded advance (steps & until) + exact determinism across independent sessions.
        coastal.advance(game_a, steps=3)
        coastal.advance(game_a, until=10.0)
        coastal.advance(game_b, until=10.0)
        self.assertEqual(game_a.checksum, game_b.checksum)
        self.assertEqual(game_a.time, 10.0)

        # Save to disk and reload with checksum verification.
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "landing-mid.json"
            sig = game_a.save(path)
            loaded = Session.load(path, expected=sig, factories=coastal.FACTORIES)
            self.assertEqual(loaded.checksum, game_a.checksum)

            # Manual takeover of seat 7 on a forked session must not affect loaded/original.
            branch = loaded.fork(manual=[7])
            self.assertEqual(branch.required, (7,))
            view7 = branch.observe(7)
            # Raw enemy referee ID must be rejected by Session isolation.
            raw_enemy_id = branch.observe(2).own[0].id
            with self.assertRaises(ValueError):
                branch.step({7: [Order(view7.own[0].id, "attack", raw_enemy_id)]})
            coastal.advance(
                branch,
                steps=2,
                orders=lambda s: {7: [Order(u.id, "guard") for u in s.observe(7).own if not u.inside]},
            )
            # Hand seat 7 back to native policy and finish.
            branch.control(manual=())
            coastal.advance(branch)
            self.assertTrue(branch.done)

            # Original and reloaded sessions finish identically without contamination.
            coastal.advance(game_a)
            coastal.advance(loaded)
            self.assertEqual(game_a.checksum, loaded.checksum)
            self.assertEqual(coastal.summarize(game_a), coastal.summarize(loaded))


if __name__ == "__main__":
    unittest.main()
