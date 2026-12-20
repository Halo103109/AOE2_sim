"""Integration tests for sim.armies Session factory, pre-allocation budgets, and Formation marching."""
from __future__ import annotations

from copy import deepcopy
import json
from math import hypot
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sim import Grid, Order, Rules, Slot, World
from sim import armies
from sim.armies import _ArmyController, load, play, series, session_factory, setup
from sim.formations import Formation
from sim.session import Limits, ReplayError, Session

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
STANDARD_RULES = Path(__file__).resolve().parent.parent / "standard.json"


class SquadSessionIntegrationTests(unittest.TestCase):
    def test_session_2v1_step_handoff_fork_save_replay_reload_continue(self):
        cfg_path = EXAMPLES / "armies_squad_2v1.json"
        cfg = load(cfg_path)
        factories = {"armies": session_factory()}

        # Verify Session.create works with both inline dict and explicit path input
        # while never persisting source file paths in the serialized archive.
        game = Session.create("armies", cfg_path, seed=7, factories=factories)
        self.assertEqual(game.seats, (2, 5, 9))
        self.assertEqual(game.required, ())
        self.assertNotIn(str(cfg_path).encode(), game.dumps())

        # Native controllers must be real _ArmyController instances and safely deepcopy-able.
        for sid in (2, 5, 9):
            self.assertIsInstance(game._native[sid], _ArmyController)
            cloned = deepcopy(game._native[sid])
            self.assertIsInstance(cloned, _ArmyController)
            self.assertIsNot(cloned, game._native[sid])

        # Advance 4 turns while seats march in Formation; confirm active Formation instances
        # are created and survive deepcopy / Session.fork().
        for _ in range(4):
            game.step()
        for sid in (2, 5, 9):
            self.assertIsNotNone(game._native[sid]._formations["land"])
        fork_during_march = game.fork()
        self.assertEqual(fork_during_march.dumps(), game.dumps())

        # Mid-session handoff: take manual control of seat 5, issue an explicit order,
        # advance, branch via fork(), then hand seat 5 back to native _ArmyController.
        game.control(manual=[5])
        self.assertEqual(game.required, (5,))
        v5 = game.observe(5)
        lead_xbow = v5.own[0]
        game.step({5: [Order(lead_xbow.id, "guard")]})
        self.assertEqual(game.receipts(5)[0].verb, "guard")
        self.assertTrue(game.receipts(5)[0].accepted)

        branch = game.fork()
        branch.step({5: []})
        self.assertEqual(branch.tick, game.tick + game.interval_ticks)
        self.assertNotEqual(branch.checksum, game.checksum)

        # Hand seat 5 back to built-in controller and save mid-match.
        game.control()
        self.assertEqual(game.required, ())
        game.step()

        with TemporaryDirectory() as temp:
            archive = Path(temp) / "squad_2v1_mid.json"
            sig = game.save(archive)
            self.assertEqual(Session.verify(archive, expected=sig, factories=factories), game.turn)

            frames_seat2 = Session.replay(archive, 2, factories=factories)
            self.assertEqual(len(frames_seat2), game.turn.index + 1)
            self.assertEqual(frames_seat2[-1], game.frame(2))

            # Reload without touching Rules.load() or external config files.
            with patch.object(Rules, "load", side_effect=AssertionError("unexpected Rules.load")):
                reloaded_bytes = Session.loads(game.dumps(), expected=sig, factories=factories)
            self.assertEqual(reloaded_bytes.dumps(), game.dumps())

            reloaded_file = Session.load(archive, expected=sig, factories=factories)
            earlier = Session.load(archive, expected=sig, at=3, factories=factories)
            self.assertEqual(earlier.frame(2), frames_seat2[3])

            # Continue both original and reloaded sessions to completion and verify exact parity.
            while not game.done:
                game.step()
            while not reloaded_file.done:
                reloaded_file.step()
            self.assertEqual(game.dumps(), reloaded_file.dumps())
            self.assertEqual(game.referee_report(), reloaded_file.referee_report())
            self.assertEqual(game.referee_events(), reloaded_file.referee_events())

        # Verify attacks occurred, casualties are visible, decisive team settlement,
        # zero friendly fire, and zero rejected commands.
        report = game.referee_report()
        self.assertEqual(report["status"], "win")
        self.assertEqual(report["winners"], [2, 5])
        self.assertGreater(report["events"].get("damage", 0), 0)
        self.assertGreater(report["events"].get("death", 0), 0)
        self.assertEqual(report["events"].get("rejected", 0), 0)
        self.assertTrue(report["players"]["9"]["lost"])
        self.assertTrue(report["players"]["2"]["lost"] or report["players"]["5"]["lost"])

        owners = {}
        w_check, _ = setup(cfg, seed=7)
        for ev in game.referee_events():
            if ev["event"] == "spawn":
                owners[ev["actor"]] = ev["owner"]
            elif ev["event"] in ("fire", "damage"):
                self.assertFalse(w_check.allied(owners[ev["actor"]], owners[ev["target"]]))
            elif ev["event"] == "accepted":
                self.assertEqual(owners[ev["actor"]], ev["owner"])
                if ev["verb"] == "attack":
                    self.assertFalse(w_check.allied(ev["owner"], owners[ev["target"]]))

        # Uninterrupted Session run must match armies.play() identically.
        clean = Session.create("armies", cfg, seed=7, factories=factories)
        while not clean.done:
            clean.step()
        played = play(cfg, seed=7, trace=True)
        self.assertEqual(clean.referee_report()["status"], played["status"])
        self.assertEqual(clean.referee_report()["winners"], played["winners"])
        self.assertEqual(clean.referee_report()["events"], played["events"])
        self.assertEqual(list(clean.referee_events()), played["trace"])

    def test_untrusted_mode_rejected_without_explicit_factory_and_no_path_reads(self):
        cfg = load(EXAMPLES / "armies_squad_2v1.json")
        factories = {"armies": session_factory()}
        game = Session.create("armies", cfg, seed=7, factories=factories)
        game.step()
        blob = game.dumps()

        with self.assertRaisesRegex(ReplayError, "unknown game factory"):
            Session.create("armies", cfg, seed=7)
        with self.assertRaisesRegex(ReplayError, "unknown game factory"):
            Session.loads(blob)

        with TemporaryDirectory() as temp:
            path = Path(temp) / "armies.json"
            game.save(path)
            with self.assertRaisesRegex(ReplayError, "unknown game factory"):
                Session.load(path)
            with self.assertRaisesRegex(ReplayError, "unknown game factory"):
                Session.verify(path)
            with self.assertRaisesRegex(ReplayError, "unknown game factory"):
                Session.replay(path, 2)

        # Direct factory call must reject file paths without opening anything.
        factory = session_factory()
        loaded_rules = Rules.load()
        with patch.object(Path, "open", side_effect=AssertionError("unexpected file read")):
            with self.assertRaisesRegex(ReplayError, "inline config dict"):
                factory(str(EXAMPLES / "armies_squad_2v1.json"), seed=0, rules=loaded_rules, reverse=False)
            with self.assertRaisesRegex(ReplayError, "inline config dict"):
                factory(EXAMPLES / "armies_squad_2v1.json", seed=0, rules=loaded_rules, reverse=False)

    def test_pre_allocation_budget_checks_reject_oversized_inputs_before_allocation(self):
        base = {
            "schema": "sim.armies.v1",
            "map": {"terrain": "open", "width": 32, "height": 20},
            "seats": [
                {"id": 1, "team": 1, "roster": "knight:2"},
                {"id": 2, "team": 2, "roster": "pikeman:2"},
            ],
        }
        rules = Rules.load()
        default_factory = session_factory()

        oversized_entity_configs = [
            dict(base, seats=[{"id": 1, "team": 1, "roster": "knight:1000000000"}, {"id": 2, "team": 2, "roster": "pikeman:1"}]),
            dict(base, seats=[{"id": 1, "team": 1, "roster": ",".join(["knight:1"] * 40000)}, {"id": 2, "team": 2, "roster": "pikeman:1"}]),
            dict(base, seats=[{"id": 1, "team": 1, "roster": {"knight": 10**9}}, {"id": 2, "team": 2, "roster": "pikeman:1"}]),
            dict(base, seats=[{"id": 1, "team": 1, "roster": [["knight", 10**9]]}, {"id": 2, "team": 2, "roster": "pikeman:1"}]),
            dict(base, seats=[{"id": 1, "team": 1, "units": [{"kind": "knight", "count": 10**9}]}, {"id": 2, "team": 2, "roster": "pikeman:1"}]),
        ]
        oversized_map_configs = [
            dict(base, map={"terrain": "open", "width": 10**6, "height": 10**6}),
            dict(base, map={"terrain": "open", "spacing": 10**6}),
            dict(base, map={"terrain": "open", "spacing": 1e308}),
            dict(base, map={"terrain": "shore", "water_y": 10**6}, seats=[
                {"id": 1, "team": 1, "roster": "knight:1,galley:1"},
                {"id": 2, "team": 2, "roster": "pikeman:1,fire_ship:1"},
            ]),
            dict(base, map={"terrain": "open"}, seats=[
                {"id": 1, "team": 1, "pos": [10**6, 10**6], "roster": "knight:1"},
                {"id": 2, "team": 2, "roster": "pikeman:1"},
            ]),
            dict(base, map={"terrain": "open"}, seats=[
                {"id": 1, "team": 1, "units": [{"kind": "tower", "pos": [10**6, 10**6]}]},
                {"id": 2, "team": 2, "roster": "pikeman:1"},
            ]),
        ]

        # None of Grid.plain, _formation_queue, or World may be called when budgets are exceeded.
        with (
            patch.object(Grid, "plain", side_effect=AssertionError("allocated map before budget check")),
            patch.object(armies, "_formation_queue", side_effect=AssertionError("expanded roster before budget check")),
            patch.object(armies, "World", side_effect=AssertionError("created World before budget check")),
        ):
            for bad in oversized_entity_configs:
                with self.subTest(kind="entities", bad=bad):
                    with self.assertRaisesRegex(ReplayError, "entity budget"):
                        Session.create("armies", bad, factories={"armies": default_factory})
            for bad in oversized_map_configs:
                with self.subTest(kind="cells", bad=bad):
                    with self.assertRaisesRegex(ReplayError, "cell budget"):
                        Session.create("armies", bad, factories={"armies": default_factory})

            # Custom map rows must also be rejected BEFORE Grid(...) validates cells.
            tight_cells = Limits(cells=16)
            custom_big = dict(base, map={"terrain": "custom", "rows": ["." * 10] * 10})
            with patch.object(armies, "Grid", side_effect=AssertionError("constructed Grid before budget check")):
                with self.assertRaisesRegex(ReplayError, "cell budget"):
                    Session.create("armies", custom_big, factories={"armies": session_factory(tight_cells)}, limits=tight_cells)

        # Per-call configurable limits: tight budget rejects normal match; higher budget accepts it.
        tight_entities = Limits(entities=5)  # 2 players + 4 units = 6 > 5
        with self.assertRaisesRegex(ReplayError, "entity budget"):
            Session.create("armies", base, factories={"armies": session_factory(tight_entities)}, limits=tight_entities)

        # Supply structures (e.g. farm) create both a unit and a resource node.
        farm_cfg = dict(
            base,
            seats=[
                {"id": 1, "team": 1, "units": [{"kind": "farm", "pos": [8, 8]}, {"kind": "knight", "pos": [10.5, 8.5]}]},
                {"id": 2, "team": 2, "roster": "pikeman:1"},
            ],
        )
        # 2 players + 3 units + 1 farm node = 6 entities
        with self.assertRaisesRegex(ReplayError, "entity budget"):
            Session.create("armies", farm_cfg, factories={"armies": session_factory(Limits(entities=5))}, limits=Limits(entities=5))
        ok_farm = Session.create("armies", farm_cfg, factories={"armies": session_factory(Limits(entities=6))}, limits=Limits(entities=6))
        self.assertEqual(ok_farm.seats, (1, 2))

        # Generous per-call limit succeeds on base config.
        ok = Session.create("armies", base, factories={"armies": session_factory(Limits(entities=32, cells=2048))}, limits=Limits(entities=32, cells=2048))
        self.assertEqual(ok.seats, (1, 2))
        with self.assertRaises(TypeError):
            session_factory("not-a-limits")
        with self.assertRaisesRegex(ReplayError, "Rules"):
            default_factory(base, seed=0, rules="bad", reverse=False)
        self.assertIsInstance(rules, Rules)

    def test_ffa3_mixed_shore_multi_medium_separation_mirror_and_reproducibility(self):
        cfg = load(EXAMPLES / "armies_squad_ffa3.json")
        factories = {"armies": session_factory()}

        # Verify reproducibility across repeated play() runs and mirror symmetry (reverse=False vs True).
        r0 = play(cfg, seed=7, reverse=False)
        r0_again = play(cfg, seed=7, reverse=False)
        r1 = play(cfg, seed=7, reverse=True)
        self.assertEqual(r0, r0_again)
        self.assertEqual(r0["status"], "win")
        self.assertGreater(r0["events"].get("damage", 0), 0)
        self.assertGreater(r0["events"].get("death", 0), 0)
        self.assertEqual(r0["commands"]["rejected"], 0)
        self.assertEqual(set(r0["teams"]), {"solo:3", "solo:7", "solo:14"})
        self.assertEqual((r0["status"], r0["winners"], r0["teams"], r0["events"], r0["time"]),
                         (r1["status"], r1["winners"], r1["teams"], r1["events"], r1["time"]))
        self.assertEqual(r0["players"]["3"]["formation"], {"shape": "column", "spacing": 1.2})
        self.assertEqual(r0["players"]["7"]["formation"], {"shape": "staggered", "spacing": 1.3})
        self.assertEqual(r0["players"]["14"]["formation"], {"shape": "spread", "spacing": 1.35})

        # Verify Session mirror symmetry & mid-match save/replay on 3-way mixed land+water shore map.
        s0 = Session.create("armies", cfg, seed=7, reverse=False, factories=factories)
        s1 = Session.create("armies", cfg, seed=7, reverse=True, factories=factories)
        for _ in range(6):
            s0.step()
            s1.step()
        # Both land and water formations must exist independently on seat 3.
        bot3 = s0._native[3]
        self.assertIsNotNone(bot3._formations["land"])
        self.assertIsNotNone(bot3._formations["water"])
        self.assertIsNot(bot3._formations["land"], bot3._formations["water"])

        # Mid-match save + reload + continue on mixed formation session.
        reloaded = Session.loads(s0.dumps(), expected=s0.checksum, factories=factories)
        while not s0.done:
            s0.step()
        while not reloaded.done:
            reloaded.step()
        while not s1.done:
            s1.step()
        self.assertEqual(s0.dumps(), reloaded.dumps())
        self.assertEqual(s0.referee_report()["winners"], s1.referee_report()["winners"])
        self.assertEqual(s0.referee_report()["events"], s1.referee_report()["events"])
        self.assertEqual(s0.referee_report()["time"], s1.referee_report()["time"])

        # Verify rotations sweep with formations has zero direction disagreements and decisive wins.
        sweep = series(cfg, seed=7, repeats=1, rotations=True, reverse_pairs=True)
        self.assertEqual(sweep["games"], 6)
        self.assertEqual(sweep["direction_disagreements"], 0)
        self.assertNotIn("timeout", sweep["counts"])

    def test_multi_medium_contact_only_breaks_engaged_medium_formation(self):
        # Seat 1 has land (knights) + water (galleys) with formation="line".
        # Seat 2 has a land unit positioned close enough to seat 1's land units so land spots it
        # immediately, while water enemy is far away outside sight.
        cfg = {
            "schema": "sim.armies.v1",
            "map": {"terrain": "shore", "width": 56, "height": 32, "water_y": 16},
            "limit_s": 60,
            "seats": [
                {
                    "id": 1,
                    "team": 1,
                    "tactic": "focus",
                    "formation": {"shape": "line", "spacing": 1.2},
                    "pos": {"land": [10.5, 6.5], "water": [10.5, 24.5]},
                    "roster": "knight:3,galley:3",
                },
                {
                    "id": 2,
                    "team": 2,
                    "tactic": "guard",
                    "pos": {"land": [13.5, 6.5], "water": [48.5, 24.5]},
                    "roster": "militia:2,galley:2",
                },
            ],
        }
        w, bots = setup(cfg, seed=1)
        view1 = w.observe(1)
        cmds = tuple(bots[1](view1))
        own_by_id = {u.id: u for u in view1.own}
        land_cmds = [c for c in cmds if own_by_id[c.actor].kind == "knight"]
        water_cmds = [c for c in cmds if own_by_id[c.actor].kind == "galley"]

        # Land knights immediately engage visible land enemy with focus "attack",
        # while water galleys remain in Formation marching ("assault" to formation slots).
        self.assertTrue(land_cmds)
        self.assertTrue(all(c.verb == "attack" for c in land_cmds))
        self.assertTrue(water_cmds)
        self.assertTrue(all(c.verb == "assault" for c in water_cmds))
        self.assertIsNone(bots[1]._formations["land"])
        self.assertIsNotNone(bots[1]._formations["water"])

    def test_formation_arrival_contact_handoff_external_override_fog_and_default_unchanged(self):
        # 1. Default behavior without "formation" is completely unchanged.
        default_cfg = load(EXAMPLES / "armies_2v1.json")
        w_def, bots_def = setup(default_cfg, seed=7)
        for sid in (2, 5, 9):
            self.assertIsNone(bots_def[sid].formation)
        r_def = play(default_cfg, seed=7)
        self.assertNotIn("formation", r_def["players"]["2"])
        self.assertNotIn("formation", r_def["config"]["seats"][0])

        # 2. Formation march -> enemy contact handoff (with slow ram pacing) & fog isolation.
        march_cfg = {
            "schema": "sim.armies.v1",
            "map": {"terrain": "open", "width": 52, "height": 26},
            "limit_s": 120,
            "seats": [
                {
                    "id": 1,
                    "team": 1,
                    "tactic": "focus",
                    "formation": {"shape": "line", "spacing": 1.3},
                    "pos": [6.5, 13.0],
                    "roster": "knight:3,archer:2,ram:1",
                },
                {
                    "id": 2,
                    "team": 2,
                    "tactic": "guard",
                    "pos": [44.5, 13.0],
                    "roster": "militia:3",
                },
            ],
        }
        # Fog isolation: hidden enemy reinforcements outside sight cannot change initial orders.
        alt_cfg = deepcopy(march_cfg)
        alt_cfg["seats"][1]["roster"] = "militia:3,knight:5"
        wa, bots_a = setup(march_cfg, seed=5)
        wb, bots_b = setup(alt_cfg, seed=5)
        self.assertEqual(wa.observe(1), wb.observe(1))
        self.assertEqual(tuple(bots_a[1](wa.observe(1))), tuple(bots_b[1](wb.observe(1))))

        # Run step-by-step and verify: starts in Formation march, waits for slow ram,
        # then switches cleanly to tactical "attack" on enemy contact and settles.
        w, bots = setup(march_cfg, seed=5)
        saw_formation_march = False
        saw_waiting_for_ram = False
        saw_tactical_attack = False
        for _ in range(90):
            if w.outcome is not None:
                break
            v1 = w.observe(1)
            c1 = tuple(bots[1](v1))
            c2 = tuple(bots[2](w.observe(2)))
            if bots[1]._formations["land"] is not None:
                saw_formation_march = True
                if bots[1]._formations["land"].waiting:
                    saw_waiting_for_ram = True
            if any(o.verb == "attack" for o in c1):
                saw_tactical_attack = True
                self.assertIsNone(bots[1]._formations["land"])
            receipts = w.advance({1: c1, 2: c2}, until=w.time + 1.0)
            self.assertFalse(any(reason for _, _, reason in receipts))
        self.assertTrue(saw_formation_march)
        self.assertTrue(saw_waiting_for_ram)
        self.assertTrue(saw_tactical_attack)
        self.assertIsNotNone(w.outcome)
        self.assertEqual(w.outcome["status"], "win")
        self.assertEqual(w.outcome["winners"], [1])

        # 3. Single-waypoint arrival releases formation to tactical guard cleanly.
        arrival_cfg = {
            "schema": "sim.armies.v1",
            "map": {"terrain": "open", "width": 24, "height": 18},
            "limit_s": 40,
            "victory": "sandbox",
            "seats": [
                {
                    "id": 1,
                    "team": 1,
                    "tactic": "focus",
                    "formation": "box",
                    "pos": [6.5, 9.0],
                    "roster": "knight:3",
                },
                {
                    "id": 2,
                    "team": 1,
                    "tactic": "guard",
                    "pos": [17.5, 9.0],
                    "roster": "militia:1",
                },
            ],
        }
        w_arr, bots_arr = setup(arrival_cfg, seed=2)
        # Collapse seat 1 waypoints to a single reachable point so arrival handoff triggers directly.
        bots_arr[1].waypoints["land"] = ((12.5, 9.0),)
        released_to_guard = False
        for _ in range(25):
            v1 = w_arr.observe(1)
            c1 = tuple(bots_arr[1](v1))
            w_arr.advance({1: c1, 2: ()}, until=w_arr.time + 1.0)
            if bots_arr[1]._formations["land"] is None and all(u.order.verb == "guard" for u in w_arr.observe(1).own):
                released_to_guard = True
                break
        self.assertTrue(released_to_guard)

        # 4. Manual / external controllers are NOT overridden by seat formation config.
        def hold_only(view):
            return [Order(u.id, "guard") for u in view.own if u.order.verb != "guard"]

        ext_res = play(march_cfg, seed=5, controllers={1: hold_only})
        self.assertEqual(ext_res["status"], "timeout")
        self.assertEqual(ext_res["players"]["1"]["tactic"], "external")
        self.assertNotIn("formation", ext_res["players"]["1"])

        s_manual = Session.create(
            "armies", march_cfg, seed=5, manual=[1], factories={"armies": session_factory()}
        )
        start_pos = {u.id: u.pos for u in s_manual.observe(1).own}
        for _ in range(5):
            s_manual.step({1: []})
        self.assertEqual({u.id: u.pos for u in s_manual.observe(1).own}, start_pos)

        # 5. Invalid formation configurations are strictly rejected.
        for bad_form in ("triangle", "", {}, {"shape": "bad"}, {"shape": "line", "spacing": 0},
                         {"spacing": -1.5}, {"spacing": True}, {"spacing": float("inf")},
                         {"shape": "line", "unknown": 1}, 42):
            bad = deepcopy(march_cfg)
            bad["seats"][0]["formation"] = bad_form
            with self.subTest(bad_form=bad_form):
                with self.assertRaises(ValueError):
                    setup(bad)

    def test_formation_profile_and_tech_replacement_dependency_graph(self):
        std_rules = Rules.load(STANDARD_RULES)

        # 1. Formation directly honors rules.profile(civ, techs) and re-plans when a tech
        # researches mid-march (both stat effects and unit-kind conversions/replacements).
        grid = Grid.plain(48, 22, water_y=12)
        w = World(
            grid,
            [Slot(1, civ="maritime", age=3, stock=[1000, 1000, 1000, 1000], facing=1)],
            rules=std_rules,
            seed=3,
        )
        dock = w.spawn(1, "dock", (4.5, 14.5))
        g1 = w.spawn(1, "galley", (7.5, 15.5))
        g2 = w.spawn(1, "galley", (7.5, 17.5))
        f1 = w.spawn(1, "fire_ship", (8.5, 16.5))

        form = Formation(
            std_rules,
            grid.rows,
            [g1, g2, f1],
            (38.5, 16.5),
            shape="line",
            verb="move",
            spacing=1.2,
            facing=1,
        )
        # Kick off march AND start researching naval_drill (converts galley -> war_galley,
        # fire_ship -> heavy_fire_ship) at the dock.
        init_cmds = form.update(w.observe(1))
        self.assertFalse(any(r for _, _, r in w.issue({1: (*init_cmds, Order(dock, "research", item="naval_drill"))})))
        initial_sig = form._planned_sig
        self.assertEqual(initial_sig[0][0], "maritime")

        upgraded = False
        for _ in range(260):
            w.step()
            v = w.observe(1)
            cmds = form.update(v)
            self.assertFalse(any(r for _, _, r in w.issue({1: cmds})))
            if "naval_drill" in v.techs:
                upgraded = True
                break
        self.assertTrue(upgraded)
        # Verify unit kinds upgraded in-place AND Formation updated its cached profile & planned_sig!
        self.assertEqual(w.units[g1].kind, "war_galley")
        self.assertEqual(w.units[f1].kind, "heavy_fire_ship")
        self.assertNotEqual(form._planned_sig, initial_sig)
        self.assertIn("naval_drill", form._profile_key[1])
        # Maritime speed multiplier from rules.profile is reflected in cached types.
        self.assertAlmostEqual(
            form._types["war_galley"].speed,
            std_rules.types["war_galley"].speed * 1.08,
            places=6,
        )

        # 2. armies + Session with standard.json tech upgrades (cavalier_line, naval_drill) & formations.
        std_cfg = {
            "schema": "sim.armies.v1",
            "map": {"terrain": "shore", "width": 52, "height": 30, "water_y": 15},
            "limit_s": 120,
            "seats": [
                {
                    "id": 1,
                    "team": 1,
                    "age": 4,
                    "techs": ["cavalier_line", "naval_drill"],
                    "tactic": "focus",
                    "formation": {"shape": "line", "spacing": 1.25},
                    "roster": "knight:3,galley:2,fire_ship:1",
                },
                {
                    "id": 2,
                    "team": 2,
                    "age": 3,
                    "techs": ["weapons_drill"],
                    "tactic": "charge",
                    "formation": "column",
                    "roster": "militia:4,galley:2",
                },
            ],
        }
        factories = {"armies": session_factory()}
        sess = Session.create("armies", std_cfg, seed=9, rules=std_rules, factories=factories)
        self.assertEqual({u.kind for u in sess.observe(1).own}, {"cavalier", "war_galley", "heavy_fire_ship"})
        self.assertEqual({u.kind for u in sess.observe(2).own}, {"swordsman", "galley"})
        for _ in range(5):
            sess.step()
        reloaded = Session.loads(sess.dumps(), expected=sess.checksum, factories=factories)
        while not sess.done:
            sess.step()
        while not reloaded.done:
            reloaded.step()
        self.assertEqual(sess.dumps(), reloaded.dumps())
        self.assertEqual(sess.turn.status, "win")
        self.assertEqual(sess.turn.winners, (1,))

    def test_cli_and_python_play_work_with_formation_example(self):
        cfg_file = EXAMPLES / "armies_squad_2v1.json"
        proc = subprocess.run(
            [sys.executable, "-E", "-S", "-B", "-m", "sim.armies", str(cfg_file), "--seed", "7"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        cli_report = json.loads(proc.stdout)
        py_report = play(load(cfg_file), seed=7)
        self.assertEqual(cli_report["status"], "win")
        self.assertEqual(cli_report["winners"], py_report["winners"])
        self.assertEqual(cli_report["teams"], py_report["teams"])
        self.assertEqual(cli_report["state"], py_report["state"])
        self.assertEqual(cli_report["events"], py_report["events"])
        self.assertEqual(cli_report["commands"]["rejected"], 0)


if __name__ == "__main__":
    unittest.main()
