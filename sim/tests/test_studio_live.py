"""Studio integration uses only an explicit local joint conversion. No game or training."""
from __future__ import annotations

from argparse import Namespace
from contextlib import chdir
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sim import converted
from sim.per.sources import MappingSource
from sim.run import run
from sim.studio.archive import Store, Tape
from sim.studio.battle import Battle
from sim.studio.clock import Pacer
from sim.studio.packages import LocalAI
from sim.studio.room import Room
from sim.studio.scenes import build

LOCAL = os.environ.get("AOE2_TEST_PROFILES")
if LOCAL:
    LOCAL = Path(LOCAL).resolve()
REASON = "set AOE2_TEST_PROFILES to local live-v1 parent"
ARENA = dict(mode="arena", limit_s=25, seats=[{}, {}], rows=["." * 32] * 18,
             units=[dict(owner=1, kind="archer", pos=[5, 9]),
                    dict(owner=2, kind="skirmisher", pos=[24, 9])])
MATCH = dict(mode="match", limit_s=24, seats=[{}, {}])


class Defaults(unittest.TestCase):
    def test_no_reference_fallback(self):
        with TemporaryDirectory() as d, chdir(d), patch.dict(os.environ):
            os.environ.pop(converted.KEY, None)
            for mode in ("match", "arena"):
                with self.assertRaisesRegex(ValueError, "缺少转换档"):
                    converted.load(mode)
            Path(".env").write_text("AOE2_PROFILE_DIR=missing\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "缺少转换档"):
                converted.configured("match", Namespace(rules=None))

    def test_clock_rates_and_capped_backlog(self):
        for speed in (.25, .5, 1, 2, 4, 8, 16):
            pacer = Pacer()
            self.assertEqual(sum(pacer.due(i / 64, 4, speed) for i in range(1, 257)), 16 * speed)
            self.assertEqual(pacer.measure(4, speed * 16, 4), speed)
            self.assertLessEqual(pacer.due(500, 4, speed), 8)
        self.assertEqual(Pacer().due(1, 4, 0), 8)
        with self.assertRaises(ValueError):
            Pacer().due(2, 4, 3)


def profiles():
    return {mode: converted.load(mode, LOCAL) for mode in ("match", "arena")}


@unittest.skipUnless(LOCAL, REASON)
class Live(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.profiles = profiles()

    def setUp(self):
        self.room = Room(self.profiles, Store(self.enterContext(TemporaryDirectory())))
        self.seq = 0

    def send(self, op, **kw):
        self.seq += 1
        return self.room.command(dict(id=self.seq, op=op, **kw))

    def test_joint_conversion_and_failed_substitutions(self):
        for mode, profile in self.profiles.items():
            rules = profile.rules
            self.assertEqual(rules.fingerprint, converted.LIVE)
            self.assertEqual((len(rules.types), len(rules.techs), len(rules.civilizations)), (143, 113, 56))
            self.assertEqual(rules.types["fishing_ship"].hp, 50)
            self.assertEqual(rules.types["skirmisher"].accuracy, .90)
            self.assertEqual(rules.types["tower"].cost[1], 35)
            self.assertIn("bombard_cannon", rules.types)
            self.assertIn("fish_trap", rules.types)
            self.assertIn("ballistics", rules.techs)
            with self.assertRaisesRegex(ValueError, "配套机制"):
                converted.verified(mode, rules, {})
            with self.assertRaisesRegex(ValueError, "规则指纹"):
                from sim.rules import Rules
                converted.verified(mode, Rules.from_dict(dict(rules.export(), label="changed")), profile.options)
            index = converted.load_index(profile)
            self.assertEqual(index["rules_sha256"], rules.fingerprint)
        book = self.profiles["match"].options["systems"]
        self.assertEqual(len(book["projectiles"]["weapons"]), 64)
        self.assertEqual(len(book["battlefield"]["weapons"]), 8)
        self.assertIn("elevation", book["battlefield"])
        self.assertIn("harvest", book)

    def test_command_line_and_scenario_pin(self):
        with patch.dict(os.environ, {converted.KEY: str(LOCAL)}):
            for mode in ("match", "arena"):
                args = Namespace(rules=None)
                pair = converted.configured(mode, args)
                self.assertEqual(args.rules, pair.rules_path)
                self.assertEqual(args.openings if mode == "match" else args.systems, pair.options_path)
                args.rules = Path(__file__).parents[1] / "standard.json"
                with self.assertRaisesRegex(ValueError, "拒绝替换"):
                    converted.configured(mode, args)
            with self.assertRaisesRegex(ValueError, "配套机制"):
                converted.apply_systems({"systems": {}}, self.profiles["arena"])

    def test_tampered_file_or_index_is_rejected(self):
        from dataclasses import replace
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "live-v1"
            path.mkdir()
            pair = self.profiles["arena"]
            rules_file = path / "rules.json"
            rules_file.write_bytes(pair.rules_path.read_bytes())
            (path / "systems.json").write_text("{}", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "指纹"):
                converted.load("arena", tmp)
            (path / "lookup.json").write_text("{}", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "索引"):
                converted.load_index(replace(pair, rules_path=rules_file))

    def test_live_matches_headless_and_archive_contains_end(self):
        for cfg in (ARENA, MATCH):
            with self.subTest(mode=cfg["mode"]):
                state = self.send("load", config=cfg)
                live = self.room.battle
                self.assertEqual(state["meta"]["rules"], converted.LIVE)
                self.assertTrue(live.world.systems.projectiles)
                self.assertIsNotNone(live.world.systems.timing)
                self.assertEqual(live.world.systems.harvest is not None, cfg["mode"] == "match")
                for rate in (.25, .5, 1, 2, 4, 8, 16, 0):
                    self.send("speed", speed=rate)
                    self.send("tick")
                live.advance(200, sampled=self.room.tape.capture)
                self.room.finish()
                self.assertFalse(live.error)
                self.assertTrue(live.closed)
                reference = build(cfg, self.profiles[cfg["mode"]])
                run(reference.world, reference.controllers, interval=3 if cfg is MATCH else 1)
                self.assertEqual(live.world.checksum(), reference.world.checksum())
                replay = json.loads(self.room.store.read(self.room.saved))
                self.assertEqual(replay["frames"][0]["tick"], 0)
                self.assertEqual(replay["frames"][-1]["tick"], live.world.tick)
                self.assertEqual(replay["summary"]["checksum"], live.world.checksum())
                self.assertFalse(replay["summary"]["modified"])
                self.assertEqual(self.send("save")["saved"], self.room.saved)
        self.assertEqual(len(self.room.store.listing()), 2)

    def test_teams_and_real_controller_periods(self):
        seats = [dict(team=1, civ="britons", difficulty="extreme"),
                 dict(team=1, difficulty="hardest"), dict(team=2, difficulty="standard")]
        for terrain in ("coast", "open", "islands"):
            state = self.send("load", config=dict(MATCH, terrain=terrain, seats=seats))
            self.assertEqual(state["meta"]["periods"], {1: 2, 2: 3, 3: 12})
            self.room.battle.advance(12)
            self.assertEqual(dict(self.room.battle.decisions), {1: 6, 2: 4, 3: 1})
            self.assertFalse(self.room.battle.error)
            self.assertEqual([s["team"] for s in state["frame"]["stats"]], [1, 1, 2])

    def test_new_batch_and_matrix_jobs_bind_both_mechanisms(self):
        from sim import matrix
        from sim.rules import digest
        infile = Path(__file__).parents[1] / "examples" / "matrix.json"
        m, a = self.profiles["match"], self.profiles["arena"]
        plan = matrix.build_plan(json.loads(infile.read_bytes()), book=m.options, systems=a.options)
        matrix.validate_plan(plan)
        self.assertEqual(converted.bind_jobs(plan["jobs"], m, a), plan["jobs"])
        self.assertEqual({digest(j.get("book") or j["config"]["systems"]) for j in plan["jobs"]},
                         {converted.BOOK, converted.WEAPONS})
        with self.assertRaises(ValueError):
            converted.bind_jobs([dict(mode="match", book={})], m, a)

    def test_map_preview_uses_actual_positions_without_scanning_script(self):
        class Never:
            def bind(self, *args, **kw):
                raise AssertionError("preview must not bind a script")
        config = dict(MATCH, seats=[dict(ai="per"), {}], reverse=True, terrain="islands")
        stub = build(config, self.profiles["match"], scripts={"per": Never()}, preview=True)
        actual = self.send("load", config=dict(config, seats=[{}, {}]))
        self.assertEqual(stub["rows"], actual["meta"]["rows"])
        self.assertEqual(stub["spawns"], [(u["owner"], u["pos"]) for u in actual["frame"]["units"]
                                          if u["kind"] == "town_center"])
        self.assertEqual(len(stub["spawns"]), 2)

    def test_optional_civ_identifiers_required_before_registering_packages(self):
        from sim.studio.packages import registry
        from sim.per.host_scenario import civ_name
        pair = self.profiles["match"]
        catalog, labels = converted.script_catalog(pair)
        if labels:
            self.assertEqual(len(labels), 55)
            self.assertIn(civ_name("franks"), catalog.unique)
            self.assertNotIn("italians", labels)
            self.assertIn("italians", pair.rules.civilizations)
        with TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "registry.json"
            cfg.write_text(json.dumps({"probe": dict(root=".", entry="p.per", label="Probe",
                                                     require_civ=True)}))
            with self.assertRaisesRegex(ValueError, "civilizations.json"):
                registry(cfg, catalog)
            if labels:
                self.room.scripts = registry(cfg, catalog, labels)
                with self.assertRaisesRegex(ValueError, "科技编号"):
                    self.send("load", config=dict(MATCH, seats=[dict(ai="probe", civ="italians"), {}]))

    def test_bad_load_preserves_live_game(self):
        old = self.send("load", config=ARENA)
        for invalid in (dict(ARENA, seats=[dict(team=1)] * 2),
                        dict(ARENA, seed=True), dict(ARENA, rules="other"),
                        dict(ARENA, seats=[dict(civ="unknown"), {}]),
                        dict(MATCH, seats=[dict(ai="missing"), {}])):
            with self.assertRaises(ValueError):
                self.send("load", config=invalid)
            self.assertEqual(self.send("sync")["meta"], old["meta"])
        self.assertEqual(ARENA["seats"], [{}, {}])

    def test_visibility_pause_and_atomic_edits(self):
        self.send("load", config=ARENA)
        change = dict(op="add", owner=1, kind="knight", points=[[14, 8]])
        self.send("play")
        for op, args in (("edit", {"change": change}), ("tick", {})):
            with self.assertRaises(ValueError):
                self.send(op, **args)
        self.send("pause")
        fog = self.send("view", seat=1)["frame"]
        self.assertEqual({row["owner"] for row in fog["stats"]}, {"1"})
        self.assertNotIn("2", [u["owner"] for u in fog["units"]])
        with self.assertRaisesRegex(ValueError, "全图"):
            self.send("edit", change=change)
        self.send("view", seat=None)
        previous = self.room.battle.world.checksum()
        with self.assertRaises(ValueError):
            self.send("edit", change=dict(change, points=[[14, 8], [14, 8]]))
        self.assertEqual(self.room.battle.world.checksum(), previous)
        state = self.send("edit", change=change)
        knight, = [u for u in state["frame"]["units"] if u["kind"] == "knight"]
        self.send("edit", change=dict(op="move", units=[
            dict(owner=1, id=int(knight["id"][1:]), pos=[15, 7])]))
        self.assertEqual(self.send("decision")["frame"]["tick"], 4)
        saved = self.send("save")["saved"]
        data = json.loads(self.room.store.read(saved))
        self.assertEqual([v["change"]["op"] for v in data["summary"]["interventions"]], ["add", "move"])
        self.assertEqual(len(data["frames"][0]["units"]), 3)
        self.assertTrue(data["summary"]["modified"])
        self.assertIsNone(self.send("tick")["saved"])

    def test_replay_decimation_keeps_first_and_last(self):
        b = Battle(build(ARENA, self.profiles["arena"]))
        tape = Tape(b, budget=10000)
        b.advance(39, sampled=tape.capture)
        saved = self.room.store.save(tape, b).name
        data = json.loads(self.room.store.read(saved))
        self.assertGreater(data["sampleTicks"], 1)
        self.assertEqual((data["frames"][0]["tick"], data["frames"][-1]["tick"]), (0, 39))
        with self.assertRaises(ValueError):
            self.room.store.read("../" + saved)

    def test_per_is_named_in_snapshot_and_failure_never_falls_back(self):
        script = LocalAI("Probe", MappingSource({"p": b"(defrule (true) => (set-goal 42 5))"}), "p")
        self.room.scripts = {"test": script}
        state = self.send("load", config=dict(MATCH, seats=[dict(ai="test", difficulty="extreme"), {}]))
        self.assertIn("difficulty-extreme", state["meta"]["scripts"][1]["defines"])
        self.send("tick")
        self.assertEqual(self.room.battle.latest[1]["fired"], 1)
        self.assertIsNone(self.room.battle.s.controllers[1]._pending)
        self.assertEqual(self.room.battle.latest[1]["totalApproximateCalls"], 0)
        self.assertFalse(self.room.battle.summary()["trainingEligible"])
        def blocked(_):
            raise ValueError("probe failure")
        self.room.battle.s.controllers[1] = blocked
        self.room.battle.advance(8)
        self.assertIn("probe failure", self.room.battle.error)
        self.assertTrue(self.room.battle.closed)
        self.assertFalse(self.room.battle.running)


if __name__ == "__main__":
    unittest.main()
