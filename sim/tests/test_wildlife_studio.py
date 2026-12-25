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
from sim.studio.scenes import build, wildlife_choice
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
        self.assertFalse(card["verified"])
        self.assertFalse(card["calibrated"])
        self.assertFalse(card["training_eligible"])
        self.assertEqual(card["config"], digest(converted.wildlife_opening(self.profiles["match"])["systems"]["wildlife"]))
        # Explicit illustrative matches legacy boolean when no verified release is pinned.
        explicit_demo = self.fresh(dict(MATCH, wildlife="illustrative"))
        self.assertEqual(explicit_demo.world.checksum(), on.world.checksum())
        # Explicit converted is rejected when no verified release is pinned.
        with self.assertRaisesRegex(ValueError, "已核验"):
            build(dict(MATCH, wildlife="converted"), self.profiles["match"])
        for bad in (1, "yes", "", None, {}):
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
        # Stray live-v1/wildlife.json overwrite is always refused; explicit illustrative remains available.
        stray = base / "wildlife.json"
        profile = wildlife.load()
        stray.write_text(
            json.dumps(dict(profile, provenance=dict(kind="converted", rules_sha256=pair.rules.fingerprint))),
            encoding="utf8",
        )
        with self.assertRaisesRegex(ValueError, "live-v1"):
            build(WILD, pair)
        with self.assertRaisesRegex(ValueError, "live-v1"):
            build(WILD, pair, preview=True)
        self.assertEqual(build(dict(MATCH, wildlife="illustrative"), pair).world.systems.wildlife.provenance["kind"],
                         "illustrative")
        choice_stray = wildlife_choice(pair)
        self.assertFalse(choice_stray["available"])
        self.assertFalse(choice_stray["converted"]["verified"])
        self.assertTrue(choice_stray["illustrative"]["available"])
        stray.unlink()

        # Unpinned candidate release outside live-v1 is NEVER silently enabled.
        rel_dir, pin = standin.write_wildlife_release(self.folder)
        self.assertEqual(build(WILD, pair).world.systems.wildlife.provenance["kind"], "illustrative")
        unpinned_pair = converted.load("match", self.folder, wildlife_dir=rel_dir)
        with self.assertRaisesRegex(ValueError, "未核验"):
            build(WILD, unpinned_pair)
        with self.assertRaisesRegex(ValueError, "未核验"):
            build(dict(MATCH, wildlife="converted"), unpinned_pair, preview=True)

        # Wrong rules_sha256 release is rejected even with matching pin table for another rule.
        ref_rules = Rules.load(Path(__file__).resolve().parents[1] / "reference.json")
        wrong_rel, _ = standin.write_wildlife_release(
            self.folder, rules=ref_rules, relative_path="releases/999113/wrong-ref"
        )
        with standin.pinned(wildlife_pin=pin):
            pair_pinned = converted.load("match", self.folder)
            first = build(dict(MATCH, wildlife="converted"), pair_pinned).world
            card = first.systems.wildlife.card()
            self.assertEqual(card["provenance"]["kind"], "converted")
            self.assertTrue(card["verified"])
            self.assertFalse(card["calibrated"])
            self.assertFalse(card["training_eligible"])
            # Map preview matches the real verified release world exactly.
            preview = build(dict(MATCH, wildlife="converted"), pair_pinned, preview=True)
            actual = Battle(build(dict(MATCH, wildlife="converted"), pair_pinned)).snapshot()["wildlife"]
            self.assertEqual([(a["species"], a["behavior"], a["pos"]) for a in actual], preview["wildlife"])
            # Explicit illustrative still selects unverified demo even when verified release is mounted.
            demo_world = build(dict(MATCH, wildlife="illustrative"), pair_pinned).world
            self.assertFalse(demo_world.systems.wildlife.card()["verified"])
            self.assertNotEqual(demo_world.checksum(), first.checksum())
            # Wrong-version explicit release is rejected.
            wrong_pair = converted.load("match", self.folder, wildlife_dir=wrong_rel)
            with self.assertRaisesRegex(ValueError, "规则指纹不符"):
                build(dict(MATCH, wildlife="converted"), wrong_pair)
            # Tampered file in the pinned release is rejected immediately.
            wfile = rel_dir / "wildlife.json"
            original_bytes = wfile.read_bytes()
            tampered = json.loads(original_bytes.decode("utf8"))
            tampered["species"]["wolf"]["speed"] = 1.1
            wfile.write_text(json.dumps(tampered), encoding="utf8")
            with self.assertRaisesRegex(ValueError, "摘要"):
                build(dict(MATCH, wildlife="converted"), pair_pinned)
            wfile.write_bytes(original_bytes)

    def test_catalog_offers_the_option_with_its_origin(self):
        row = wildlife_choice(self.profiles["match"])
        self.assertEqual((row["available"], row["verified"], row["provenance"]["kind"]), (True, False, "illustrative"))
        self.assertFalse(row["calibrated"])
        self.assertFalse(row["training_eligible"])
        self.assertFalse(row["converted"]["available"])
        self.assertFalse(row["converted"]["verified"])
        self.assertTrue(row["illustrative"]["available"])
        # With a verified stand-in release pinned, catalog reports verified=True and training_eligible=False.
        standin.write(self.folder)
        _, pin = standin.write_wildlife_release(self.folder)
        with standin.pinned(wildlife_pin=pin):
            vrow = wildlife_choice(converted.load("match", self.folder))
            self.assertTrue(vrow["available"])
            self.assertTrue(vrow["verified"])
            self.assertFalse(vrow["calibrated"])
            self.assertFalse(vrow["training_eligible"])
            self.assertEqual(vrow["mode"], "converted")
            self.assertTrue(vrow["converted"]["available"])
            self.assertTrue(vrow["converted"]["verified"])
            self.assertEqual(vrow["converted"]["release_sha256"], pin.release_sha256)
            self.assertTrue(vrow["illustrative"]["available"])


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
        standin.write(self.folder)
        _, pin = standin.write_wildlife_release(self.folder)
        with standin.pinned(wildlife_pin=pin):
            pair = converted.load("match", self.folder)
            cfg = dict(MATCH, wildlife="converted")
            original = Battle(build(cfg, pair))
            card = original.info()["wildlife"]
            self.assertEqual(card["provenance"]["kind"], "converted")
            self.assertTrue(card["verified"])
            self.assertFalse(card["calibrated"])
            self.assertFalse(card["training_eligible"])
            original.advance(40)
            point = freeze(original)
            copy = restore(point, Battle(build(cfg, pair)))
            self.assertEqual(signature(copy), signature(original))
            self.assertTrue(copy.info()["wildlife"]["verified"])

            # Tamper the serialized state to replace the valid SHA with 64 zeros and re-hash the point.
            raw_text = zlib.decompress(point.blob).decode("utf8")
            self.assertIn(pair.rules.fingerprint, raw_text)
            tampered_bytes = raw_text.replace(pair.rules.fingerprint, "0" * 64).encode("utf8")
            bad_point = Point(point.tick, sha256(tampered_bytes).hexdigest(), zlib.compress(tampered_bytes, 1))
            with self.assertRaises(ReplayError):
                restore(bad_point, Battle(build(cfg, pair)))

            # Tamper release_sha256 in the serialized state and re-hash the point.
            tampered_rel = raw_text.replace(pin.release_sha256, "1" * 64).encode("utf8")
            bad_rel = Point(point.tick, sha256(tampered_rel).hexdigest(), zlib.compress(tampered_rel, 1))
            with self.assertRaises(ReplayError):
                restore(bad_rel, Battle(build(cfg, pair)))

            # Tamper provenance.opening.base_opening_sha256 in the serialized state -> ReplayError.
            base_sha = card["provenance"]["opening"]["base_opening_sha256"]
            self.assertIn(base_sha, raw_text)
            tampered_ob = raw_text.replace(base_sha, "2" * 64).encode("utf8")
            bad_ob = Point(point.tick, sha256(tampered_ob).hexdigest(), zlib.compress(tampered_ob, 1))
            with self.assertRaises(ReplayError):
                restore(bad_ob, Battle(build(cfg, pair)))

            # Swapping an illustrative point into a verified converted Battle -> ReplayError.
            illus_battle = Battle(build(dict(MATCH, wildlife="illustrative"), pair))
            illus_battle.advance(40)
            illus_point = freeze(illus_battle)
            with self.assertRaises(ReplayError):
                restore(illus_point, Battle(build(cfg, pair)))

            # Flipping opening_verified / release_verified / verified in a Studio Point -> ReplayError!
            self.assertTrue(card["release_verified"])
            self.assertTrue(card["opening_verified"])
            graph_doc = json.loads(raw_text)
            flipped = False
            for node in graph_doc["rows"]:
                if isinstance(node, list) and len(node) == 4 and node[0] == "object" and node[1] == "wildlife.Wildlife":
                    idx = node[2].index("opening_verified")
                    self.assertIs(node[3][idx], True)
                    node[3][idx] = False
                    flipped = True
                    break
            self.assertTrue(flipped)
            tampered_open_flag = json.dumps(graph_doc, separators=(",", ":"), ensure_ascii=True).encode("utf8")
            bad_open_flag = Point(
                point.tick, sha256(tampered_open_flag).hexdigest(), zlib.compress(tampered_open_flag, 1)
            )
            with self.assertRaises(ReplayError):
                restore(bad_open_flag, Battle(build(cfg, pair)))

        # A release pinned WITHOUT opening_book (derived_opening_sha256=None) separates release_verified=True
        # from opening_verified=False and NEVER lets Studio claim verified=True!
        rel_no_open, pin_no_open = standin.write_wildlife_release(
            self.folder, opening_book=None, relative_path="releases/999113/no-open"
        )
        with standin.pinned(wildlife_pin=pin_no_open):
            pair_no_open = converted.load("match", self.folder, wildlife_dir=rel_no_open)
            choice_no_open = wildlife_choice(pair_no_open)
            self.assertTrue(choice_no_open["converted"]["release_verified"])
            self.assertFalse(choice_no_open["converted"]["opening_verified"])
            self.assertFalse(choice_no_open["converted"]["verified"])
            self.assertFalse(choice_no_open["converted"]["available"])
            self.assertFalse(choice_no_open["verified"])
            b_no_open = Battle(build(dict(MATCH, wildlife="converted"), pair_no_open))
            c_no_open = b_no_open.info()["wildlife"]
            self.assertTrue(c_no_open["release_verified"])
            self.assertFalse(c_no_open["opening_verified"])
            self.assertFalse(c_no_open["verified"])
            # Studio branch restore works on release-only opening and preserves exact separation.
            b_no_open.advance(24)
            pt_no_open = freeze(b_no_open)
            b_no_open_copy = restore(pt_no_open, Battle(build(dict(MATCH, wildlife="converted"), pair_no_open)))
            self.assertEqual(signature(b_no_open_copy), signature(b_no_open))
            self.assertTrue(b_no_open_copy.info()["wildlife"]["release_verified"])
            self.assertFalse(b_no_open_copy.info()["wildlife"]["opening_verified"])
            self.assertFalse(b_no_open_copy.info()["wildlife"]["verified"])

    def test_studio_room_verified_branch_and_release_tampering_refusal(self):
        standin.write(self.folder)
        rel_dir, pin = standin.write_wildlife_release(self.folder)
        with standin.pinned(wildlife_pin=pin):
            pair_match = converted.load("match", self.folder)
            pair_arena = converted.load("arena", self.folder)
            from sim.studio.archive import Store
            from sim.studio.room import Room
            room = Room({"match": pair_match, "arena": pair_arena}, Store(self.folder / "store"), self.scripts)
            dual_per_cfg = dict(
                MATCH,
                wildlife="converted",
                seats=[dict(ai="p"), dict(ai="p")],
            )
            loaded = room.command(dict(id=1, op="load", config=dual_per_cfg))
            self.assertTrue(loaded["meta"]["wildlife"]["verified"])
            self.assertFalse(loaded["meta"]["wildlife"]["calibrated"])
            self.assertFalse(loaded["meta"]["wildlife"]["training_eligible"])
            self.assertIn("opening", loaded["meta"]["wildlife"]["provenance"])
            room.battle.advance(32, sampled=room.sample)
            self.assertFalse(room.battle.error)
            saved = room.command(dict(id=2, op="save"))["saved"]
            self.assertIsNotNone(saved)
            before = signature(room.battle)

            # Live branch + replay branch preserve verified status and exact state parity.
            live_branch = room.command(dict(id=3, op="branch", tick=32))
            self.assertTrue(live_branch["meta"]["wildlife"]["verified"])
            self.assertEqual(signature(room.battle), before)
            room.command(dict(id=4, op="clear"))
            from_replay = room.command(dict(id=5, op="branch", replay=saved, tick=32))
            self.assertTrue(from_replay["meta"]["wildlife"]["verified"])
            self.assertEqual(signature(room.battle), before)
            room.command(dict(id=6, op="clear"))

            # Tampering ONLY groups (including clearing), sources, or replaces on disk rejects Studio load & branch.
            orig_files = {p.name: p.read_bytes() for p in rel_dir.iterdir()}
            for name, mutator in (
                ("groups_cleared", lambda d: d.update(groups=[])),
                ("sources_remapped", lambda d: d["sources"].update(deer="herd")),
                ("replaces_cleared", lambda d: d.update(replaces=[])),
            ):
                with self.subTest(disk_tamper=name):
                    doc = json.loads(orig_files["wildlife.json"].decode("utf8"))
                    mutator(doc)
                    (rel_dir / "wildlife.json").write_text(json.dumps(doc), encoding="utf8")
                    choice = wildlife_choice(pair_match)
                    self.assertFalse(choice["converted"]["available"])
                    self.assertFalse(choice["converted"]["verified"])
                    with self.assertRaises(ValueError):
                        build(dual_per_cfg, pair_match)
                    with self.assertRaises(ValueError):
                        room.command(dict(id=10, op="branch", replay=saved, tick=32))
                    for fname, raw in orig_files.items():
                        (rel_dir / fname).write_bytes(raw)

            # Tampering coverage to drop supplement_rules_binding or islands map evidence (re-signed) rejects Studio!
            for bad_name, cov_mut in (
                ("missing_supplement_binding", lambda c: c.pop("supplement_rules_binding")),
                ("missing_islands_map", lambda c: c["maps"].pop("islands")),
            ):
                with self.subTest(report_tamper=bad_name):
                    cov = json.loads(orig_files["wildlife.coverage.json"].decode("utf8"))
                    cov_mut(cov)
                    cov_raw = (json.dumps(cov, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf8")
                    (rel_dir / "wildlife.coverage.json").write_bytes(cov_raw)
                    summ = json.loads(orig_files["wildlife.summary.json"].decode("utf8"))
                    summ["coverage_sha256"] = digest(cov)
                    sum_raw = (json.dumps(summ, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf8")
                    (rel_dir / "wildlife.summary.json").write_bytes(sum_raw)
                    meta = json.loads(orig_files["release.json"].decode("utf8"))
                    meta["files"] = {
                        fname: sha256((rel_dir / fname).read_bytes()).hexdigest()
                        for fname in sorted(wildlife.RELEASE_FILES)
                    }
                    (rel_dir / "release.json").write_bytes(
                        (json.dumps(meta, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf8")
                    )
                    choice = wildlife_choice(pair_match)
                    self.assertFalse(choice["converted"]["available"])
                    self.assertFalse(choice["converted"]["verified"])
                    with self.assertRaises(ValueError):
                        build(dual_per_cfg, pair_match)
                    for fname, raw in orig_files.items():
                        (rel_dir / fname).write_bytes(raw)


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
