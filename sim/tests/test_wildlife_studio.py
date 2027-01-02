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
from sim.studio.scenes import build, wildlife_book, wildlife_choice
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
        # from opening_verified=False, keeps legacy wildlife=True aligned with catalog (illustrative),
        # rejects full-verified 'converted', and exposes explicit 'release_only' research mode!
        rel_no_open, pin_no_open = standin.write_wildlife_release(
            self.folder, opening_book=None, relative_path="releases/999113/no-open"
        )
        with standin.pinned(wildlife_pin=pin_no_open):
            pair_no_open = converted.load("match", self.folder, wildlife_dir=rel_no_open)
            choice_no_open = wildlife_choice(pair_no_open)
            self.assertTrue(choice_no_open["available"])
            self.assertEqual(choice_no_open["mode"], "illustrative")
            self.assertFalse(choice_no_open["verified"])
            self.assertFalse(choice_no_open["release_verified"])
            self.assertFalse(choice_no_open["opening_verified"])
            self.assertTrue(choice_no_open["converted"]["release_verified"])
            self.assertFalse(choice_no_open["converted"]["opening_verified"])
            self.assertFalse(choice_no_open["converted"]["verified"])
            self.assertFalse(choice_no_open["converted"]["available"])
            self.assertTrue(choice_no_open["release_only"]["available"])
            self.assertTrue(choice_no_open["release_only"]["release_verified"])
            self.assertFalse(choice_no_open["release_only"]["opening_verified"])
            self.assertFalse(choice_no_open["release_only"]["verified"])

            # Full-verified 'converted' rejects partial certification!
            with self.assertRaisesRegex(ValueError, "开局未核验"):
                build(dict(MATCH, wildlife="converted"), pair_no_open)

            # Legacy wildlife=True matches catalog default ('illustrative'), NOT release_only!
            b_bool = Battle(build(dict(MATCH, wildlife=True), pair_no_open))
            b_demo = Battle(build(dict(MATCH, wildlife="illustrative"), pair_no_open))
            self.assertEqual(b_bool.world.checksum(), b_demo.world.checksum())
            self.assertEqual(b_bool.info()["wildlife"]["provenance"]["kind"], "illustrative")
            self.assertEqual(b_bool.info()["wildlife"]["config"], choice_no_open["config"])

            # Explicit 'release_only' runs verified release with unverified opening!
            b_no_open = Battle(build(dict(MATCH, wildlife="release_only"), pair_no_open))
            c_no_open = b_no_open.info()["wildlife"]
            self.assertEqual(c_no_open["provenance"]["kind"], "converted")
            self.assertTrue(c_no_open["release_verified"])
            self.assertFalse(c_no_open["opening_verified"])
            self.assertFalse(c_no_open["verified"])
            self.assertEqual(c_no_open["config"], choice_no_open["release_only"]["config"])
            self.assertNotEqual(b_no_open.world.checksum(), b_demo.world.checksum())

            # Studio branch restore works on release_only and preserves exact separation.
            b_no_open.advance(24)
            pt_no_open = freeze(b_no_open)
            b_no_open_copy = restore(pt_no_open, Battle(build(dict(MATCH, wildlife="release_only"), pair_no_open)))
            self.assertEqual(signature(b_no_open_copy), signature(b_no_open))
            self.assertTrue(b_no_open_copy.info()["wildlife"]["release_verified"])
            self.assertFalse(b_no_open_copy.info()["wildlife"]["opening_verified"])
            self.assertFalse(b_no_open_copy.info()["wildlife"]["verified"])

            # Cross-mode restore (release_only point into illustrative or vice versa) is refused!
            with self.assertRaises(ReplayError):
                restore(pt_no_open, Battle(build(dict(MATCH, wildlife="illustrative"), pair_no_open)))
            with self.assertRaises(ReplayError):
                restore(pt_no_open, Battle(build(dict(MATCH, wildlife=True), pair_no_open)))

            # Flipping opening_verified=True in a release_only Point is refused!
            raw_ro = zlib.decompress(pt_no_open.blob).decode("utf8")
            doc_ro = json.loads(raw_ro)
            flipped_ro = False
            for node in doc_ro["rows"]:
                if isinstance(node, list) and len(node) == 4 and node[0] == "object" and node[1] == "wildlife.Wildlife":
                    idx = node[2].index("opening_verified")
                    self.assertIs(node[3][idx], False)
                    node[3][idx] = True
                    flipped_ro = True
                    break
            self.assertTrue(flipped_ro)
            tampered_ro = json.dumps(doc_ro, separators=(",", ":"), ensure_ascii=True).encode("utf8")
            bad_ro_pt = Point(pt_no_open.tick, sha256(tampered_ro).hexdigest(), zlib.compress(tampered_ro, 1))
            with self.assertRaises(ReplayError):
                restore(bad_ro_pt, Battle(build(dict(MATCH, wildlife="release_only"), pair_no_open)))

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


class CertificationMatrix(Case):
    """Public synthetic 0-tick & branch regression matrix for Studio catalog / legacy bool / explicit modes."""

    def _assert_world_matches_catalog_slot(self, battle, book, slot):
        card = battle.info()["wildlife"]
        rep = battle.world.systems.wildlife.report(battle.world)
        self.assertEqual(card["config"], slot["config"])
        self.assertEqual(card["provenance"], slot["provenance"])
        self.assertEqual(digest(book), slot["opening_digest"])
        for key in ("verified", "release_verified", "opening_verified", "calibrated", "training_eligible"):
            self.assertEqual(card[key], slot[key], key)
            self.assertEqual(rep[key], slot[key], key)
        self.assertFalse(card["calibrated"])
        self.assertFalse(card["training_eligible"])

    def _assert_preview_matches_world(self, cfg, pair, battle):
        land = build(cfg, pair, preview=True)
        actual = battle.snapshot()["wildlife"]
        self.assertEqual([(a["species"], a["behavior"], a["pos"]) for a in actual], land["wildlife"])

    def test_synthetic_matrix_catalog_bool_explicit_digests_and_branch_stability(self):
        from unittest.mock import patch
        from sim.studio.archive import Store
        from sim.studio.room import Room

        base_dir = standin.write(self.folder)
        arena_pair = converted.load("arena", self.folder)
        plain_pair = converted.load("match", self.folder)
        zero_cfg = dict(MATCH, limit_s=20)
        plain_battle = Battle(build(zero_cfg, plain_pair))
        plain_checksum = plain_battle.world.checksum()

        # 1. Disabled (absent & False) stays untouched across every environment.
        self.assertEqual(Battle(build(dict(zero_cfg, wildlife=False), plain_pair)).world.checksum(), plain_checksum)
        self.assertNotIn("wildlife", plain_battle.info())
        self.assertNotIn("wildlife", build(zero_cfg, plain_pair, preview=True))

        # 2. No pin / illustrative.
        cat_demo = wildlife_choice(plain_pair)
        self.assertTrue(cat_demo["available"])
        self.assertEqual(cat_demo["mode"], "illustrative")
        self.assertFalse(cat_demo["verified"])
        self.assertFalse(cat_demo["release_verified"])
        self.assertFalse(cat_demo["opening_verified"])
        self.assertFalse(cat_demo["converted"]["available"])
        self.assertFalse(cat_demo["release_only"]["available"])
        self.assertTrue(cat_demo["illustrative"]["available"])

        b_demo_bool = Battle(build(dict(zero_cfg, wildlife=True), plain_pair))
        b_demo_exp = Battle(build(dict(zero_cfg, wildlife="illustrative"), plain_pair))
        self.assertEqual(b_demo_bool.world.checksum(), b_demo_exp.world.checksum())
        self._assert_world_matches_catalog_slot(b_demo_bool, wildlife_book(True, plain_pair), cat_demo)
        self._assert_world_matches_catalog_slot(b_demo_exp, wildlife_book("illustrative", plain_pair), cat_demo["illustrative"])
        self._assert_preview_matches_world(dict(zero_cfg, wildlife=True), plain_pair, b_demo_bool)
        with self.assertRaisesRegex(ValueError, "已核验"):
            build(dict(zero_cfg, wildlife="converted"), plain_pair)
        with self.assertRaisesRegex(ValueError, "已核验"):
            build(dict(zero_cfg, wildlife="release_only"), plain_pair)

        # Prepare synthetic releases: release-only pin AND full matched pin.
        rel_ro_dir, pin_ro = standin.write_wildlife_release(
            self.folder, opening_book=None, relative_path="releases/999113/matrix-release-only"
        )
        rel_full_dir, pin_full = standin.write_wildlife_release(
            self.folder, opening_book=standin.BOOK, relative_path="releases/999113/matrix-full"
        )

        # 3. Release-only pin (tested BOTH via pin.relative_path AND explicit wildlife_dir — exact P2 repro!).
        with standin.pinned(wildlife_pin=pin_ro):
            for mount_kind, pair_ro in (
                ("relative_path", converted.load("match", self.folder)),
                ("explicit_dir", converted.load("match", self.folder, wildlife_dir=rel_ro_dir)),
            ):
                with self.subTest(release_only_mount=mount_kind):
                    cat_ro = wildlife_choice(pair_ro)
                    self.assertTrue(cat_ro["available"])
                    self.assertEqual(cat_ro["mode"], "illustrative")
                    self.assertFalse(cat_ro["verified"])
                    self.assertFalse(cat_ro["release_verified"])
                    self.assertFalse(cat_ro["opening_verified"])
                    self.assertFalse(cat_ro["converted"]["available"])
                    self.assertFalse(cat_ro["converted"]["verified"])
                    self.assertTrue(cat_ro["converted"]["release_verified"])
                    self.assertFalse(cat_ro["converted"]["opening_verified"])
                    self.assertTrue(cat_ro["release_only"]["available"])
                    self.assertFalse(cat_ro["release_only"]["verified"])
                    self.assertTrue(cat_ro["release_only"]["release_verified"])
                    self.assertFalse(cat_ro["release_only"]["opening_verified"])
                    self.assertTrue(cat_ro["illustrative"]["available"])

                    # Disabled still matches baseline.
                    self.assertEqual(Battle(build(dict(zero_cfg, wildlife=False), pair_ro)).world.checksum(), plain_checksum)

                    # Legacy bool wildlife=True MUST match catalog ('illustrative'), NOT 'release_only'!
                    b_ro_bool = Battle(build(dict(zero_cfg, wildlife=True), pair_ro))
                    b_ro_demo = Battle(build(dict(zero_cfg, wildlife="illustrative"), pair_ro))
                    b_ro_exp = Battle(build(dict(zero_cfg, wildlife="release_only"), pair_ro))
                    self.assertEqual(b_ro_bool.world.checksum(), b_ro_demo.world.checksum())
                    self.assertNotEqual(b_ro_bool.world.checksum(), b_ro_exp.world.checksum())
                    self._assert_world_matches_catalog_slot(b_ro_bool, wildlife_book(True, pair_ro), cat_ro)
                    self._assert_world_matches_catalog_slot(b_ro_demo, wildlife_book("illustrative", pair_ro), cat_ro["illustrative"])
                    self._assert_world_matches_catalog_slot(b_ro_exp, wildlife_book("release_only", pair_ro), cat_ro["release_only"])
                    self._assert_preview_matches_world(dict(zero_cfg, wildlife=True), pair_ro, b_ro_bool)
                    self._assert_preview_matches_world(dict(zero_cfg, wildlife="release_only"), pair_ro, b_ro_exp)

                    # Full verification mode ('converted') MUST reject partial certification!
                    with self.assertRaisesRegex(ValueError, "开局未核验"):
                        build(dict(zero_cfg, wildlife="converted"), pair_ro)
                    with self.assertRaisesRegex(ValueError, "开局未核验"):
                        build(dict(zero_cfg, wildlife="converted"), pair_ro, preview=True)

            # Save + branch in Room under release-only pin for BOTH wildlife=True and wildlife='release_only'.
            from sim.studio.diagnose import diagnose as studio_diagnose
            pair_ro = converted.load("match", self.folder)
            # Diagnose verify=True (paused/restored/headless) matches exact wildlife_book semantics on BOTH bool and release_only!
            for diag_wild in (True, "release_only"):
                diag_res = studio_diagnose(
                    dict(zero_cfg, wildlife=diag_wild, seats=[dict(ai="p"), dict(ai="p")]),
                    pair_ro,
                    self.scripts,
                    seconds=2,
                    window_s=2,
                    verify=True,
                )
                self.assertTrue(diag_res["verified"]["identical"], diag_res)
            store_ro = Store(self.folder / "store_ro")
            room_ro = Room({"match": pair_ro, "arena": arena_pair}, store_ro, self.scripts)
            loaded_ro_bool = room_ro.command(dict(id=1, op="load", config=dict(zero_cfg, wildlife=True)))
            self.assertEqual(loaded_ro_bool["meta"]["wildlife"]["provenance"]["kind"], "illustrative")
            saved_ro_bool = room_ro.command(dict(id=2, op="save"))["saved"]
            sig_ro_bool = signature(room_ro.battle)
            room_ro.command(dict(id=3, op="clear"))
            br_ro_bool = room_ro.command(dict(id=4, op="branch", replay=saved_ro_bool, tick=0))
            self.assertEqual(br_ro_bool["meta"]["wildlife"]["provenance"]["kind"], "illustrative")
            self.assertEqual(signature(room_ro.battle), sig_ro_bool)
            room_ro.command(dict(id=5, op="clear"))

            loaded_ro_exp = room_ro.command(dict(id=6, op="load", config=dict(zero_cfg, wildlife="release_only")))
            self.assertEqual(loaded_ro_exp["meta"]["wildlife"]["provenance"]["kind"], "converted")
            self.assertTrue(loaded_ro_exp["meta"]["wildlife"]["release_verified"])
            self.assertFalse(loaded_ro_exp["meta"]["wildlife"]["opening_verified"])
            self.assertFalse(loaded_ro_exp["meta"]["wildlife"]["verified"])
            saved_ro_exp = room_ro.command(dict(id=7, op="save"))["saved"]
            sig_ro_exp = signature(room_ro.battle)
            room_ro.command(dict(id=8, op="clear"))
            br_ro_exp = room_ro.command(dict(id=9, op="branch", replay=saved_ro_exp, tick=0))
            self.assertTrue(br_ro_exp["meta"]["wildlife"]["release_verified"])
            self.assertFalse(br_ro_exp["meta"]["wildlife"]["opening_verified"])
            self.assertFalse(br_ro_exp["meta"]["wildlife"]["verified"])
            self.assertEqual(signature(room_ro.battle), sig_ro_exp)
            room_ro.command(dict(id=10, op="clear"))

        # 4. Full matched pin: legacy bool -> converted (verified=True), release_only -> REJECTED!
        with standin.pinned(wildlife_pin=pin_full):
            pair_full = converted.load("match", self.folder)
            cat_full = wildlife_choice(pair_full)
            self.assertTrue(cat_full["available"])
            self.assertEqual(cat_full["mode"], "converted")
            self.assertTrue(cat_full["verified"])
            self.assertTrue(cat_full["release_verified"])
            self.assertTrue(cat_full["opening_verified"])
            self.assertTrue(cat_full["converted"]["available"])
            self.assertTrue(cat_full["converted"]["verified"])
            self.assertFalse(cat_full["release_only"]["available"])
            self.assertTrue(cat_full["illustrative"]["available"])

            b_full_bool = Battle(build(dict(zero_cfg, wildlife=True), pair_full))
            b_full_conv = Battle(build(dict(zero_cfg, wildlife="converted"), pair_full))
            b_full_demo = Battle(build(dict(zero_cfg, wildlife="illustrative"), pair_full))
            self.assertEqual(b_full_bool.world.checksum(), b_full_conv.world.checksum())
            self.assertNotEqual(b_full_bool.world.checksum(), b_full_demo.world.checksum())
            self._assert_world_matches_catalog_slot(b_full_bool, wildlife_book(True, pair_full), cat_full)
            self._assert_world_matches_catalog_slot(b_full_conv, wildlife_book("converted", pair_full), cat_full["converted"])
            self._assert_world_matches_catalog_slot(b_full_demo, wildlife_book("illustrative", pair_full), cat_full["illustrative"])
            self._assert_preview_matches_world(dict(zero_cfg, wildlife=True), pair_full, b_full_bool)
            with self.assertRaisesRegex(ValueError, "完整核验"):
                build(dict(zero_cfg, wildlife="release_only"), pair_full)

            # Replays saved under release-only pin CANNOT silently switch mode when upgraded to full pin!
            room_full_check = Room({"match": pair_full, "arena": arena_pair}, store_ro, self.scripts)
            with self.assertRaises(ValueError):
                room_full_check.command(dict(id=20, op="branch", replay=saved_ro_bool, tick=0))
            with self.assertRaises(ValueError):
                room_full_check.command(dict(id=21, op="branch", replay=saved_ro_exp, tick=0))

            # Save full-verified replay and verify it cannot silently downgrade under release-only pin!
            store_full = Store(self.folder / "store_full")
            room_full = Room({"match": pair_full, "arena": arena_pair}, store_full, self.scripts)
            room_full.command(dict(id=22, op="load", config=dict(zero_cfg, wildlife=True)))
            saved_full_bool = room_full.command(dict(id=23, op="save"))["saved"]
            room_full.command(dict(id=24, op="clear"))

        with standin.pinned(wildlife_pin=pin_ro):
            pair_ro_again = converted.load("match", self.folder)
            room_downgrade = Room({"match": pair_ro_again, "arena": arena_pair}, store_full, self.scripts)
            with self.assertRaises(ValueError):
                room_downgrade.command(dict(id=25, op="branch", replay=saved_full_bool, tick=0))

        # 5. Valid alternate base opening (full pin exists for canonical BOOK, current pair uses alternate base!).
        alt_book = deepcopy(standin.BOOK)
        alt_book["stock"] = [250, 250, 120, 180]
        alt_folder = self.folder / "alt_profiles"
        alt_base = standin.write(alt_folder)
        (alt_base / "openings.json").write_text(json.dumps(alt_book), encoding="utf8")
        # Copy the pinned full release into alt_folder so pin_full.relative_path resolves on disk.
        alt_rel_dir, alt_pin_canonical = standin.write_wildlife_release(
            alt_folder, opening_book=standin.BOOK, relative_path="releases/999113/matrix-full"
        )
        self.assertEqual(alt_pin_canonical, pin_full)
        # A mode-specific override alone must not bypass the joint five-document check.
        with standin.pinned(wildlife_pin=pin_full), patch.object(converted, "BOOK", digest(alt_book)):
            with self.assertRaisesRegex(ValueError, "开局与已核验的 Build"):
                converted.load("match", alt_folder)
        # Pin the alternate synthetic base in both checks. Keep wildlife bound to the canonical base.
        with standin.pinned(wildlife_pin=pin_full, opening_book=alt_book):
            self.assertEqual(converted.load_build(converted.DEFAULT_BUILD, alt_folder).pin.opening_sha256,
                             digest(alt_book))
            pair_alt = converted.load("match", alt_folder)
            cat_alt = wildlife_choice(pair_alt)
            self.assertTrue(cat_alt["available"])
            self.assertEqual(cat_alt["mode"], "illustrative")
            self.assertFalse(cat_alt["verified"])
            self.assertFalse(cat_alt["release_verified"])
            self.assertFalse(cat_alt["opening_verified"])
            self.assertFalse(cat_alt["converted"]["available"])
            self.assertTrue(cat_alt["converted"]["release_verified"])
            self.assertFalse(cat_alt["converted"]["opening_verified"])
            self.assertIn("另一份开局", cat_alt["converted"]["reason"])
            self.assertTrue(cat_alt["release_only"]["available"])
            self.assertTrue(cat_alt["release_only"]["release_verified"])
            self.assertFalse(cat_alt["release_only"]["opening_verified"])
            self.assertFalse(cat_alt["release_only"]["verified"])

            b_alt_bool = Battle(build(dict(zero_cfg, wildlife=True), pair_alt))
            b_alt_demo = Battle(build(dict(zero_cfg, wildlife="illustrative"), pair_alt))
            b_alt_ro = Battle(build(dict(zero_cfg, wildlife="release_only"), pair_alt))
            self.assertEqual(b_alt_bool.world.checksum(), b_alt_demo.world.checksum())
            self.assertNotEqual(b_alt_bool.world.checksum(), b_alt_ro.world.checksum())
            self._assert_world_matches_catalog_slot(b_alt_bool, wildlife_book(True, pair_alt), cat_alt)
            self._assert_world_matches_catalog_slot(b_alt_ro, wildlife_book("release_only", pair_alt), cat_alt["release_only"])
            with self.assertRaisesRegex(ValueError, "开局未核验"):
                build(dict(zero_cfg, wildlife="converted"), pair_alt)

            # Save + branch alternate-base release_only in Room preserves exact state.
            store_alt = Store(self.folder / "store_alt")
            room_alt = Room({"match": pair_alt, "arena": arena_pair}, store_alt, self.scripts)
            room_alt.command(dict(id=30, op="load", config=dict(zero_cfg, wildlife="release_only")))
            saved_alt = room_alt.command(dict(id=31, op="save"))["saved"]
            sig_alt = signature(room_alt.battle)
            room_alt.command(dict(id=32, op="clear"))
            br_alt = room_alt.command(dict(id=33, op="branch", replay=saved_alt, tick=0))
            self.assertTrue(br_alt["meta"]["wildlife"]["release_verified"])
            self.assertFalse(br_alt["meta"]["wildlife"]["opening_verified"])
            self.assertFalse(br_alt["meta"]["wildlife"]["verified"])
            self.assertEqual(signature(room_alt.battle), sig_alt)

        self.assertEqual(converted.profile_pin(converted.DEFAULT_BUILD).opening_sha256, digest(standin.BOOK))
        with self.assertRaisesRegex(ValueError, "配套机制配置指纹不符"):
            converted.load("match", alt_folder)

        # 6. Unavailable converted / missing materials / report_only / stray live-v1.
        # 6a. Pin points to missing relative_path on disk (no explicit wildlife_dir): falls back to illustrative.
        missing_pin = converted.WildlifePin(
            **{
                **{f: getattr(pin_full, f) for f in pin_full.__dataclass_fields__},
                "relative_path": "releases/999113/does-not-exist",
            }
        )
        with standin.pinned(wildlife_pin=missing_pin):
            pair_miss = converted.load("match", self.folder)
            cat_miss = wildlife_choice(pair_miss)
            self.assertTrue(cat_miss["available"])
            self.assertEqual(cat_miss["mode"], "illustrative")
            self.assertFalse(cat_miss["converted"]["available"])
            self.assertFalse(cat_miss["release_only"]["available"])
            self.assertTrue(cat_miss["illustrative"]["available"])
            b_miss_bool = Battle(build(dict(zero_cfg, wildlife=True), pair_miss))
            self._assert_world_matches_catalog_slot(b_miss_bool, wildlife_book(True, pair_miss), cat_miss)
            with self.assertRaisesRegex(ValueError, "缺少"):
                build(dict(zero_cfg, wildlife="converted"), pair_miss)
            with self.assertRaisesRegex(ValueError, "缺少"):
                build(dict(zero_cfg, wildlife="release_only"), pair_miss)

        # 6b. Explicit wildlife_dir pointing to missing path OR unpinned dir: top-level available=False, bool rejected, demo ok.
        for bad_label, bad_dir in (
            ("explicit_missing", self.folder / "no_such_release"),
            ("explicit_unpinned", rel_full_dir),
        ):
            with self.subTest(unavailable_case=bad_label):
                pair_bad = converted.load("match", self.folder, wildlife_dir=bad_dir)
                cat_bad = wildlife_choice(pair_bad)
                self.assertFalse(cat_bad["available"])
                self.assertFalse(cat_bad["converted"]["available"])
                self.assertFalse(cat_bad["release_only"]["available"])
                self.assertTrue(cat_bad["illustrative"]["available"])
                for bad_mode in (True, "converted", "release_only"):
                    with self.assertRaises((OSError, ValueError)):
                        build(dict(zero_cfg, wildlife=bad_mode), pair_bad)
                b_bad_demo = Battle(build(dict(zero_cfg, wildlife="illustrative"), pair_bad))
                self._assert_world_matches_catalog_slot(b_bad_demo, wildlife_book("illustrative", pair_bad), cat_bad["illustrative"])

        # 6c. report_only RMS pin NEVER gains release_only or converted eligibility!
        from sim.tests.test_wildlife_w1_w7 import _write_synthetic_bot_release
        bot_dir, _ = _write_synthetic_bot_release(self.folder / "bot_report_only", rules=standin.RULES, opening_book=standin.BOOK)
        report_only_pin = converted.pin_for_release(
            bot_dir, standin.RULES, opening_book=standin.BOOK, require_rms_source_check=False
        )
        self.assertEqual(report_only_pin.rms_reference_audit, "report_only")
        with standin.pinned(wildlife_pin=report_only_pin):
            pair_rep_only = converted.load("match", self.folder, wildlife_dir=bot_dir)
            cat_rep = wildlife_choice(pair_rep_only)
            self.assertFalse(cat_rep["available"])
            self.assertFalse(cat_rep["converted"]["available"])
            self.assertFalse(cat_rep["converted"]["release_verified"])
            self.assertFalse(cat_rep["release_only"]["available"])
            self.assertFalse(cat_rep["release_only"]["release_verified"])
            self.assertTrue(cat_rep["illustrative"]["available"])
            for bad_mode in (True, "converted", "release_only"):
                with self.assertRaisesRegex(ValueError, "report_only|RMS"):
                    build(dict(zero_cfg, wildlife=bad_mode), pair_rep_only)
            b_rep_demo = Battle(build(dict(zero_cfg, wildlife="illustrative"), pair_rep_only))
            self._assert_world_matches_catalog_slot(b_rep_demo, wildlife_book("illustrative", pair_rep_only), cat_rep["illustrative"])

        # 6d. Stray live-v1/wildlife.json rejects bool, converted, and release_only; explicit illustrative still works.
        stray = base_dir / "wildlife.json"
        stray.write_text(json.dumps(wildlife.load()), encoding="utf8")
        try:
            cat_stray = wildlife_choice(plain_pair)
            self.assertFalse(cat_stray["available"])
            self.assertFalse(cat_stray["converted"]["available"])
            self.assertFalse(cat_stray["release_only"]["available"])
            self.assertTrue(cat_stray["illustrative"]["available"])
            for bad_mode in (True, "converted", "release_only"):
                with self.assertRaisesRegex(ValueError, "live-v1"):
                    build(dict(zero_cfg, wildlife=bad_mode), plain_pair)
            b_stray_demo = Battle(build(dict(zero_cfg, wildlife="illustrative"), plain_pair))
            self._assert_world_matches_catalog_slot(b_stray_demo, wildlife_book("illustrative", plain_pair), cat_stray["illustrative"])
        finally:
            stray.unlink()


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
