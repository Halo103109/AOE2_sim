"""Separate animals in the Studio: choice, preview, seat frames, replay files and branches. Public data only."""
import asyncio
from copy import deepcopy
import json
from hashlib import sha256
from io import BytesIO
from math import dist
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import zlib

from sim import converted, wildlife
from sim.per.host_controller import HostController
from sim.rules import Rules, digest
from sim.session.codec import ReplayError
from sim.studio.archive import Tape
from sim.studio.battle import Battle
from sim.studio.branch import Point, bindings, freeze, restore
from sim.studio.scenes import build
from sim.tests import studio_standin as standin
from sim.tests.test_studio_branch import MATCH, Case, signature
from sim.tests.test_studio_parity import EXTRA, compare_service, server
from sim.tests.test_studio_standin import MECHANICS, MODULE, batch

WILD = dict(MATCH, wildlife=True)
BEHAVIORS = {"herd", "prey", "defensive", "predator"}


class Choice(Case):
    def test_the_default_match_is_untouched_and_the_option_is_explicit(self):
        plain, off, on = (self.fresh(c) for c in (MATCH, dict(MATCH, wildlife=False), WILD))
        self.assertEqual(plain.world.checksum(), off.world.checksum())
        self.assertNotIn("wildlife", plain.info())
        self.assertNotIn("wildlife", plain.snapshot())
        self.assertFalse([n for n in plain.snapshot()["nodes"] if "species" in n])
        self.assertNotEqual(plain.world.checksum(), on.world.checksum())
        card = on.info()["wildlife"]
        self.assertEqual((card["provenance"]["kind"], card["unplaced"]), ("illustrative", []))
        self.assertEqual(card["config"], digest(converted.wildlife_opening(self.profiles["match"])["systems"]["wildlife"]))
        for bad in (1, "yes", None, {}):
            with self.subTest(value=bad), self.assertRaisesRegex(ValueError, "野生动物"):
                build(dict(MATCH, wildlife=bad), self.profiles["match"])

    def test_preview_shows_the_animals_of_the_match(self):
        land = build(WILD, self.profiles["match"], preview=True)
        actual = self.fresh(WILD).snapshot()["wildlife"]
        self.assertEqual([(a["species"], a["behavior"], a["pos"]) for a in actual], land["wildlife"])
        self.assertEqual({row[1] for row in land["wildlife"]}, BEHAVIORS)
        # Every other food site stays, and no animal is listed twice.
        places = {tuple(row[2]) for row in land["wildlife"]}
        self.assertFalse(places & {tuple(pos) for _, pos in land["resources"]})
        self.assertIn("food", {kind for kind, _ in land["resources"]})
        self.assertNotIn("wildlife", build(MATCH, self.profiles["match"], preview=True))

    def test_local_values_must_belong_to_the_verified_rules(self):
        base = standin.write(self.folder)
        pair = converted.load("match", self.folder)
        path = base / "wildlife.json"
        profile = wildlife.load()
        ref_fp = Rules.load(Path(__file__).resolve().parents[1] / "reference.json").fingerprint
        for origin in (
            profile["provenance"],
            dict(kind="converted", rules_sha256="0" * 64),
            dict(kind="converted", rules_sha256=""),
            dict(kind="converted", rules_sha256=ref_fp),
            dict(kind="converted"),
            dict(kind="illustrative", rules_sha256=pair.rules.fingerprint),
        ):
            path.write_text(json.dumps(dict(profile, provenance=origin)), encoding="utf8")
            with self.subTest(origin=origin), self.assertRaisesRegex(ValueError, "规则指纹"):
                build(WILD, pair)
            with self.subTest(preview=origin), self.assertRaisesRegex(ValueError, "规则指纹"):
                build(WILD, pair, preview=True)
        # Unknown fields in local converted wildlife.json are rejected even with matching SHA.
        bad_extra = dict(profile, extra_option=1, provenance=dict(kind="converted", rules_sha256=pair.rules.fingerprint))
        path.write_text(json.dumps(bad_extra), encoding="utf8")
        with self.assertRaises(ValueError):
            build(WILD, pair)
        mine = dict(profile, provenance=dict(kind="converted", rules_sha256=pair.rules.fingerprint))
        path.write_text(json.dumps(mine), encoding="utf8")
        first = build(WILD, pair).world
        self.assertEqual(first.systems.wildlife.card()["provenance"]["kind"], "converted")
        mine["species"] = deepcopy(mine["species"])
        mine["species"]["wolf"]["speed"] = 1.1       # not a word about it in the opening state otherwise
        path.write_text(json.dumps(mine), encoding="utf8")
        self.assertNotEqual(build(WILD, pair).world.checksum(), first.checksum())
        mine["species"]["wolf"]["hp"] = None
        path.write_text(json.dumps(mine), encoding="utf8")
        with self.assertRaisesRegex(wildlife.UnknownParameter, "wolf.hp"):
            build(WILD, pair)

    @unittest.skipUnless(EXTRA, "Studio requires aiohttp")
    def test_catalog_offers_the_option_with_its_origin(self):
        from sim.studio.server import wildlife_choice
        row = wildlife_choice(self.profiles["match"])
        self.assertEqual((row["available"], row["provenance"]["kind"]), (True, "illustrative"))


class Frames(Case):
    def test_a_seat_frame_holds_only_animals_in_its_own_sight(self):
        battle = self.fresh(WILD)
        battle.advance(120)
        self.assertFalse(battle.error)
        everything = battle.snapshot()["wildlife"]
        hidden = 0
        for seat in (1, 2):
            frame, w = battle.snapshot(seat), battle.world
            own = [u for u in w.units.values() if u.owner == seat and not u.inside]
            near = lambda pos: any(dist(u.pos, pos) <= w.spec(u).sight + 3 for u in own)     # room for building edges
            seen = frame["wildlife"]
            self.assertTrue(seen)
            self.assertTrue(all(near(a["pos"]) for a in seen))
            self.assertTrue({(a["species"], *a["pos"]) for a in seen} <= {(a["species"], *a["pos"]) for a in everything})
            hidden += len(everything) - len(seen)
            for a in seen:
                if a["behavior"] == "predator":
                    self.assertNotIn("id", a)
        self.assertGreater(hidden, 0)

    def test_replay_file_keeps_species_state_and_origin(self):
        battle = self.fresh(WILD)
        tape = Tape(battle)
        for _ in range(40):
            battle.advance(8)
            tape.capture(battle)
        stream = BytesIO()
        tape.write(battle, stream)
        data = json.loads(stream.getvalue())
        self.assertIs(data["meta"]["config"]["wildlife"], True)
        self.assertEqual(data["meta"]["wildlife"], battle.info()["wildlife"])
        for frame in (data["frames"][0], data["frames"][-1]):
            self.assertEqual({a["behavior"] for a in frame["wildlife"]}, BEHAVIORS)
        first, last = data["frames"][0]["wildlife"], data["frames"][-1]["wildlife"]
        self.assertTrue(all(a["act"] == "idle" for a in first))
        self.assertIn("carcass", {a["act"] for a in last})
        self.assertTrue(any(a.get("owner") for a in last))
        self.assertEqual(json.loads(json.dumps(battle.snapshot())), data["frames"][-1])


class Branches(Case):
    def test_a_branch_continues_exactly(self):
        original = self.fresh(WILD)
        original.advance(200)
        before = signature(original)
        copy = restore(freeze(original), self.fresh(WILD))
        self.assertEqual(signature(original), before)
        self.assertEqual(signature(copy), before)
        self.assertEqual(copy.info()["wildlife"], original.info()["wildlife"])
        for _ in range(5):
            original.advance(12)
            copy.advance(12)
            self.assertEqual(signature(copy), signature(original))
        self.assertNotEqual(bindings(original), bindings(self.fresh(MATCH)))

    def test_public_scripts_run_and_branch_with_animals(self):
        config = dict(WILD, seats=[dict(ai="p"), dict(difficulty="extreme", strategy="rush")])
        original = self.fresh(config)
        original.advance(61)
        self.assertFalse(original.error)
        self.assertIsInstance(original.s.controllers[1], HostController)
        copy = restore(freeze(original), self.fresh(config))
        for battle in (original, copy):
            battle.advance(24)
            self.assertFalse(battle.error)
        self.assertEqual(signature(copy), signature(original))

    def test_converted_branch_and_tampered_wildlife_point_rejection(self):
        base = standin.write(self.folder)
        pair = converted.load("match", self.folder)
        profile = wildlife.load()
        profile["provenance"] = dict(kind="converted", rules_sha256=pair.rules.fingerprint)
        (base / "wildlife.json").write_text(json.dumps(profile), encoding="utf8")
        original = Battle(build(WILD, pair))
        self.assertEqual(original.info()["wildlife"]["provenance"]["kind"], "converted")
        original.advance(40)
        point = freeze(original)
        copy = restore(point, Battle(build(WILD, pair)))
        self.assertEqual(signature(copy), signature(original))

        # Tamper the serialized state to replace the valid SHA with 64 zeros and re-hash the point.
        raw_text = zlib.decompress(point.blob).decode("utf8")
        self.assertIn(pair.rules.fingerprint, raw_text)
        tampered_bytes = raw_text.replace(pair.rules.fingerprint, "0" * 64).encode("utf8")
        bad_point = Point(point.tick, sha256(tampered_bytes).hexdigest(), zlib.compress(tampered_bytes, 1))
        with self.assertRaises(ReplayError):
            restore(bad_point, Battle(build(WILD, pair)))


@unittest.skipUnless(EXTRA, "Studio requires aiohttp")
class Service(unittest.IsolatedAsyncioTestCase):
    async def test_served_match_equals_the_headless_batch_and_seat_views_hide_animals(self):
        from aiohttp import ClientSession
        rows, forms = {}, []
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            standin.write(folder)
            jobs = []
            for reverse in (False, True):
                form = dict(mode="match", seed=41, reverse=reverse, terrain="open", limit_s=20, spacing=40, cap=80,
                            wildlife=True, seats=[dict(team=None, strategy="rush"), dict(team=None, strategy="boom")])
                job = dict(id=f"wild-{int(reverse)}", mode="match", seed=41, reverse=reverse,
                           book=wildlife.opening(standin.BOOK),
                           config=dict(strategies=["rush", "boom"], terrain="open", limit_s=20, spacing=40, cap=80,
                                       hz=2, interval=3))
                forms.append((form, job))
                jobs.append(job)
            done = await asyncio.to_thread(batch, folder, jobs)
            self.assertEqual(done.returncode, 0, done.stderr + done.stdout[-1000:])
            rows = {r["id"]: r for r in json.loads(done.stdout)["rows"]}
            async with server(folder, folder, module=MODULE) as url, ClientSession() as http, asyncio.timeout(90):
                async with http.get(url + "/api/catalog") as r:
                    catalog = await r.json()
                self.assertEqual(catalog["match"]["wildlife"]["provenance"]["kind"], "illustrative")
                self.assertNotIn("wildlife", catalog["arena"])
                async with http.post(url + "/api/preview", json=forms[0][0], headers={"Origin": url}) as r:
                    self.assertEqual({row[1] for row in (await r.json())["wildlife"]}, BEHAVIORS)
                await compare_service(self, http, url, forms, rows, rules=standin.RULES.fingerprint, mechanics=MECHANICS)
                async with http.ws_connect(url + "/control", origin=url) as ws:
                    await ws.receive_json()
                    await ws.send_json(dict(id=1, op="load", config=forms[0][0]))
                    full = (await ws.receive_json())["frame"]["wildlife"]
                    await ws.send_json(dict(id=2, op="view", seat=1))
                    seat = (await ws.receive_json())["frame"]["wildlife"]
                    self.assertTrue(0 < len(seat) < len(full))
                    self.assertNotIn("predator", {a["behavior"] for a in seat})
