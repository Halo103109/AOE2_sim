"""Opt-in published editor experiments. Neither the maps nor their scripts live in the repo."""
from collections import Counter
from copy import deepcopy
from hashlib import sha256
from math import floor
import os
from pathlib import Path
from types import SimpleNamespace
import unittest

from sim import Order, converted
from sim.economy import _queue, audit, unlocked
from sim.maps.binary import read_binary
from sim.maps.projection import Issues, key, project
from sim.maps.rms import generate
from sim.maps.rms_areas import ActorAreas
from sim.maps.rms_parser import Reader
from sim.maps.setup import create


# Community test files from the revision in docs/maps-validation.md. No network access.
HASHES = {
    "ck-b1-villroute_1009_n2-brit":
        "4a156a8dc08cefdd680188c18eaa6c9eb5bccbb9a2efbc10cfe7b533719c70bc",
    "k7-owned_1002_n2-brit":
        "c5264e7394a1ee22f974d5646335aa977262616233cfe185294f885ed11fcf2a",
    "k8-civs_1002_n4-brit-azt-inca-gurj":
        "01f89e76aefbd60acbecd6e653f2dfaf0a6df91d5887aced629601e3cd36a0cd",
    "ob7-actor_1000_n2":
        "77d1b6a005c01fb55c4cc5a177687067f38502714bbad0afdfdef7e784f5b649",
    "ob7-actor_1001_n2":
        "36c49130eac7fb8d46b3633e7cec248c78cebbb720a40f77555975b49ba4e435",
    "ob7-actor_1004_n2":
        "e60eea6f49a4aaaf69f50dc436db92210e806c3e609216779524b06be6cb67aa",
    "ob9-starts_1000_n2-brit-azt":
        "4a92ef399c54a65877bb6f4f036e8ad1d1b969df14cb6d3bd186b36a2fcb5bd3",
}


@unittest.skipUnless(os.environ.get("AOE2_MAP_DE_STUDY") and os.environ.get("AOE2_TEST_PROFILES"),
                     "needs local public editor probes and a live-v1 conversion")
class EditorExports(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(os.environ["AOE2_MAP_DE_STUDY"])
        cls.profile = converted.load("match", Path(os.environ["AOE2_TEST_PROFILES"]))

    def scene(self, name):
        data = (self.root / "scenarios" / f"RMSTEST_{name}.aoe2scenario").read_bytes()
        self.assertEqual(sha256(data).hexdigest(), HASHES[name])
        raw = read_binary(data, ".aoe2scenario")
        self.assertEqual(raw["source"]["version"], "1.59")
        return raw

    def test_owned_opening_has_sheep_without_extra_neutral_resources_or_relics(self):
        raw = self.scene("k7-owned_1002_n2-brit")
        ref = project(raw, self.profile)
        script = self.root / "probes" / "k7-owned.rms"
        code = script.read_bytes()
        self.assertEqual(sha256(code).hexdigest(), "f640502f04f7e98815dc21246dd73cb5c39e705ecd2f28317ef6dbfc538f3d38")
        def run():
            return generate(script.name, code, self.profile, seed=1002, players=2, size=120)
        sample = run()
        self.assertEqual(key(run()), key(sample))
        for doc in (ref, sample):
            self.assertFalse(doc["trainingEligible"])
            self.assertFalse([i for i in doc["issues"] if i["level"] == "block"])
            self.assertEqual(Counter(doc["markers"]["herdOwners"].values()), {1: 2, 2: 2})
            self.assertFalse(doc["markers"]["relics"])
            w = create(doc, self.profile, seed=771, duration=90)
            audit(w)
            self.assertEqual(len(w.nodes), 4)
            self.assertEqual(Counter(a.keeper for a in w.livestock.animals.values()), {1: 2, 2: 2})
        self.assertEqual(len([i for i in sample["issues"] if i["code"].startswith("player_resource_")]), 7)
        self.assertNotEqual(sample["starts"], ref["starts"])
        self.assertEqual(sample["source"]["deSeedParity"], "not_verified")

    def test_scout_exists_only_at_the_recorded_opening_and_is_not_unlocked(self):
        for source, owners in (("k8-civs_1002_n4-brit-azt-inca-gurj", [2, 3]),
                               ("ob9-starts_1000_n2-brit-azt", [2])):
            raw = self.scene(source)
            original = deepcopy(raw)
            doc = project(raw, self.profile)
            self.assertFalse([i for i in doc["issues"] if i["level"] == "block"])
            self.assertEqual(sorted(doc["markers"]["placedScouts"].values()), owners)
            for reverse in (False, True):
                w = create(doc, self.profile, seed=771, duration=90, reverse=reverse)
                audit(w)
                for seat in owners:
                    actor, = [u for u in w.units.values() if u.owner == seat and u.kind == "scout"]
                    record, = [o for o in raw["objects"] if o["owner"] == seat and o["id"] == 448]
                    x, y = record["pos"]
                    self.assertEqual(actor.pos, (raw["width"]-x if reverse else x, y))
                    self.assertIn("scout", w.players[seat].disabled)
                    before = w.checksum()
                    with self.assertRaisesRegex(ValueError, "disabled unit"):
                        w.spawn(seat, "scout", actor.pos)
                    self.assertEqual(w.checksum(), before)
                    # Isolate the technology check from age, cost and producer availability.
                    p = deepcopy(w.players[seat])
                    p.age, p.stock = 4, [5000]*4
                    kind = p.types["scout"]
                    self.assertFalse(unlocked(w, p, kind))
                    producer = SimpleNamespace(id=99, kind="stable", queue=[], builders_needed=0)
                    self.assertEqual(_queue(w, p, producer, Order(99, "train", item="scout")), "locked")
                    self.assertFalse(producer.queue)
                    self.assertEqual(p.stock, [5000]*4)
                    p.disabled = p.disabled-{"scout"}
                    self.assertTrue(unlocked(w, p, kind))
                w.step({})
                audit(w)
            self.assertEqual(raw, original)
            # A stale or fabricated annotation must not authorize unrelated objects.
            other = deepcopy(doc)
            other["markers"]["placedScouts"]["arbitrary"] = 2
            with self.assertRaisesRegex(ValueError, "预放侦察兵"):
                create(other, self.profile, seed=771, duration=90)

    def test_retired_wood_does_not_add_food_wood_or_obstacles(self):
        raw = self.scene("ck-b1-villroute_1009_n2-brit")
        doc = project(raw, self.profile)
        forest = [n for n in doc["scenario"]["nodes"] if n["source"] == "forest"]
        active = {tuple(o["pos"]) for o in raw["objects"] if o["id"] == 411 and o["status"] == 2}
        self.assertEqual(len(forest), len(active))
        self.assertEqual({tuple(n["pos"]) for n in forest if n["blocks"]}, active)
        self.assertEqual(len(active), 9158)
        self.assertEqual(sum(n["amount"] for n in forest), 915800)
        self.assertEqual(next(i["count"] for i in doc["issues"] if i["code"] == "retired_tree_411"), 70)
        self.assertFalse(doc["trainingEligible"])

    def test_same_area_radius_admits_the_measured_gold_in_three_exports(self):
        script = self.root / "probes" / "ob7-actor.rms"
        code = script.read_bytes()
        for seed, expected in ((1000, 1), (1001, 0), (1004, 2)):
            raw = self.scene(f"ob7-actor_{seed}_n2")
            program = Reader(script.name, code, {}, seed, 2, raw["width"], Issues()).parse()
            zones = ActorAreas(raw["width"], lambda n: None)
            for x, y, number, radius, _ in program.actor_areas:
                zones.paint(number, radius, x, y)
            gold = next(b for b in program.blocks if b.name == "create_object" and b.number == 66)
            allowed = zones.selection(gold, None, 1)
            positions = [tuple(map(floor, o["pos"])) for o in raw["objects"] if o["id"] == 66]
            self.assertEqual(len(positions), 10)
            self.assertTrue(all(allowed(x, y, False) for x, y in positions))
            outside = sum(not any(max(abs(x-i), abs(y-j)) <= r for i, j, _, r, _ in program.actor_areas)
                          for x, y in positions)
            self.assertEqual(outside, expected)
            doc = project(raw, self.profile)
            self.assertIn("missing_start", {i["code"] for i in doc["issues"] if i["level"] == "block"})
            self.assertFalse(doc["starts"] or doc["trainingEligible"])
