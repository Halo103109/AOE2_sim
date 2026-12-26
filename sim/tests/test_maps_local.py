"""Opt-in real input tests. No fixtures are downloaded, shipped or uploaded.

AOE2_MAP_SAMPLES must contain the public de-62.0 test recording from aoc-mgz.
AOE2_TEST_PROFILES must point to the verified parent of live-v1. The controller
test also needs AOE2_STUDIO_AI with a real registered Immortal package.
"""
from __future__ import annotations

from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from sim import converted
from sim.maps.library import Library, preview
from sim.maps.metrics import measure
from sim.maps.setup import lobby
from sim.studio.archive import Store
from sim.studio.branch import freeze
from sim.studio.room import Room
from sim.studio.scenes import build

SAMPLES = os.getenv("AOE2_MAP_SAMPLES")
PROFILES = os.getenv("AOE2_TEST_PROFILES")
SCRIPTS = os.getenv("AOE2_STUDIO_AI")
FIXTURE = "de-62.0.aoe2record"
CHECKSUM = "3fdf12d98c8a27c7cf552b1b63b50f5621476249613217a93345befa4a91bfbb"


def assert_ai_pair(self, root, card):
    """Check two fresh processes and a policy swap with the real script and map."""
    def cli(*args):
        argv = [sys.executable, "-B", "-X", "utf8", "-m", "sim.maps", "--profiles", PROFILES,
                "--data-dir", str(root), "--ai-config", SCRIPTS, *args, "--ack-diagnostic"]
        proc = subprocess.run(argv, capture_output=True, timeout=240, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf8", errors="replace")[-1200:])
        return json.loads(proc.stdout)

    pair = [os.getenv("AOE2_MAP_AI", "immortal"), "builtin"]
    start = ["play", card["id"], "--ai", ",".join(pair), "--ticks", "240"]
    run = cli(*start, "--checkpoint", "120", "--save")
    resume = cli("resume", run["replay"], "--from-tick", "120", "--ticks", "120")
    self.assertEqual(run["tick"], 240)
    self.assertIn(120, run["points"])
    self.assertEqual(resume["fromTick"], 120)
    self.assertGreater(run["eventsChecked"], 0)
    for key in ("state", "checksum", "events", "eventsAfterTick", "eventsChecked", "orderedEvents"):
        self.assertEqual(run[key], resume[key], key)
    swapped = cli(*start, "--swap")
    self.assertEqual(swapped["initial"], run["initial"])
    for k in ("1", "2"):
        for key in ("totals", "stock", "orders", "decisions", "explored", "knownTrees"):
            self.assertEqual(run["players"][k][key], resume["players"][k][key])
        for key in ("civ", "team", "initialView"):
            self.assertEqual(run["players"][k][key], swapped["players"][k][key])
    for result, keys in ((run, pair), (swapped, pair[::-1])):
        self.assertFalse(result["trainingEligible"])
        self.assertEqual(result["mapKey"], card["id"])
        for i, key in enumerate(keys, 1):
            seat = result["players"][str(i)]
            self.assertEqual(seat["ai"], key)
            self.assertEqual(seat["initialView"]["enemies"], 0)
            self.assertEqual(seat["initialView"]["allied"], 0)
            scans = seat["interval"]
            self.assertEqual(scans["approximateCalls"], seat["approximateCalls"])
            self.assertEqual(scans["rejected"], seat["rejected"])
            self.assertEqual(bool(scans["firstRejection"]), bool(seat["rejected"]))
            if key != "builtin" and seat["approximateCalls"]:
                self.assertTrue(scans["firstApproximation"]["code"])
                self.assertGreaterEqual(scans["firstApproximation"]["tick"], 0)
            since = resume["players"][str(i)]["interval"] if result is run else None
            if since and since["firstApproximation"]:
                self.assertGreaterEqual(since["firstApproximation"]["tick"], resume["fromTick"])
            self.assertLess(seat["initialView"]["trees"], card["counts"]["trees"])
            self.assertLess(seat["initialView"]["explored"], card["width"]*card["height"])
            self.assertGreaterEqual(seat["explored"], seat["initialView"]["explored"])
            self.assertGreater(seat["orders"] - seat["rejected"], 0)
            self.assertGreater(seat["moved"], 0)
            self.assertGreater(sum(seat["totals"]["delivered"]), 0)


@unittest.skipUnless(SAMPLES and PROFILES, "needs a real recording and a verified live-v1 folder")
class RealOpening(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = Path(SAMPLES)
        cls.root = Path(cls.enterClassContext(TemporaryDirectory()))
        cls.profile = converted.load("match", Path(PROFILES))
        cls.library = Library(cls.profile, cls.root)
        body = (cls.folder / FIXTURE).read_bytes()
        if sha256(body).hexdigest() != CHECKSUM:
            raise AssertionError("Please select the pinned public de-62.0 fixture")
        cls.card = cls.library.add(FIXTURE, body)
        cls.identity = cls.card["id"]
        cls.doc = cls.library.get(cls.identity)

    def test_real_header_matches_preview_and_runtime(self):
        from mgz.fast import header
        # Also use the full reader on the pinned public fixture independently
        # of our bounded initial-section path.
        with (self.folder / FIXTURE).open("rb") as f:
            rec = header.parse(f)
        original = self.doc["original"]["objects"]
        self.assertEqual(len(original), 2336)
        self.assertEqual(Counter((u["ref"], u["id"], *u["pos"]) for u in original),
                         Counter((o["instance_id"], o["object_id"], o["position"]["x"], o["position"]["y"])
                                 for p in rec["players"] for o in p["objects"]))
        self.assertEqual(self.card["source"]["build"], 118476)
        self.assertEqual(self.card["source"]["seed"], -2083294466)
        self.assertEqual(self.card["source"]["seed"], rec["lobby"]["seed"])
        self.assertEqual(self.card["source"]["mapId"], 9)
        self.assertFalse(self.card["blocked"])
        self.assertFalse(self.card["trainingEligible"])
        self.assertEqual(self.card["supply"], dict(food=6780, wood=171110, gold=28800, stone=8400))
        self.assertEqual(self.card["counts"], dict(units=10, nodes=1817, trees=1711, animals=38,
                                                    relics=5, water=23, fords=40))
        self.assertEqual(self.doc["starts"], {"1": [61, 19], "2": [86, 89]})
        view = preview(self.doc)
        ids = [v for row in view["terrainIds"] for v in row]
        heights = [v for row in view["heights"] for v in row]
        self.assertEqual(list(zip(ids, heights)), [(k & 255, z) for k, z in rec["map"]["tiles"]])
        self.assertEqual(len(ids), 120**2)
        cfg = lobby(self.doc, self.identity, acknowledge=True)
        w = build(cfg, self.profile, maps=self.library).world
        self.assertEqual(tuple(view["rows"]), w.grid.rows)
        self.assertEqual(tuple(map(tuple, view["heights"])), w.grid.heights)
        self.assertEqual(set(map(tuple, view["forest"])), w.grid.forest)
        self.assertTrue(all(not w.grid.open(x, y, "land") for x, y in w.grid.forest))
        self.assertEqual(Counter((u.owner, u.kind, *u.pos) for u in w.units.values()),
                         Counter((i, k, *p) for i, k, p in view["units"]))
        self.assertEqual(Counter((u.amount, *u.pos) for u in w.nodes.values()),
                         Counter((a, *p) for _, a, p in view["sites"]))
        for i in w.players:
            self.assertEqual(w.players[i].stock, [200, 200, 100, 200])
            self.assertEqual(w.players[i].slot.team, i)
            self.assertFalse(w.observe(i).visible)
            self.assertLess(len(w.players[i].resources), len(w.nodes))
        self.assertEqual([w.players[i].slot.civ for i in (1, 2)], ["celts", "ethiopians"])

    def test_no_top_up_normalization_or_review_bypass(self):
        cfg = lobby(self.doc, self.identity)
        with self.assertRaisesRegex(ValueError, "诊断"):
            build(cfg, self.profile, maps=self.library)
        cfg["mapReview"] = True
        for patch in (dict(stock=[1, 2, 3, 4]), dict(terrain="open"), dict(wildlife=True),
                      dict(rows=["."*120]*120), dict(cap=201)):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                build({**cfg, **patch}, self.profile, maps=self.library)
        cfg["seats"][0]["civ"] = "britons"
        with self.assertRaisesRegex(ValueError, "文明"):
            build(cfg, self.profile, maps=self.library)

    def test_same_process_branch_and_missing_map(self):
        room = Room({"match": self.profile}, Store(self.root), maps=self.library)
        cfg = lobby(self.doc, self.identity, acknowledge=True)
        room.command(dict(id=1, op="load", config=cfg))
        room.battle.advance(10, sampled=room.sample)
        point = freeze(room.battle)
        room.points.capture(room.battle, True)
        room.battle.advance(20, sampled=room.sample)
        end = freeze(room.battle)
        room.command(dict(id=2, op="branch", tick=10))
        self.assertEqual(point.state, freeze(room.battle).state)
        parent = room.battle.run["parent"]["replay"]
        room.battle.advance(20, sampled=room.sample)
        self.assertEqual(end.state, freeze(room.battle).state)
        with TemporaryDirectory() as tmp:
            empty = Room({"match": self.profile}, room.store, maps=Library(self.profile, tmp))
            with self.assertRaisesRegex(ValueError, "缺少已绑定"):
                empty.command(dict(id=1, op="branch", replay=parent, tick=10))
            self.assertIsNone(empty.battle)

    @unittest.skipUnless(SCRIPTS, "set AOE2_STUDIO_AI to a registry containing Immortal")
    def test_cross_process_events_ledger_and_ai_swap(self):
        assert_ai_pair(self, self.root, self.card)

    def test_real_community_inputs_when_available(self):
        scenario = self.folder / "chapter_1.aoe2scenario"
        script = self.folder / "simple_arabia.rms"
        if not (scenario.exists() and script.exists()):
            self.skipTest("additional opt-in community files not selected")
        card = self.library.add(scenario.name, scenario.read_bytes())
        self.assertTrue(card["blocked"])
        self.assertIn("triggers", {r["code"] for r in card["issues"]})
        self.assertIsNotNone(preview(self.library.get(card["id"])))
        params = dict(players=2, size=120, seed=self.card["source"]["seed"])
        a = self.library.add(script.name, script.read_bytes(), **params)
        b = self.library.add(script.name, script.read_bytes(), **params)
        self.assertEqual(a["id"], b["id"])
        self.assertIn("no_workers", {r["code"] for r in a["issues"]})
        stats = measure(self.library.get(a["id"]), self.doc, profile=self.profile)
        self.assertTrue(stats["comparison"]["comparableSeedAndSize"])
        self.assertGreater(stats["comparison"]["heightChanged"], 0)
        self.assertEqual(stats["deSeedParity"], "not_verified")
