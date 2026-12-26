"""Read fixed 67.x / 68.x recordings without relying on any player identity.

Real cases are opt-in. AOE2_MAP_RECENT is separate from the older public
fixtures so an old checkout of aoc-mgz can still run on its own.
"""
from __future__ import annotations

from collections import Counter
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest

from sim import converted
from sim.economy import audit
from sim.maps.binary import _de_options, _recent_lobby_seed, read_binary
from sim.maps.library import Library, preview
from sim.maps.projection import HERDS, project
from sim.maps.setup import create, lobby
from sim.studio.archive import Store
from sim.studio.branch import freeze
from sim.studio.room import Room


class ModernHeader(unittest.TestCase):
    def test_no_interpretation_of_an_unknown_header(self):
        with self.assertRaisesRegex(ValueError, "尚未核对"):
            _de_options(BytesIO(b""), None, None, 70.5)
        with self.assertRaisesRegex(ValueError, "席位文本"):
            _de_options(BytesIO(bytes(500)), None, None, 68.9)
        with self.assertRaisesRegex(ValueError, "设置不完整"):
            _de_options(BytesIO(bytes(11)), None, None, 67.2)

    def test_lobby_no_false_zero_or_seed_from_message_bytes(self):
        opts = dict(population_limit=200, visibility_id=0, lock_teams=True)

        def section(seed, cap=200, width=120, shared=1, count=1):
            return (struct.pack("<d", 5.) + bytes(52) +
                    struct.pack("<I4xIIbb", 0, width, cap, 0, shared) +
                    bytes(10) + struct.pack("<II4si", count, 4, b"Test", seed) + bytes(24))

        def read(data):
            return _recent_lobby_seed(BytesIO(data), opts, 120, 68.9)
        self.assertEqual(read(section(-921)), -921)
        self.assertEqual(read(section(0)), 0)
        for malformed in (section(-20)[1:], section(81)[:-1], section(32) + b"\0",
                          section(84, width=60), section(67, cap=210),
                          section(123, shared=0), section(9, count=9000)):
            self.assertIsNone(read(malformed))
        self.assertIsNone(_recent_lobby_seed(BytesIO(section(4)), opts, 120, 67.2))


FOLDER = os.getenv("AOE2_MAP_RECENT")
PROFILE = os.getenv("AOE2_TEST_PROFILES")
PRIMARY = "game1-castle-vs-ai.aoe2record"
# Header fields checked against the selected public test_bench and PR 147.
RECORDS = {
    PRIMARY: ("ddfd45c6fa2faab98e7ebbe3bc9992fe2873b8061767f26e457fa0c0d7faecac",
              "68.9", 188329, 848861309, 190, 2),
    "game2-fast-pauses.aoe2record": ("aa2f13aeb621435a90a64854aaa3860a2952a8af74984fe9d6fbf27cc5e27738",
                                    "68.9", 188329, 84563511, 190, 2),
    "1v1-RM-sample.aoe2record": ("4b4a6c4c8c2aa8d902c2658b83a0c3452df08db5e2af0e9cbab783d3ecb90af8",
                                 "67.2", 175278, -1213387924, 13, 2),
    "deletions-sample.aoe2record": ("b4c24023b3f69f76b096066c5fcaa848748a18c24304052441ba755d71551117",
                                    "67.2", 175278, -1005533443, 13, 2),
    "de-68.0.aoe2record": ("8bcef263f9781128e9eb7fc6acebf18a11c9271859fac6e06feeae07e867631b",
                           "68.0", 180059, 520169199, 13, 2),
    "de-68.0-no-opponent.aoe2record": ("e346b0a83568b7c86293f14c363e3ed19e9911b848b7092f9654e1f61a3fa780",
                                       "68.0", 180059, -1903704857, 12, 1),
}


@unittest.skipUnless(FOLDER and PROFILE, "needs the real recent recordings and a local live-v1")
class RecentRecordings(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.profile = converted.load("match", Path(PROFILE))
        cls.root = Path(cls.enterClassContext(TemporaryDirectory()))
        cls.maps = Library(cls.profile, cls.root)
        cls.raw = {}
        for filename, (digest, *_rest) in RECORDS.items():
            path = Path(FOLDER) / filename
            if not path.is_file():
                continue
            data = path.read_bytes()
            if sha256(data).hexdigest() != digest:
                raise AssertionError(f"unrecognized public file {filename}")
            cls.raw[filename] = read_binary(data, path.suffix)

    def test_six_recorded_openings(self):
        if len(self.raw) != len(RECORDS):
            self.skipTest("select all six public .aoe2record files")
        for filename, data in self.raw.items():
            with self.subTest(filename=filename):
                expected = RECORDS[filename]
                source = data["source"]
                self.assertEqual((source["sha256"], source["version"], source["build"],
                                  source["seed"], source["mapId"], len(data["players"])), expected)
                self.assertEqual((data["width"], data["height"], len(data["tiles"])), (120, 120, 14400))
                doc = project(data, self.profile)
                if len(data["players"]) == 1:
                    self.assertIn("no_opponent", {p["code"] for p in doc["issues"]})
                    self.assertIsNotNone(preview(doc))
                if any(o["id"] == 2625 for o in data["objects"]):
                    self.assertIn("whale_2625", {p["code"] for p in doc["issues"] if p["level"] == "block"})

    def test_both_cliff_styles_and_actual_health(self):
        other = "game2-fast-pauses.aoe2record"
        if PRIMARY not in self.raw or other not in self.raw:
            self.skipTest("select both public 188329 quick starts")
        for name, links, sites in ((PRIMARY, 19, 1787), (other, 14, 1869)):
            doc = project(self.raw[name], self.profile)
            card = self.maps.store(name, doc)
            self.assertFalse(card["blocked"], [i for i in doc["issues"] if i["level"] == "block"])
            notes = {i["code"]: i["count"] for i in card["issues"]}
            self.assertEqual(notes["cliff_link"], links)
            self.assertNotIn("cliff_end", notes)
            self.assertFalse(card["trainingEligible"])
            w = create(doc, self.profile, seed=771, duration=360)
            self.assertEqual((len(w.units), len(w.nodes)), (26, sites))
            audit(w)
            if name == other:
                self.assertEqual(notes["cliffs"], 19)
                for x in range(7, 20):
                    self.assertFalse(w.grid.open(x, 7, "land"), x)
                self.assertTrue(w.grid.open(10, 6, "land"))
            else:
                self.assertEqual(notes["health_109"], 1)
                self.assertEqual(notes["health_70"], 2)
                raw = [o["hp"] for o in doc["original"]["objects"] if o["owner"] == 2 and o["id"] == 109]
                self.assertEqual(raw, [2640])

    def test_recorded_building_health_tracks_the_civilization_after_research(self):
        if PRIMARY not in self.raw:
            self.skipTest("select game1-castle-vs-ai")
        from sim.economy import _complete_tech

        doc = project(self.raw[PRIMARY], self.profile)
        card = self.maps.store(PRIMARY, doc)
        self.assertNotEqual(card["effectiveRules"], card["rules"])
        self.assertIn("byzantine_hp", {i["code"] for i in card["issues"]})
        w = create(self.maps.get(card["id"]), self.profile, seed=771, duration=360)
        self.assertEqual(w.rules.fingerprint, card["effectiveRules"])
        self.assertEqual(self.profile.rules.fingerprint, converted.LIVE)
        p = w.players[2]
        for kind, oid in (("house", 70), ("town_center", 109)):
            expected = {(o["owner"], tuple(o["pos"])): o["hp"]
                        for o in self.raw[PRIMARY]["objects"] if o["id"] == oid}
            actors = [u for u in w.units.values() if u.kind == kind]
            self.assertEqual({(u.owner, u.pos): u.hp for u in actors}, expected)
            self.assertTrue(all(u.hp == w.spec(u).hp for u in actors))
        self.assertEqual([w.players[1].types[k].hp for k in ("town_center", "house")], [2400, 550])
        self.assertEqual(self.profile.rules.profile("byzantines")[0]["house"].hp, 550)
        tc = next(u for u in w.units.values() if u.owner == 2 and u.kind == "town_center")
        damaged = next(u for u in w.units.values() if u.owner == 2 and u.kind == "house")
        damaged.hp /= 2
        # Exercise the normal completion path. Only the Dark Age values
        # above are measurements of the original game.
        for name, base, house in (("feudal", 2880, 900), ("castle_age", 3120, 1170), ("imperial", 3360, 1260)):
            _complete_tech(w, p, p.definitions[name])
            self.assertEqual((tc.hp, w.spec(tc).hp), (base, base))
            self.assertEqual((damaged.hp, w.spec(damaged).hp), (house/2, house))
            self.assertEqual(p.types["barracks"].hp, self.profile.rules.profile("byzantines", p.techs)[0]["barracks"].hp)
            self.assertEqual(w.players[1].types["house"].hp, 550)
        for x in range(2, 118):
            try:
                new = w.spawn(2, "house", (x, 80))
                break
            except ValueError:
                continue
        else:
            self.fail("no free house position")
        self.assertEqual(w.units[new].hp, 1260)
        audit(w)

    def test_injured_recording_and_rejection_of_unknown_caps(self):
        if PRIMARY not in self.raw:
            self.skipTest("select game1-castle-vs-ai")
        raw = self.raw[PRIMARY]

        def injured(hp):
            # Preserve partial damage even at and above the base cap.
            updates = {3050: 2490, 3915: 550, 3916: hp}
            objects = [dict(o, hp=updates[o["ref"]]) if o["ref"] in updates else o for o in raw["objects"]]
            return project(dict(raw, objects=objects), self.profile)

        doc = injured(580)
        w = create(doc, self.profile, seed=771, duration=360, reverse=True)
        self.assertEqual(sorted(u.hp for u in w.units.values() if u.owner == 2 and w.spec(u).footprint),
                         [550, 580, 2490])
        self.assertTrue(any(i["level"] == "block" and i["code"] == "health_70" for i in injured(606)["issues"]))
        for change in (dict(build=1), dict(custom=True), dict(version="68.8"), dict(allTechs=True)):
            other = project(dict(raw, source=dict(raw["source"], **change)), self.profile)
            self.assertNotIn("effectiveRules", other)
        with self.assertRaisesRegex(ValueError, "修正规则"):
            create(dict(doc, effectiveRules="0"*64), self.profile, seed=771, duration=360)
        with self.assertRaisesRegex(ValueError, "原席位"):
            create(doc, self.profile, seed=771, duration=360, civs=("britons", "britons"))

    def test_owned_goose_beyond_sight_and_neutral_herds(self):
        # Simulator house order at (95, 28) overlaps this goose. It was
        # owned from the start and must be known to P2 even before scouting.
        if PRIMARY not in self.raw or "game2-fast-pauses.aoe2record" not in self.raw:
            self.skipTest("select both public 188329 quick starts")
        raw = self.raw["game2-fast-pauses.aoe2record"]
        obj = next(o for o in raw["objects"] if o["ref"] == 4040)
        self.assertEqual((obj["id"], obj["owner"], obj["pos"], obj["amount"]),
                         (1243, 2, [95.5, 27.5], 100))
        doc = project(raw, self.profile)
        for flip in (False, True):
            w = create(doc, self.profile, seed=771, duration=900, reverse=flip)
            p = (24.5 if flip else 95.5, 27.5)
            ids = [uid for uid in w.livestock.animals if w.nodes[uid].pos == p]
            self.assertEqual(len(ids), 1)
            uid = ids[0]
            self.assertEqual(w.livestock.animals[uid].keeper, 2)
            self.assertEqual([r[3] for r in w.observe(2).resources if r[2] == p], [100])
            self.assertFalse(any(r[2] == p for r in w.observe(1).resources))
            self.assertEqual(len(w.nodes), 1869)
            self.assertEqual(sum(n.amount for n in w.nodes.values() if n.kind == "food"), 6180)
            audit(w)
        for name in (PRIMARY, "game2-fast-pauses.aoe2record"):
            source = self.raw[name]
            expected = Counter((o["owner"], *o["pos"], o["amount"]) for o in source["objects"]
                               if o["id"] in HERDS and o.get("amount"))
            w = create(project(source, self.profile), self.profile, seed=271, duration=100)
            self.assertEqual(Counter((a.keeper, *w.nodes[uid].pos, w.nodes[uid].amount)
                                     for uid, a in w.livestock.animals.items()), expected)

    def test_invalid_herd_label_cannot_credit_a_different_seat(self):
        name = "game2-fast-pauses.aoe2record"
        if name not in self.raw:
            self.skipTest("select the public 188329 fast-pauses recording")
        doc = project(self.raw[name], self.profile)
        rows = doc["markers"]["herdOwners"]
        rows["o4040"] = 99
        with self.assertRaisesRegex(ValueError, "家畜"):
            create(doc, self.profile, seed=771, duration=900)
        rows["unknown"] = rows.pop("o4040")
        with self.assertRaisesRegex(ValueError, "家畜"):
            create(doc, self.profile, seed=771, duration=900)

    def test_hidden_relief_on_view_sync_and_return_to_referee(self):
        if PRIMARY not in self.raw:
            self.skipTest("select game1-castle-vs-ai")
        doc = project(self.raw[PRIMARY], self.profile)
        card = self.maps.store(PRIMARY, doc)
        room = Room({"match": self.profile}, Store(self.root), maps=self.maps)
        result = room.command(dict(id=1, op="load", config=lobby(doc, card["id"], acknowledge=True)))
        full = result["meta"]
        for request in [dict(id=2, op="view", seat=1), dict(id=3, op="sync"), dict(id=4, op="view", seat=2)]:
            msg = room.command(request)
            visible = msg["meta"]
            self.assertNotEqual(full["heights"], visible["heights"])
            self.assertNotEqual(full["rows"], visible["rows"])
            for y, row in enumerate(msg["frame"]["explored"]):
                for x, known in enumerate(row):
                    self.assertEqual(visible["rows"][y][x], full["rows"][y][x] if known == "1" else ".")
                    self.assertEqual(visible["heights"][y][x], full["heights"][y][x] if known == "1" else 0)
        again = room.command(dict(id=5, op="view", seat=None))
        self.assertEqual(again["meta"]["rows"], full["rows"])
        self.assertEqual(again["meta"]["heights"], full["heights"])

    def test_live_quick_start_layout_ledger_and_branch(self):
        if PRIMARY not in self.raw:
            self.skipTest("select game1-castle-vs-ai")
        data = self.raw[PRIMARY]
        doc = project(data, self.profile)
        card = self.maps.store(PRIMARY, doc)
        self.assertFalse(card["blocked"], [d for d in card["issues"] if d["level"] == "block"])
        self.assertFalse(card["trainingEligible"])
        self.assertEqual(len(doc["original"]["objects"]), 3970)
        self.assertEqual(doc["starts"], {"1": [23, 30], "2": [81, 97]})
        self.assertEqual(card["counts"], dict(units=26, nodes=1787, trees=1671, animals=59,
                                               relics=5, water=8, fords=26))
        self.assertEqual(card["supply"], dict(food=6570, wood=167060, gold=28800, stone=8400))
        self.assertIn("qs-arabia-map", card["tags"])
        notices = {i["code"]: i["count"] for i in card["issues"]}
        self.assertEqual(notices["revealer_332"], 2)
        self.assertEqual(notices["tc_courtyard"], 10)
        self.assertEqual(notices["villager_1875"] + notices["villager_1876"], 12)
        p = preview(doc)
        self.assertEqual([[a, b] for row, heights in zip(p["terrainIds"], p["heights"])
                          for a, b in zip(row, heights)], data["tiles"])
        self.assertEqual(
            Counter((o["owner"], *o["pos"]) for o in data["objects"] if o["id"] in (83, 293, 1875, 1876)),
            Counter((owner, *pos) for owner, kind, pos in p["units"] if kind == "villager"))
        room = Room({"match": self.profile}, Store(self.root), maps=self.maps)
        cfg = lobby(doc, card["id"], acknowledge=True)
        room.command(dict(id=1, op="load", config=cfg))
        w = room.battle.world
        audit(w)
        meta = room.battle.info()
        self.assertEqual(meta["rules"], self.profile.rules.fingerprint)
        self.assertEqual(meta["effectiveRules"], w.rules.fingerprint)
        self.assertIn("建筑生命修正", meta["provenance"])
        self.assertEqual(set(meta["mapCivModifiers"]), {"byzantines"})
        changes = meta["mapCivModifiers"]["byzantines"]
        self.assertEqual({e["kinds"][0]: e["add"]["hp"] for e in changes["effects"] if "hp" in e["add"]},
                         {"house": 55, "town_center": 240})
        self.assertEqual(set(changes["research"]), {"feudal", "castle_age", "imperial"})
        self.assertNotIn("1", room.battle.snapshot(2)["defs"])
        self.assertEqual(tuple(p["rows"]), w.grid.rows)
        self.assertEqual(tuple(map(tuple, p["heights"])), w.grid.heights)
        self.assertEqual(set(map(tuple, p["forest"])), w.grid.forest)
        self.assertEqual(Counter((n.amount, *n.pos) for n in w.nodes.values()),
                         Counter((a, *pos) for _, a, pos in p["sites"]))
        self.assertEqual(Counter((u.owner, u.kind, *u.pos) for u in w.units.values()),
                         Counter((i, k, *pos) for i, k, pos in p["units"]))
        for seat, civ in ((1, "britons"), (2, "byzantines")):
            self.assertEqual(Counter(u.kind for u in w.units.values() if u.owner == seat),
                             dict(villager=9, house=2, town_center=1, scout=1))
            self.assertEqual(w.players[seat].slot.civ, civ)
            self.assertEqual(w.players[seat].stock, [110, 170, 100, 200])
            self.assertFalse(w.observe(seat).visible)
            self.assertLess(len(w.players[seat].resources), len(w.nodes))
        # Each opening has villagers and a goose already *under* the TC.
        # Construction still occupies the whole lot. Obstacles are only
        # projected into route memory once their parent becomes visible.
        for grid in (w.grid, w.routes[1]):
            self.assertTrue(grid.open(21, 31, "land"))
            self.assertTrue(grid.open(22, 31, "land"))
            self.assertFalse(grid.open(23, 29, "land"))
            self.assertFalse(grid.open(24, 28, "land"))
        self.assertNotIn((23, 29), w.routes[2].solid)
        self.assertFalse(w.grid.buildable(22, 31, "land"))
        self.assertTrue(w.grid.navigation_mask("land")[31*120+22])
        self.assertFalse(w.grid.navigation_mask("land")[29*120+23])
        room.battle.advance(12, sampled=room.sample)
        room.points.capture(room.battle, True)
        room.battle.advance(12, sampled=room.sample)
        end = freeze(room.battle)
        room.command(dict(id=2, op="branch", tick=12))
        room.battle.advance(12, sampled=room.sample)
        self.assertEqual(end.state, freeze(room.battle).state)
        audit(room.battle.world)

    @unittest.skipUnless(os.getenv("AOE2_STUDIO_AI"), "requires a real Immortal package")
    def test_immutable_definitions_survive_research_and_restart(self):
        if PRIMARY not in self.raw:
            self.skipTest("select game1-castle-vs-ai")
        from sim.tests.test_maps_local import assert_ai_pair
        card = self.maps.store(PRIMARY, project(self.raw[PRIMARY], self.profile))
        assert_ai_pair(self, self.root, card)

    def test_mirror_and_unknown_stock(self):
        if PRIMARY not in self.raw:
            self.skipTest("select game1-castle-vs-ai")
        from sim.maps.setup import create
        original = self.raw[PRIMARY]
        doc = project(original, self.profile)
        mirror = create(doc, self.profile, seed=9, duration=120, reverse=True)
        audit(mirror)
        self.assertFalse(mirror.grid.open(96, 29, "land"))
        self.assertTrue(mirror.grid.open(98, 31, "land"))
        self.assertFalse(mirror.grid.buildable(98, 31, "land"))
        self.assertEqual(Counter((u.owner, u.kind, *u.pos) for u in mirror.units.values()),
                         Counter((i, k, 120-x, y) for i, k, (x, y) in preview(doc)["units"]))
        patch = [dict(o, resource=1) if o["id"] == 332 else o for o in original["objects"]]
        doc = project(dict(original, objects=patch), self.profile)
        self.assertIn("revealer_stock_332", {d["code"] for d in doc["issues"] if d["level"] == "block"})
