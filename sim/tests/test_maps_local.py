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
    for key in ("state", "checksum", "events", "eventsAfterTick", "eventsChecked", "orderedEvents", "checkedBlocks",
                "checkedMovement"):
        self.assertEqual(run[key], resume[key], key)
    self.assertEqual(resume["checkedBlocks"]["unassigned"], resume["unassignedBlocks"])
    for k, seat in resume["players"].items():
        self.assertEqual(resume["checkedBlocks"]["seats"][k], seat["interval"]["blocked"])
        self.assertEqual(resume["checkedMovement"][k], seat["interval"]["movement"])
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
        count = result["unassignedBlocks"]
        for p in result["players"].values():
            counts = p["interval"]["blocked"]
            motion = p["interval"]["movement"]
            self.assertEqual(motion["units"]["moved"], p["moved"])
            self.assertEqual(motion["units"]["distance"], p["distance"])
            self.assertEqual(set(motion), {"units", "livestock"})
            self.assertEqual(sum(m["orders"] for m in motion.values()),
                             p["interval"]["acceptedByVerb"].get("move", 0))
            count += counts["events"]
            self.assertEqual(counts["events"], sum(counts["byKind"].values()))
            self.assertEqual(counts["events"], sum(counts["byDestination"].values()))
            self.assertLessEqual(counts["returning"], counts["events"])
            self.assertEqual(sum(counts["byOrder"].values()), counts["events"])
            group = counts["sharedMove"]
            self.assertLessEqual(group["maxActors"], group["events"])
            self.assertLessEqual(2*group["groups"], group["events"])
            self.assertLessEqual(group["events"], counts["events"]-counts["byOrder"].get("other", 0))
        self.assertEqual(count, result["events"].get("blocked", 0))
        for i, key in enumerate(keys, 1):
            seat = result["players"][str(i)]
            self.assertEqual(seat["ai"], key)
            self.assertEqual(seat["initialView"]["enemies"], 0)
            self.assertEqual(seat["initialView"]["allied"], 0)
            scans = seat["interval"]
            self.assertEqual(scans["approximateCalls"], seat["approximateCalls"])
            self.assertEqual(scans["rejected"], seat["rejected"])
            self.assertEqual(bool(scans["firstRejection"]), bool(seat["rejected"]))
            self.assertLessEqual(scans["boardRejections"], scans["rejected"])
            self.assertEqual(bool(scans["firstBoardRejection"]), bool(scans["boardRejections"]))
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
            self.assertEqual(scans["delivered"], seat["totals"]["delivered"])
            self.assertEqual(sum(scans["acceptedByVerb"].values()), seat["orders"]-seat["rejected"])
            self.assertGreater(sum(scans["deliveryEvents"].values()), 0)
            self.assertLessEqual(scans["firstDelivery"]["tick"], scans["lastDeliveryTick"])
            self.assertLessEqual(scans["dropsAlreadyReturning"], scans["acceptedByVerb"].get("drop", 0))
            if since:
                self.assertTrue(all(0 <= x <= y for x, y in zip(since["delivered"], scans["delivered"])))
                if since["firstDelivery"]:
                    self.assertGreaterEqual(since["firstDelivery"]["tick"], resume["fromTick"])


@unittest.skipUnless(os.getenv("AOE2_MAP_EDITOR") and PROFILES, "needs the public eight-seat DE editor fixture")
class RealEditorOpening(unittest.TestCase):
    def test_black_sea_builder_reaches_mill_via_land_without_a_scout(self):
        """Recreate a single decision on the real terrain, not the entire match."""
        from sim import scenario
        from sim.economy import audit
        from sim.maps import fog
        from sim.per import Seat
        from sim.per.host_controller import HostController
        from sim.tests.test_host_vm import script

        folder = Path(self.enterContext(TemporaryDirectory()))
        profile = converted.load("match", Path(PROFILES))
        library = Library(profile, folder)
        path = Path(os.environ["AOE2_MAP_EDITOR"])
        card = library.add(path.name, path.read_bytes(), base_terrain=True)
        self.assertEqual(card["source"]["sha256"],
                         "83f94bb1c76a300f7ea4bd74e8a29bfee2d5501d10cfddd240dd2756724c796b")
        doc = library.get(card["id"])
        original = doc["scenario"]
        # Isolate the mill request from tick 5,046, player one, seed 771.
        # Retain all real terrain, elevations and resource blockers.
        origin = (114.18887301534414, 209.81112698465586)
        config = dict(schema="sim.scenario.v1", map=original["map"], nodes=original["nodes"],
                      hz=2, systems={"construction": {}, "harvest": {}},
                      units=[dict(label="worker", kind="villager", owner=1, pos=origin)],
                      slots=[dict(id=1, age=3, stock=(0, 200, 0, 650)), dict(id=2)])
        w = scenario.reset(config, rules=profile.rules)
        self.addCleanup(audit, w)
        uid, = w.units
        seat = Seat(1, w.grid.rows, {1: doc["starts"]["1"], 2: (120, 120)})
        seat.grid = fog.empty(w)
        ai = HostController(script("""
            (defrule (true) =>
              (set-goal 43 105) (set-goal 44 226)
              (up-build-line 43 43 c: mill)
              (disable-self))
        """), seat, rules=w.rules, allow_approximate=True)
        first = None
        deadlines = set()
        legs, builds = [], []
        for _ in range(140):
            view = w.observe(1)
            fog.refresh(w, {1: ai})
            orders = ai(view) if w.tick % 2 == 0 else ()
            pending = ai.state.memory.get("approaches", {}).get(uid)
            if pending:
                self.assertEqual(pending[:2], ("mill", (105, 226)))
                deadlines.add(pending[3])
            for o in orders:
                if o.verb == "build":
                    builds.append((o.actor, o.item, o.point))
                if o.verb != "move":
                    continue
                x, y = map(int, o.point)
                if first is None:
                    first = o.point
                    self.assertEqual(first, (106.5, 222.5))
                    self.assertEqual(w.grid.rows[y][x], "~")
                    self.assertEqual(seat.grid.explored[y][x], "0")
                else:
                    legs.append(o.point)
                    self.assertEqual(seat.grid.explored[y][x], "1")
                    self.assertTrue(w.routes[1].allows(o.point, "land"))
            w.step({1: orders})
            if not pending:
                break
        self.assertTrue(legs)
        self.assertNotEqual(w.units[uid].pos, origin)
        self.assertEqual(len(deadlines), 1)
        self.assertLess((w.tick-1)*500, min(deadlines))
        self.assertEqual(builds, [(uid, "mill", (105, 226))])
        self.assertEqual(w.observe(1).stock, (0, 100, 0, 650))
        self.assertEqual(w.units[uid].order.verb, "finish")
        self.assertNotIn("approach_watches", ai.state.memory)
        self.assertFalse(ai.blocked)
        w.advance(until=200)
        self.assertEqual(sum(u.kind == "mill" and u.finished for u in w.observe(1).own), 1)
        self.assertEqual(w.observe(1).stock, (0, 100, 0, 650))

    def test_black_sea_mining_camp_waits_for_the_hidden_corner(self):
        """Use the public opening with an actual tick-5324 worker position."""
        from math import floor
        from sim import scenario
        from sim.economy import audit
        from sim.maps import fog
        from sim.per import Seat
        from sim.per.host_controller import HostController
        from sim.tests.test_host_vm import script

        profile = converted.load("match", Path(PROFILES))
        folder = Path(self.enterContext(TemporaryDirectory()))
        library = Library(profile, folder)
        path = Path(os.environ["AOE2_MAP_EDITOR"])
        card = library.add(path.name, path.read_bytes(), base_terrain=True)
        self.assertEqual(card["source"]["sha256"],
                         "83f94bb1c76a300f7ea4bd74e8a29bfee2d5501d10cfddd240dd2756724c796b")
        doc = library.get(card["id"])
        base = doc["scenario"]
        origin = (192.93356565758586, 231.465621560812)
        body = script("""
            (defrule (true) =>
              (set-goal 43 189) (set-goal 44 232)
              (up-build-line 43 43 c: mining-camp)
              (disable-self))
        """)
        starts = []
        for tree in (True, False):
            nodes = [n for n in base["nodes"] if tree or tuple(map(floor, n["pos"])) != (188, 231)]
            self.assertEqual(len(nodes), 6953-int(not tree))
            cfg = dict(schema="sim.scenario.v1", map=base["map"], nodes=nodes, hz=2,
                       systems={"construction": {}, "harvest": {}},
                       units=[dict(label="builder", kind="villager", owner=1, pos=origin)],
                       slots=[dict(id=1, age=3, stock=(21, 885, 84, 79)), dict(id=2)])
            w = scenario.reset(cfg, rules=profile.rules)
            uid, = w.units
            seat = Seat(1, w.grid.rows, {1: doc["starts"]["1"], 2: (120, 120)})
            seat.grid = fog.empty(w)
            ai = HostController(body, seat, rules=w.rules, allow_approximate=True)
            fog.refresh(w, {1: ai})
            fp = sorted(w.grid.footprint((189, 232), 2))
            self.assertEqual([seat.grid.explored[y][x] for x, y in fp], list("0011"))
            self.assertNotIn((188, 231), seat.grid.forest)
            move, = ai(w.observe(1))
            starts.append(move)
            self.assertEqual((move.actor, move.verb), (uid, "move"))
            self.assertEqual(seat.grid.explored[int(move.point[1])][int(move.point[0])], "1")
            w.step({1: [move]})
            fog.refresh(w, {1: ai})
            w.step()
            fog.refresh(w, {1: ai})
            self.assertEqual(w.observe(1).stock[1], 885)
            self.assertEqual((188, 231) in seat.grid.forest, tree)
            orders = ai(w.observe(1))
            if tree:
                self.assertIn(("build", "mining_camp", "site_obstructed"), ai.blocked)
                self.assertFalse(any(o.verb == "build" for o in orders))
            else:
                self.assertTrue(all(seat.grid.explored[y][x] == "1" for x, y in fp))
                self.assertEqual([(o.verb, o.item, o.point) for o in orders], [("build", "mining_camp", (189, 232))])
            w.step({1: orders})
            w.advance(until=110)
            self.assertFalse(any(e["event"] == "rejected" for e in w.events))
            self.assertEqual(sum(u.kind == "mining_camp" and u.finished for u in w.observe(1).own),
                             int(not tree))
            self.assertEqual(w.observe(1).stock, (21, 885 if tree else 785, 84, 79))
            audit(w)
        self.assertEqual(*starts)

    def test_black_sea_worker_approaches_known_tree_without_harvesting(self):
        """Replay two observed P8 coordinates on the public opening with a scout."""
        from math import dist

        from sim import Order, scenario
        from sim.economy import audit
        from sim.maps import fog
        from sim.per import Seat
        from sim.per.host_controller import HostController
        from sim.tests.test_host_vm import script

        folder = Path(self.enterContext(TemporaryDirectory()))
        profile = converted.load("match", Path(PROFILES))
        library = Library(profile, folder)
        path = Path(os.environ["AOE2_MAP_EDITOR"])
        card = library.add(path.name, path.read_bytes(), base_terrain=True)
        self.assertEqual(card["source"]["sha256"],
                         "83f94bb1c76a300f7ea4bd74e8a29bfee2d5501d10cfddd240dd2756724c796b")
        doc = library.get(card["id"])
        original = doc["scenario"]
        # Stand in for the original seat's vision with a scout off the path.
        # Tick 10294 has a free neighbour. At 10308 all eight are blocked.
        for origin, target, edge in (
                ((213.86301798000932, 37.03098452091217), (212, 43), (212.5, 42.5)),
                ((212.5, 42.5), (211, 46), (213.5, 44.5))):
            with self.subTest(target=target):
                beacon = (215.5, max(44.5, target[1]+.5))
                config = dict(schema="sim.scenario.v1", map=original["map"], nodes=original["nodes"],
                              hz=2, systems={"construction": {}, "harvest": {}},
                              units=[dict(label="worker", kind="villager", owner=1, pos=origin),
                                     dict(label="scout", kind="scout", owner=1, pos=beacon)],
                              slots=[dict(id=1, age=3), dict(id=2)])
                w = scenario.reset(config, rules=profile.rules)
                self.addCleanup(audit, w)
                uid, = (u.id for u in w.units.values() if u.kind == "villager")
                seat = Seat(1, w.grid.rows, {1: doc["starts"]["8"], 2: doc["starts"]["1"]}, facing=-1)
                seat.grid = fog.empty(w)
                x, y = target
                ai = HostController(script(f"""
                    (defrule (true) =>
                      (up-full-reset-search)
                      (up-find-local c: villager c: 1)
                      (set-strategic-number 292 5)
                      (set-goal 11 {x}) (set-goal 12 {y})
                      (up-target-point 11 1 -1 -1)
                      (disable-self))
                """), seat, rules=w.rules, allow_approximate=True)
                view = w.observe(1)
                fog.refresh(w, {1: ai})
                self.assertIn(target, seat.grid.forest)
                self.assertFalse(w.routes[1].route(origin, (x+.5, y+.5), "land", 0, -1))
                orders = ai(view)
                self.assertEqual(orders, (Order(uid, "move", point=edge),))
                self.assertIn("order:fixed-tree-edge", ai.state.approximations)
                self.assertEqual(seat.grid.explored[int(edge[1])][int(edge[0])], "1")
                w.step({1: orders})
                w.advance(until=70)
                self.assertEqual(w.units[uid].order.verb, "idle")
                self.assertLessEqual(dist(w.units[uid].pos, edge), 1e-8)
                self.assertFalse(any(w.players[1].totals.get("collected", ())))
                self.assertFalse(w.units[uid].cargo)
                self.assertIn(target, w.grid.forest)

    def test_strict_and_explicit_terrain_match_the_same_original_file(self):
        from sim.economy import audit
        path = Path(os.environ["AOE2_MAP_EDITOR"])
        data = path.read_bytes()
        self.assertEqual(sha256(data).hexdigest(),
                         "83f94bb1c76a300f7ea4bd74e8a29bfee2d5501d10cfddd240dd2756724c796b")
        folder = Path(self.enterContext(TemporaryDirectory()))
        rules = converted.load("match", Path(PROFILES))
        library = Library(rules, folder)
        strict = library.add(path.name, data)
        self.assertTrue(strict["blocked"])
        self.assertEqual({i["code"]: i["count"] for i in strict["issues"] if i["level"] == "block"},
                         {"terrain_86": 2, "terrain_87": 2, "terrain_97": 2})
        locked = library.get(strict["id"])
        with self.assertRaisesRegex(ValueError, "只能预览"):
            build(lobby(locked, strict["id"], acknowledge=True), rules, maps=library)
        card = library.add(path.name, data, base_terrain=True)
        self.assertFalse(card["blocked"])
        self.assertFalse(card["trainingEligible"])
        self.assertTrue(card["source"]["baseTerrain"])
        self.assertNotEqual(strict["id"], card["id"])
        self.assertEqual(card["source"]["sha256"], strict["source"]["sha256"])
        self.assertEqual(card["counts"], dict(units=40, nodes=6953, trees=6362, relics=0,
                                              animals=112, water=15364, fords=3665))
        self.assertIn("large_forest", {i["code"] for i in card["issues"]})
        doc = library.get(card["id"])
        self.assertEqual(doc["original"], locked["original"])
        self.assertEqual(doc["terrainIds"], locked["terrainIds"])
        self.assertEqual(doc["markers"]["terrainLayers"], [[24, 11, 32]])
        self.assertEqual(preview(doc)["terrainLayers"], preview(locked)["terrainLayers"])
        self.assertEqual(doc["terrainIds"][11][24], 0)
        self.assertEqual(sum(bool(o.get("initialFrame")) for o in doc["original"]["objects"]), 8503)
        self.assertEqual({i["code"]: i["count"] for i in card["issues"]
                          if i["code"] in {"editor_frame", "layer_32"}}, {"editor_frame": 8503, "layer_32": 1})
        self.assertEqual(doc["scenario"]["map"]["heights"], locked["scenario"]["map"]["heights"])
        self.assertEqual(doc["scenario"]["nodes"], locked["scenario"]["nodes"])
        self.assertEqual(doc["scenario"]["units"], locked["scenario"]["units"])
        grid = doc["scenario"]["map"]["rows"]
        old = locked["scenario"]["map"]["rows"]
        changes = Counter((doc["terrainIds"][y][x], a, b) for y in range(240)
                          for x, (a, b) in enumerate(zip(old[y], grid[y], strict=True)) if a != b)
        self.assertEqual(changes, {(86, "#", "."): 2, (87, "#", "."): 2, (97, "#", "~"): 2})
        cfg = lobby(doc, card["id"], acknowledge=True)
        world = build(cfg, rules, maps=library).world
        audit(world)
        view = preview(doc)
        self.assertEqual(world.grid.rows, tuple(view["rows"]))
        self.assertEqual(world.grid.heights, tuple(map(tuple, view["heights"])))
        self.assertEqual(world.grid.forest, set(map(tuple, view["forest"])))
        self.assertEqual(Counter((n.amount, *n.pos) for n in world.nodes.values()),
                         Counter((amount, *pos) for _, amount, pos in view["sites"]))
        self.assertEqual(Counter((u.owner, u.kind, *u.pos) for u in world.units.values()),
                         Counter((i, k, *p) for i, k, p in view["units"]))
        self.assertEqual(len(world.players), 8)
        for i, player in world.players.items():
            self.assertEqual(player.stock, [0, 0, 0, 0])
            self.assertEqual(Counter(u.kind for u in world.units.values() if u.owner == i),
                             {"town_center": 1, "villager": 3, "scout": 1})
            self.assertLess(len(world.observe(i).resources), 6953)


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

    def test_static_worker_access_on_recording_matches_routes(self):
        from math import dist
        from sim.maps.access import SOURCES
        from sim.maps.setup import create

        world = create(self.doc, self.profile, seed=771, duration=10)
        check = measure(self.doc, profile=self.profile)
        for k, home in self.doc["starts"].items():
            workers = [u.pos for u in world.units.values()
                       if u.owner == int(k) and u.kind == self.profile.options["worker"]]
            self.assertEqual(len(workers), 3)
            nearby = check["seats"][k]["supplyWithin15"]
            placed = check["workerAccess"]["seats"][k]
            self.assertEqual(placed["workers"], 3)
            for s in SOURCES:
                sites = [n for n in self.doc["scenario"]["nodes"] if n["source"] == s and dist(home, n["pos"]) <= 15]
                actual = sum(n["amount"] for n in sites
                             if any(world.grid.route(start, n["pos"], "land", 1) for start in workers))
                self.assertEqual(actual, placed["supplyWithin15"][s])
                self.assertEqual(actual+placed["blockedWithin15"][s], nearby.get(s, 0))
        self.assertFalse(check["trainingEligible"])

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
        from sim.maps.binary import read_binary
        from tools.check_aoe_maps import describe
        flags = dict(teamPositions=True, teamTogether=True, lockTeams=True)
        raw = read_binary((self.folder / FIXTURE).read_bytes(), ".aoe2record")
        self.assertEqual(raw["recordingLobby"], flags)
        self.assertEqual(describe(raw)["recordingLobby"], flags)
        self.assertNotIn("recordingLobby", self.card["source"])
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

    @unittest.skipUnless(os.getenv("AOE2_MAP_EDITOR_PAIR"), "needs a matching 62.0 editor export")
    def test_paired_quantity_source_is_exact_and_stays_in_the_map(self):
        from sim.economy import audit
        from sim.maps.setup import create

        editor = Path(os.environ["AOE2_MAP_EDITOR_PAIR"])
        blob = editor.read_bytes()
        plain = self.library.add(editor.name, blob)
        result = self.library.add(editor.name, blob, amounts_from=self.identity)
        self.assertEqual(self.library.add(editor.name, blob, amounts_from=self.identity), result)
        self.assertNotEqual(result["id"], plain["id"])
        self.assertFalse(result["trainingEligible"] or result["blocked"])
        evidence = result["source"]["resourceRecord"]
        self.assertEqual(evidence["mapKey"], self.identity)
        self.assertEqual(evidence["sha256"], CHECKSUM)
        self.assertEqual((evidence["matched"], evidence["different"]), (1817, 10))
        self.assertEqual(evidence["changes"], [dict(id=351, estimate=100, measured=101, count=10)])
        self.assertEqual(result["supply"], self.card["supply"])
        self.assertEqual(result["supply"]["wood"], plain["supply"]["wood"]+10)
        self.assertNotIn("resourceRecord", self.library.describe(plain["id"])["source"])
        self.assertEqual(self.library.get(self.identity), self.doc)
        paired = self.library.get(result["id"])
        self.assertEqual(paired["original"], self.library.get(plain["id"])["original"])
        comparison = measure(paired, self.doc, profile=self.profile)["comparison"]
        self.assertEqual(comparison["resourcesWithAmounts"], dict(extra=0, missing=0))
        self.assertTrue(comparison["teamRelationsEqual"])
        self.assertFalse(comparison["slotsEqual"])
        self.assertEqual(comparison["slotDifferences"], [
            dict(seat=i, field="team", value=None, reference=i) for i in (1, 2)])
        w = create(paired, self.profile, seed=771, duration=240)
        audit(w)
        self.assertEqual(Counter((n.kind, *n.pos, n.amount) for n in w.nodes.values()),
                         Counter((n["kind"], *n["pos"], n["amount"]) for n in self.doc["scenario"]["nodes"]))
        with self.assertRaisesRegex(ValueError, "可开局"):
            self.library.add(editor.name, blob, amounts_from=plain["id"])
        with self.assertRaisesRegex(ValueError, "固定场景"):
            self.library.add(FIXTURE, b"unused", amounts_from=self.identity)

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
