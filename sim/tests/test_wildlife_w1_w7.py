"""W1 versioned wildlife release selection and W7 map generation constraints tests.

Public synthetic data only. Never reads or fabricates authentic game DAT/RMS data.
"""
from __future__ import annotations

from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from hashlib import sha256
from io import StringIO
import json
from math import dist, floor
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sim import Grid, Order, Slot, World, batch, converted, preflight, wildlife
from sim.__main__ import execute as cli_execute, parser as cli_parser
from sim.accounting import summarize
from sim.economy import audit
from sim.map import CARDINAL
from sim.match import Match, openings, play, setup
from sim.per import host_snapshot
from sim.per.host_catalog import Catalog
from sim.per.host_match import Package, ScriptMatch
from sim.per.sources import MappingSource
from sim.rules import Rules, digest
from sim.session import ReplayError, Session
from sim.session.__main__ import main as session_cli
from sim.session.codec import Limits, decode as session_decode, document as session_document
from sim.tests import studio_standin as standin
from sim.tests.test_native_profiles import _mock_native_runtime
from sim.viewer import frame
from sim.viewer.__main__ import generate as viewer_generate, parser as viewer_parser
from tools import rl_training_eligibility as eligibility

SIM = Path(__file__).resolve().parents[1]
RULES = Rules.load(SIM / "standard.json")
REF_RULES = Rules.load(SIM / "reference.json")
BASE = json.loads((SIM / "combined.json").read_text(encoding="utf8"))
DEMO_BOOK = wildlife.opening(BASE)


def _rewrite_release_file(rel_dir: Path, filename: str, mutate_fn) -> None:
    """Mutate one file inside a release dir and optionally re-hash release.json if requested."""
    path = rel_dir / filename
    doc = json.loads(path.read_text(encoding="utf8"))
    mutate_fn(doc)
    raw = (json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf8")
    path.write_bytes(raw)


def _resign_release(rel_dir: Path, *, cascade: bool = False) -> None:
    """Recompute release.json file hashes (and optionally coverage/summary digests)."""
    meta = json.loads((rel_dir / "release.json").read_text(encoding="utf8"))
    wdoc = json.loads((rel_dir / "wildlife.json").read_text(encoding="utf8"))
    wsha = digest(wdoc)
    meta["wildlife_sha256"] = wsha
    if cascade:
        cov = json.loads((rel_dir / "wildlife.coverage.json").read_text(encoding="utf8"))
        cov["wildlife_sha256"] = wsha
        (rel_dir / "wildlife.coverage.json").write_bytes(
            (json.dumps(cov, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf8")
        )
        summ = json.loads((rel_dir / "wildlife.summary.json").read_text(encoding="utf8"))
        summ["wildlife_sha256"] = wsha
        summ["coverage_sha256"] = digest(cov)
        (rel_dir / "wildlife.summary.json").write_bytes(
            (json.dumps(summ, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf8")
        )
    meta["files"] = {
        name: sha256((rel_dir / name).read_bytes()).hexdigest()
        for name in sorted(wildlife.RELEASE_FILES)
    }
    raw = (json.dumps(meta, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf8")
    (rel_dir / "release.json").write_bytes(raw)


def _reachable(w: World, owner: int) -> set[tuple[int, int]]:
    unit = next(u for u in w.units.values() if u.owner == owner and u.kind == "villager")
    start = (floor(unit.x), floor(unit.y))
    seen, stack = {start}, [start]
    while stack:
        x, y = stack.pop()
        for dx, dy in CARDINAL:
            cell = (x + dx, y + dy)
            if cell not in seen and w.grid.open(*cell, "land"):
                seen.add(cell)
                stack.append(cell)
    return seen


class W1VersionedRelease(unittest.TestCase):
    def test_production_wildlife_digests_table_is_empty_and_live_pins_untouched(self):
        self.assertEqual(converted.WILDLIFE_DIGESTS, {})
        self.assertEqual(converted.LIVE, "02d7d0dd0c1b8c9a21fe63f88185b1c8cf659e550277a1bf2e76cb50d5c27c82")
        self.assertEqual(converted.BOOK, "acc8b1d5bf26dac995cdbe29312482e86eadbf95865c295b182a99d545299209")
        self.assertEqual(converted.INDEX, "3f449ea2eab25f0898f4e864afb0fd08cb6658043a4670b9536f9c80bab3e692")
        self.assertEqual(converted.CIVS, "37727884d5c54799dfc85f7bb53a41ba5564a61e8b48c17ef3f2efc5cb2c10d5")
        self.assertEqual(converted.WEAPONS, "8e848f75c99d9583407997719b17aaf6ae367d99aa3a89d4866a6988414f51a0")

    def test_release_manifest_coverage_positive_and_negative_cases(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            rel_dir, pin = standin.write_wildlife_release(root)

            # Unpinned candidate release is rejected by default (require_verified=True).
            with self.assertRaisesRegex(ValueError, "未核验"):
                wildlife.load_release(rel_dir, rules=RULES)
            with self.assertRaisesRegex(ValueError, "未核验"):
                wildlife.resolve(rel_dir, rules=RULES)
            with self.assertRaisesRegex(ValueError, "未核验"):
                wildlife.resolve(rel_dir / "release.json", rules=RULES)
            with self.assertRaisesRegex(ValueError, "未核验"):
                wildlife.resolve(rel_dir / "wildlife.json", rules=RULES)

            # Inspectable read-only with require_verified=False, still marked verified=False.
            inspected = wildlife.load_release(rel_dir, rules=RULES, require_verified=False)
            self.assertFalse(inspected.verified)
            self.assertFalse(inspected.calibrated)
            self.assertFalse(inspected.training_eligible)
            self.assertNotIn("release", inspected.profile["provenance"])

            # Pinned release passes and binds verified=True, calibrated=False, training_eligible=False.
            with standin.pinned(wildlife_pin=pin):
                for target in (rel_dir, rel_dir / "release.json", rel_dir / "wildlife.json"):
                    with self.subTest(target=target.name):
                        loaded = wildlife.load_release(target, rules=RULES)
                        self.assertTrue(loaded.verified)
                        self.assertFalse(loaded.calibrated)
                        self.assertFalse(loaded.training_eligible)
                        self.assertEqual(loaded.rules_sha256, RULES.fingerprint)
                        self.assertEqual(loaded.release_sha256, pin.release_sha256)
                        self.assertIn("release", loaded.profile["provenance"])
                        book = wildlife.opening(BASE, target, rules=RULES)
                        w, _ = setup(Match(limit_s=6), seed=1, rules=RULES, book=book)
                        audit(w)
                        rep = w.systems.wildlife.report(w)
                        self.assertTrue(rep["verified"])
                        self.assertFalse(rep["calibrated"])
                        self.assertFalse(rep["training_eligible"])

                # Cross-version rules rejected even when release is valid for standard.json.
                with self.assertRaisesRegex(ValueError, "规则指纹不符"):
                    wildlife.load_release(rel_dir, rules=REF_RULES)

                # Empty path, whitespace, nonexistent, empty directory, extra file, symlink.
                for bad in ("", "   ", root / "does-not-exist"):
                    with self.subTest(bad=bad), self.assertRaises((ValueError, FileNotFoundError)):
                        wildlife.resolve(bad, rules=RULES)
                empty_dir = root / "empty"
                empty_dir.mkdir()
                with self.assertRaisesRegex(ValueError, "release.json"):
                    wildlife.load_release(empty_dir, rules=RULES)

                # Extra unlisted file in release dir rejected.
                extra_file = rel_dir / "extra.txt"
                extra_file.write_text("stray", encoding="utf8")
                with self.assertRaisesRegex(ValueError, "未登记|不完整"):
                    wildlife.load_release(rel_dir, rules=RULES)
                extra_file.unlink()

                # Symlink release dir rejected.
                link_dir = root / "link-release"
                link_dir.symlink_to(rel_dir)
                with self.assertRaisesRegex(ValueError, "符号链接"):
                    wildlife.load_release(link_dir, rules=RULES)
                link_dir.unlink()

                # Tamper each release artifact and verify rejection.
                originals = {p.name: p.read_bytes() for p in rel_dir.iterdir()}
                for fname in ("wildlife.json", "wildlife.coverage.json", "wildlife.summary.json"):
                    with self.subTest(tampered=fname):
                        (rel_dir / fname).write_bytes(originals[fname] + b" ")
                        with self.assertRaisesRegex(ValueError, "摘要"):
                            wildlife.load_release(rel_dir, rules=RULES)
                        (rel_dir / fname).write_bytes(originals[fname])

                # Missing coverage file rejected.
                (rel_dir / "wildlife.coverage.json").unlink()
                with self.assertRaisesRegex(ValueError, "不完整"):
                    wildlife.load_release(rel_dir, rules=RULES)
                (rel_dir / "wildlife.coverage.json").write_bytes(originals["wildlife.coverage.json"])

                # Re-signed release with different content still fails pinned digest check.
                _rewrite_release_file(rel_dir, "wildlife.json", lambda d: d["species"]["wolf"].update(speed=1.15))
                _resign_release(rel_dir, cascade=True)
                with self.assertRaisesRegex(ValueError, "摘要"):
                    wildlife.load_release(rel_dir, rules=RULES)
                for name, raw in originals.items():
                    (rel_dir / name).write_bytes(raw)

            # Negative coverage / summary / manifest qualification invariants (checked even with require_verified=False).
            neg_cases = [
                ("calibrated_true_manifest", lambda d: _rewrite_release_file(d, "release.json", lambda m: m.update(calibrated=True))),
                ("training_true_manifest", lambda d: _rewrite_release_file(d, "release.json", lambda m: m.update(training_eligible=True))),
                ("coverage_unpublishable", lambda d: (
                    _rewrite_release_file(d, "wildlife.coverage.json", lambda c: c.update(publishable=False)),
                    _resign_release(d),
                )),
                ("coverage_unmatched", lambda d: (
                    _rewrite_release_file(d, "wildlife.coverage.json", lambda c: c.update(version_matched=False)),
                    _resign_release(d),
                )),
                ("coverage_blockers", lambda d: (
                    _rewrite_release_file(d, "wildlife.coverage.json", lambda c: c.update(blockers=[{"code": "x"}])),
                    _resign_release(d),
                )),
                ("coverage_missing_terrain", lambda d: (
                    _rewrite_release_file(d, "wildlife.coverage.json", lambda c: c.update(missing_terrains=["islands"])),
                    _resign_release(d),
                )),
                ("coverage_training_true", lambda d: (
                    _rewrite_release_file(d, "wildlife.coverage.json", lambda c: c.update(training_eligible=True)),
                    _resign_release(d),
                )),
                ("summary_digest_mismatch", lambda d: (
                    _rewrite_release_file(d, "wildlife.summary.json", lambda s: s.update(coverage_sha256="0" * 64)),
                    _resign_release(d),
                )),
                ("summary_binding_unmatched", lambda d: (
                    _rewrite_release_file(d, "wildlife.summary.json", lambda s: s.update(rules_binding_status="mismatch")),
                    _resign_release(d),
                )),
                ("wildlife_kind_illustrative", lambda d: (
                    _rewrite_release_file(d, "wildlife.json", lambda w: w.update(provenance={"kind": "illustrative"})),
                    _resign_release(d),
                )),
            ]
            for label, mutator in neg_cases:
                with self.subTest(neg=label):
                    cdir = root / f"neg-{label}"
                    rdir, _ = standin.write_wildlife_release(cdir)
                    mutator(rdir)
                    with self.assertRaises(ValueError):
                        wildlife.load_release(rdir, rules=RULES, require_verified=False)

    def test_unified_entry_points_cli_viewer_preflight_batch_session_and_eligibility(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            standin.write(root)
            rel_dir, pin = standin.write_wildlife_release(root)
            wrong_rel, _ = standin.write_wildlife_release(
                root, rules=REF_RULES, relative_path="releases/999113/wrong-ref"
            )
            base_book_path = root / "combined.json"
            base_book_path.write_text(json.dumps(BASE), encoding="utf8")

            # 1. CLI empty string --wildlife "" is explicitly rejected (no silent demo fallback).
            empty_proc = subprocess.run(
                [sys.executable, "-E", "-S", "-B", "-m", "sim", "match",
                 "--rules", str(SIM / "standard.json"), "--openings", str(base_book_path),
                 "--wildlife", "", "--seconds", "2", "--stdout-only"],
                capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(empty_proc.returncode, 0)
            self.assertTrue(empty_proc.stderr.strip())

            # Unverified release dir rejected by unmodified CLI process.
            unver_proc = subprocess.run(
                [sys.executable, "-E", "-S", "-B", "-m", "sim", "match",
                 "--rules", str(SIM / "standard.json"), "--openings", str(base_book_path),
                 "--wildlife", str(rel_dir), "--seconds", "2", "--stdout-only"],
                capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(unver_proc.returncode, 0)
            self.assertIn("未核验", unver_proc.stderr)

            # Explicit demo modes (--wildlife, --wildlife demo, --wildlife illustrative) succeed.
            for argv_tail in (["--wildlife"], ["--wildlife", "demo"], ["--wildlife", "illustrative"]):
                args = cli_parser().parse_args([
                    "match", "--rules", str(SIM / "standard.json"), "--openings", str(base_book_path),
                    "--seconds", "2", "--seed", "1", *argv_tail,
                ])
                res = cli_execute(args)
                self.assertEqual(res["systems"]["wildlife"]["provenance"]["kind"], "illustrative")
                self.assertFalse(res["systems"]["wildlife"]["verified"])
                self.assertFalse(res["systems"]["wildlife"]["training_eligible"])

            # 2. With pinned stand-in release, all entry points accept verified release and reject bad ones.
            with standin.pinned(wildlife_pin=pin):
                pair = converted.load("match", root)
                arena_pair = converted.load("arena", root)

                # CLI match via converted pair + explicit release / converted / illustrative.
                args_conv = cli_parser().parse_args([
                    "match", "--rules", str(pair.rules_path), "--openings", str(pair.options_path),
                    "--seconds", "4", "--seed", "3", "--wildlife", "converted",
                ])
                res_conv = cli_execute(args_conv, pair=pair)
                self.assertTrue(res_conv["systems"]["wildlife"]["verified"])
                self.assertFalse(res_conv["systems"]["wildlife"]["calibrated"])
                self.assertFalse(res_conv["systems"]["wildlife"]["training_eligible"])

                # Viewer match with verified release vs wrong release.
                v_args = viewer_parser().parse_args([
                    "match", "--rules", str(pair.rules_path), "--openings", str(pair.options_path),
                    "--seconds", "4", "--seed", "3", "--wildlife", str(rel_dir),
                ])
                v_rec = viewer_generate(v_args, pair=pair)
                self.assertTrue(v_rec["frames"])
                self.assertTrue(v_rec["frames"][0]["views"]["ref"]["wildlife"])

                v_bad = viewer_parser().parse_args([
                    "match", "--rules", str(pair.rules_path), "--openings", str(pair.options_path),
                    "--seconds", "4", "--seed", "3", "--wildlife", str(wrong_rel),
                ])
                with self.assertRaisesRegex(ValueError, "规则指纹不符"):
                    viewer_generate(v_bad, pair=pair)

                # Preflight with verified release, demo, wrong release, and empty string.
                pf_ok = preflight.preflight(RULES, BASE, wildlife=rel_dir)
                self.assertTrue(pf_ok["ok"], pf_ok)
                self.assertTrue(pf_ok["wildlife"]["verified"])
                self.assertFalse(pf_ok["wildlife"]["calibrated"])
                self.assertFalse(pf_ok["wildlife"]["training_eligible"])
                self.assertEqual(pf_ok["wildlife"]["release_sha256"], pin.release_sha256)

                pf_demo = preflight.preflight(RULES, BASE, wildlife="illustrative")
                self.assertTrue(pf_demo["ok"], pf_demo)
                self.assertFalse(pf_demo["wildlife"]["verified"])

                pf_wrong = preflight.preflight(RULES, BASE, wildlife=wrong_rel)
                self.assertFalse(pf_wrong["ok"])
                self.assertFalse(pf_wrong["wildlife"]["verified"])
                self.assertTrue(pf_wrong["errors"])

                with self.assertRaises(ValueError):
                    preflight.preflight(RULES, BASE, wildlife="")

                # Batch jobs with verified release, demo, wrong release, empty string.
                cfg = dict(limit_s=4, hz=2, interval=2)
                b_res = batch.run_batch([
                    dict(id="rel_ok", mode="match", seed=1, config=cfg, book=BASE, wildlife=str(rel_dir)),
                    dict(id="demo_ok", mode="match", seed=1, config=cfg, book=BASE, wildlife="illustrative"),
                    dict(id="rel_wrong", mode="match", seed=1, config=cfg, book=BASE, wildlife=str(wrong_rel)),
                    dict(id="rel_empty", mode="match", seed=1, config=cfg, book=BASE, wildlife=""),
                    dict(id="arena_bad", mode="arena", seed=1, config=dict(left="knight:1", right="pikeman:1"),
                         wildlife="illustrative"),
                ], rules=RULES)
                b_rows = {r["id"]: r for r in b_res["rows"]}
                self.assertEqual(b_rows["rel_ok"]["status"], "ok")
                self.assertTrue(b_rows["rel_ok"]["result"]["systems"]["wildlife"]["verified"])
                self.assertEqual(b_rows["demo_ok"]["status"], "ok")
                self.assertFalse(b_rows["demo_ok"]["result"]["systems"]["wildlife"]["verified"])
                for bad_id in ("rel_wrong", "rel_empty", "arena_bad"):
                    self.assertEqual(b_rows[bad_id]["status"], "unsupported", b_rows[bad_id])

                # converted.bind_jobs binds verified wildlife and rejects bad/unverified wildlife.
                bound = converted.bind_jobs([
                    dict(id="c1", mode="match", seed=1, config=cfg, wildlife="converted"),
                    dict(id="c2", mode="match", seed=1, config=cfg, wildlife="illustrative"),
                ], pair, arena_pair)
                self.assertNotIn("wildlife", bound[0])
                self.assertIn("release", bound[0]["book"]["systems"]["wildlife"]["provenance"])
                self.assertEqual(bound[1]["book"]["systems"]["wildlife"]["provenance"]["kind"], "illustrative")
                with self.assertRaises(ValueError):
                    converted.bind_jobs([dict(id="bad", mode="match", seed=1, config=cfg, wildlife=str(wrong_rel))],
                                        pair, arena_pair)

                # Session CLI + save/load/fork + tampered release archive + rl_training_eligibility.
                out_ok = root / "verified.session.json"
                with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                    session_cli([
                        "new", "match", str(out_ok), "--rules", str(SIM / "standard.json"),
                        "--book", str(base_book_path), "--wildlife", str(rel_dir), "--seed", "5",
                    ])
                sess = Session.load(out_ok)
                sess.control(manual=(1, 2))
                sess.step({1: [], 2: []})
                blob = sess.dumps()
                reloaded = Session.loads(blob)
                self.assertEqual(reloaded.checksum, sess.checksum)
                forked = reloaded.fork()
                sess.step({1: [], 2: []})
                forked.step({1: [], 2: []})
                self.assertEqual(forked.checksum, sess.checksum)
                self.assertTrue(forked.referee_report()["systems"]["wildlife"]["verified"])
                self.assertFalse(forked.referee_report()["systems"]["wildlife"]["training_eligible"])

                # Export learning evidence -> training_eligible stays False and verify() passes.
                ev = eligibility.export(forked.dumps(), family="public-standin-w1")
                self.assertFalse(ev["referee"]["training_eligible"])
                self.assertEqual(eligibility.verify(ev, forked.dumps(), family="public-standin-w1"), [])

                # Tamper release_sha256 in saved archive -> ReplayError on load.
                limits = Limits()
                env = session_decode(blob, limits)
                tampered = deepcopy(env["payload"])
                tampered["start"]["book"]["systems"]["wildlife"]["provenance"]["release"]["release_sha256"] = "0" * 64
                with self.assertRaises(ReplayError):
                    Session.loads(session_document(tampered, limits))

                # Tamper a species value in a verified archive -> config_sha256 mismatch -> ReplayError.
                tampered_sp = deepcopy(env["payload"])
                tampered_sp["start"]["book"]["systems"]["wildlife"]["species"]["wolf"]["hp"] = 99
                with self.assertRaises(ReplayError):
                    Session.loads(session_document(tampered_sp, limits))

                # PER host_snapshot round-trip and tamper check on verified release.
                verified_book = wildlife.opening(BASE, rel_dir, rules=RULES)
                pkg = Package(MappingSource({"ai.per": b"(defrule (true) => (do-nothing))"}), "ai.per")
                cat = Catalog(RULES)
                sm = ScriptMatch(Match(limit_s=16), {1: pkg, 2: pkg}, catalog=cat, book=verified_book, seed=3)
                sm.step()
                snap = host_snapshot.dumps(sm)
                restored_sm = host_snapshot.loads(
                    ScriptMatch(Match(limit_s=16), {1: pkg, 2: pkg}, catalog=cat, book=verified_book, seed=3),
                    snap,
                )
                sm.step()
                restored_sm.step()
                self.assertEqual(restored_sm._game.checksum, sm._game.checksum)

            # Outside standin.pinned() (empty WILDLIFE_DIGESTS), loading the verified-release archive fails closed.
            with self.assertRaises(ReplayError):
                Session.loads(blob)

    def test_forged_release_block_in_standalone_file_is_rejected(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            rel_dir, pin = standin.write_wildlife_release(root)
            forged = wildlife.load()
            forged["provenance"] = dict(
                kind="converted",
                build=str(pin.build),
                rules_sha256=RULES.fingerprint,
                release=dict(
                    schema=wildlife.RELEASE_SCHEMA,
                    build=pin.build,
                    release_sha256=pin.release_sha256,
                    wildlife_sha256=pin.wildlife_sha256,
                    wildlife_file_sha256=pin.wildlife_file_sha256,
                    coverage_sha256=pin.coverage_sha256,
                    coverage_file_sha256=pin.coverage_file_sha256,
                    summary_file_sha256=pin.summary_file_sha256,
                    dat_sha256=pin.dat_sha256,
                    source_sha256=pin.source_sha256,
                    calibrated=False,
                    training_eligible=False,
                ),
            )
            # Without pin in WILDLIFE_DIGESTS -> rejected.
            with self.assertRaisesRegex(ValueError, "未核验"):
                wildlife.opening(BASE, forged, rules=RULES)
            # Even WITH pin in WILDLIFE_DIGESTS, altered species/label causes config_sha256 mismatch -> rejected.
            with standin.pinned(wildlife_pin=pin):
                with self.assertRaisesRegex(ValueError, "摘要不符"):
                    wildlife.opening(BASE, forged, rules=RULES)

    def test_studio_cli_refuses_empty_or_unverified_wildlife_before_listening(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            standin.write(root)
            rel_dir, _ = standin.write_wildlife_release(root)
            for flag_val in ("", str(rel_dir), str(root / "missing")):
                with self.subTest(wildlife=flag_val):
                    proc = subprocess.run(
                        [sys.executable, "-B", "-m", "sim.studio", "--profiles", str(root),
                         "--wildlife", flag_val, "--no-browser", "--builtin-only"],
                        capture_output=True, text=True, check=False, timeout=30,
                    )
                    self.assertNotEqual(proc.returncode, 0)
                    self.assertNotIn("http://", proc.stdout)


class W7WeightsScalingAndPlacement(unittest.TestCase):
    def test_omitting_w7_fields_preserves_exact_baseline_digests_and_checksums(self):
        self.assertEqual(digest(DEMO_BOOK), "9a4c8dbc77c854eb9426fde02d2fea993ccc563ed6e1a49f37860691c10f8b7d")
        self.assertEqual(
            digest(DEMO_BOOK["systems"]["wildlife"]),
            "2bdade83ea2317e9965723695d62f3e724e35083e1845166bb47459a38f4c0e1",
        )
        baseline = {
            ("open", 0): "9e3dfdbf3a886a73facad3725e504bf3d0f32615a48386ad66f6187050a5e451",
            ("open", 5): "6e7fede24008a2fdee497e12b8be3e5c078a91fa7d7caacefe348417e15ddaf7",
            ("open", 17): "5a58a8a09e607a442f31c71432052c379828e5afd9241cf66f784a9188e4f5f7",
            ("coast", 0): "fc60088a5fe3f7c4eef1af1f853f5047f6c684c1a932d12c90c41a7e76e2ac22",
            ("coast", 5): "ba9ffed58aa08c95ba6c10b17705be53bdc475ef43a7d8f7a1ecfae13ef5dade",
            ("coast", 17): "2b08967f94c60df05c8911c5c792d440c146748e0b3a2e9107ba4ca1b49dc84b",
            ("islands", 0): "ea8ae8090420a4a21ab144ab0bb5905cfcbee670d11804926b431b76f27c5a51",
            ("islands", 5): "6c76801d85b2b06f497ccc66c5cfbbb82a1586f2da4b88b6861a619fbd1a5307",
            ("islands", 17): "bc542c5d9614015a836bef2b27101c506cfc9edb3347dcb6b7097420cf8de03b",
        }
        for (terrain, seed), want in baseline.items():
            with self.subTest(terrain=terrain, seed=seed):
                w, _ = setup(Match(terrain=terrain), seed=seed, rules=RULES, book=DEMO_BOOK)
                self.assertEqual(w.checksum(), want)

    def test_duplicate_species_weights_aggregate_67_33_deterministically_not_50_50(self):
        def make_book(groups):
            prof = wildlife.load()
            prof["groups"] = groups
            return wildlife.opening(BASE, prof, rules=RULES)

        # 34 sheep + 33 sheep + 33 goat MUST aggregate to 67/33, identical to [67, 33] and dict and float forms.
        dup_list = make_book([
            {"species": ["sheep", "sheep", "goat"], "weights": [34, 33, 33], "count": 4, "distance": [4, 5], "spread": 1.5},
            {"species": ["sheep", "goat", "sheep"], "weights": [34, 33, 33], "count": 2, "distance": [10, 14], "spread": 1},
        ])
        agg_list = make_book([
            {"species": ["sheep", "goat"], "weights": [67, 33], "count": 4, "distance": [4, 5], "spread": 1.5},
            {"species": ["sheep", "goat"], "weights": [67, 33], "count": 2, "distance": [10, 14], "spread": 1},
        ])
        dict_form = make_book([
            {"species": ["sheep", "goat"], "weights": {"sheep": 67, "goat": 33}, "count": 4, "distance": [4, 5], "spread": 1.5},
            {"species": ["sheep", "goat"], "weights": {"sheep": 67, "goat": 33}, "count": 2, "distance": [10, 14], "spread": 1},
        ])
        float_form = make_book([
            {"species": ["sheep", "sheep", "goat"], "weights": [0.34, 0.33, 0.33], "count": 4, "distance": [4, 5], "spread": 1.5},
            {"species": ["sheep", "goat"], "weights": [0.67, 0.33], "count": 2, "distance": [10, 14], "spread": 1},
        ])

        # Exact deterministic equivalence across all 4 representations AND consistent species across both groups!
        counts = Counter()
        for seed in range(180):
            w_dup, _ = setup(Match(), seed=seed, rules=RULES, book=dup_list)
            picked = {a.species for a in w_dup.livestock.animals.values()}
            self.assertEqual(len(picked), 1, f"both herd groups on seed {seed} should share one species")
            sp = next(iter(picked))
            counts[sp] += 1
            if seed < 12:
                for alt_name, alt_book in (("agg", agg_list), ("dict", dict_form), ("float", float_form)):
                    w_alt, _ = setup(Match(), seed=seed, rules=RULES, book=alt_book)
                    self.assertEqual(
                        w_dup.livestock.referee(w_dup),
                        w_alt.livestock.referee(w_alt),
                        f"seed {seed} mismatch vs {alt_name}",
                    )
                    self.assertEqual(w_dup.checksum(), w_alt.checksum())
                # Mirror symmetry with weighted draw.
                w_rev, _ = setup(Match(), seed=seed, rules=RULES, book=dup_list, reverse=True)
                self.assertEqual(
                    [(k, r[1], (w_dup.grid.width - r[4][0], r[4][1])) for k, r in w_dup.livestock.referee(w_dup)],
                    [(k, r[1], r[4]) for k, r in w_rev.livestock.referee(w_rev)],
                )

        # Empirical ratio over 180 seeds: expected 120.6 sheep (~67%), strictly well above 50% (90).
        self.assertGreater(counts["sheep"], 104, f"expected ~67% sheep, not 50/50: {counts}")
        self.assertLess(counts["sheep"], 140, f"expected ~67% sheep: {counts}")
        self.assertGreater(counts["goat"], 40, f"expected ~33% goat: {counts}")

        # Invalid weight forms rejected.
        for bad_group in (
            {"species": ["sheep", "goat"], "weights": [67], "count": 2, "distance": [4, 5]},
            {"species": ["sheep", "goat"], "weights": [0, 100], "count": 2, "distance": [4, 5]},
            {"species": ["sheep", "goat"], "weights": [-1, 100], "count": 2, "distance": [4, 5]},
            {"species": ["sheep", "goat"], "weights": [True, 1], "count": 2, "distance": [4, 5]},
            {"species": ["sheep", "goat"], "weights": [None, 33], "count": 2, "distance": [4, 5]},
            {"species": ["sheep", "goat"], "weights": None, "count": 2, "distance": [4, 5]},
            {"species": ["sheep", "sheep", "goat"], "weights": {"sheep": 67, "goat": 33}, "count": 2, "distance": [4, 5]},
            {"species": ["sheep", "goat"], "weights": {"sheep": 67}, "count": 2, "distance": [4, 5]},
            {"species": ["sheep", "goat"], "weights": {"sheep": 67, "goat": 33, "turkey": 1}, "count": 2, "distance": [4, 5]},
        ):
            with self.subTest(bad_group=bad_group), self.assertRaises(ValueError):
                make_book([bad_group])

    def test_provable_seat_and_map_size_scaling_refuses_unknown_or_conflicting_rules(self):
        def make_book(groups):
            prof = wildlife.load()
            prof["groups"] = groups
            return wildlife.opening(BASE, prof, rules=RULES)

        # Explicit seats & map_size predicates + provable by_seats & by_area scaling.
        book_seats = make_book([
            {
                "species": "sheep", "count": 2, "distance": [4, 6], "spread": 1.5,
                "scale": {"target": "repeats", "by_seats": {"2": 1, "3": 2}},
            },
            {
                "species": "deer", "count": 3, "distance": [10, 14], "spread": 2,
                "seats": [3, 4],
            },
        ])
        w2, _ = setup(Match(teams=(None, None)), seed=7, rules=RULES, book=book_seats)
        self.assertEqual(w2.livestock.tally["sheep/placed"], 4)   # 2 seats * 1 repeat * 2
        self.assertEqual(w2.livestock.tally.get("deer/placed", 0), 0)  # seats=[3,4] skipped for 2 seats

        w3, _ = setup(Match(teams=(1, 1, 2)), seed=7, rules=RULES, book=book_seats)
        self.assertEqual(w3.livestock.tally["sheep/placed"], 12)  # 3 seats * 2 repeats * 2
        self.assertEqual(w3.livestock.tally["deer/placed"], 9)    # 3 seats * 3

        # Uncovered seat count raises UnknownParameter (never guesses original scaling formula!).
        with self.assertRaises(wildlife.UnknownParameter):
            setup(Match(teams=(1, 1, 2, 2)), seed=7, rules=RULES, book=book_seats)

        # Provable map_size filter and by_area count scaling.
        area2 = w2.grid.width * w2.grid.height
        area3 = w3.grid.width * w3.grid.height
        self.assertNotEqual(area2, area3)
        lo_area, hi_area = min(area2, area3), max(area2, area3)
        book_area = make_book([
            {
                "species": "sheep", "count": 2, "distance": [4, 6], "spread": 2,
                "scale": {
                    "target": "count",
                    "by_area": [
                        {"min_area": 1, "max_area": lo_area, "value": 2},
                        {"min_area": lo_area + 1, "max_area": hi_area, "value": 4},
                    ],
                },
            },
            {
                "species": "boar", "count": 1, "distance": [10, 14], "spread": 0,
                "map_size": {"min_area": lo_area + 1},
            },
        ])
        wa2, _ = setup(Match(teams=(None, None)), seed=9, rules=RULES, book=book_area)
        wa3, _ = setup(Match(teams=(1, 1, 2)), seed=9, rules=RULES, book=book_area)
        self.assertEqual(wa2.livestock.tally["sheep/placed"], 4 if area2 == lo_area else 8)
        self.assertEqual(wa3.livestock.tally["sheep/placed"], 12 if area3 == hi_area else 6)
        self.assertEqual(wa2.livestock.tally.get("boar/placed", 0), 0 if area2 == lo_area else 2)
        self.assertEqual(wa3.livestock.tally.get("boar/placed", 0), 3 if area3 == hi_area else 0)

        # Uncovered map area raises UnknownParameter (never guesses).
        with self.assertRaises(wildlife.UnknownParameter):
            setup(Match(teams=(None, None), spacing=60), seed=9, rules=RULES, book=book_area)

        # Conflicting, null, overlapping, unknown, or out-of-lattice scaling/RMS directives rejected.
        bad_groups = [
            {"species": "sheep", "count": 2, "distance": [4, 5], "scale": None},
            {"species": "sheep", "count": 2, "distance": [4, 5],
             "scale": {"target": "repeats", "by_seats": {"2": 1}, "by_area": [{"min_area": 1, "max_area": 9999, "value": 1}]}},
            {"species": "sheep", "count": 2, "distance": [4, 5], "repeats": 2,
             "scale": {"target": "repeats", "by_seats": {"2": 2}}},
            {"species": "sheep", "count": 2, "distance": [4, 5], "spread": 0,
             "scale": {"target": "count", "by_seats": {"2": 2}}},  # 2 > lattice_capacity(0) = 1
            {"species": "sheep", "count": 2, "distance": [4, 5],
             "scale": {"target": "repeats", "by_area": [
                 {"min_area": 1, "max_area": 5000, "value": 1},
                 {"min_area": 5000, "max_area": 9000, "value": 2},
             ]}},
            {"species": "sheep", "count": 2, "distance": [4, 5], "set_scaling_to_map_size": True},
            {"species": "sheep", "count": 2, "distance": [4, 5], "actor_area": 1},
            {"species": "sheep", "count": 2, "distance": [4, 5], "terrain_to_place_on": "GRASS"},
            {"species": "sheep", "count": 2, "distance": [4, 5], "group_variance": 1},
            {"species": "sheep", "count": 2, "distance": [4, 5], "seats": [4, 2]},
            {"species": "sheep", "count": 2, "distance": [4, 5], "map_size": {}},
            {"species": "sheep", "count": 2, "distance": [4, 5], "map_size": {"min_width": 80, "max_width": 60}},
            {"species": "sheep", "count": 2, "distance": [4, 5], "avoid_forest_zone": None},
            {"species": "sheep", "count": 2, "distance": [4, 5], "avoid_cliff_zone": -1},
            {"species": "sheep", "count": 2, "distance": [4, 5], "min_group_separation": -0.5},
            {"species": "sheep", "count": 2, "distance": [4, 5], "min_distance_to_map_edge": None},
        ]
        for bad in bad_groups:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                make_book([bad])

    def test_placement_constraints_bounds_separation_forest_cliff_reachability_and_fairness(self):
        prof = wildlife.load()
        prof["groups"] = [
            {
                "species": ["sheep", "sheep", "goat"],
                "weights": [34, 33, 33],
                "count": 3,
                "distance": [5, 8],
                "spread": 1.5,
                "min_group_separation": 6,
                "avoid_forest_zone": 2,
                "avoid_cliff_zone": 2,
                "min_distance_to_map_edge": 5,
            },
            {
                "species": "deer",
                "count": 3,
                "distance": [10, 15],
                "spread": 2,
                "min_group_separation": 6,
                "avoid_forest_zone": 2,
                "avoid_cliff_zone": 2,
                "min_distance_to_map_edge": 5,
            },
            {
                "species": ["boar", "javelina"],
                "weights": [70, 30],
                "count": 1,
                "repeats": 2,
                "distance": [10, 15],
                "spread": 0,
                "min_group_separation": 6,
                "avoid_forest_zone": 2,
                "avoid_cliff_zone": 2,
                "min_distance_to_map_edge": 5,
            },
        ]
        book = wildlife.opening(BASE, prof, rules=RULES)

        for teams in ((None, None), (1, 1, 2), (1, 1, 2, 2)):
            for seed in (3, 17):
                with self.subTest(teams=teams, seed=seed):
                    w, _ = setup(Match(teams=teams, spacing=42), seed=seed, rules=RULES, book=book)
                    w_rev, _ = setup(Match(teams=teams, spacing=42), seed=seed, rules=RULES, book=book, reverse=True)
                    audit(w)
                    audit(w_rev)
                    self.assertEqual(w.livestock.unplaced, [])
                    self.assertEqual(w_rev.livestock.unplaced, [])

                    # Exact mirror symmetry across all W7 constraints!
                    here = w.livestock.referee(w)
                    there = w_rev.livestock.referee(w_rev)
                    self.assertEqual(
                        [(k, r[1], (w.grid.width - r[4][0], r[4][1]), r[7]) for k, r in here],
                        [(k, r[1], r[4], r[7]) for k, r in there],
                    )

                    homes = {k: next(u.pos for u in w.units.values() if u.owner == k and u.kind == "town_center")
                             for k in w.players}
                    forest_cells = set(w.grid.forest)
                    cliff_cells = {
                        (x, y)
                        for y, row in enumerate(w.grid.rows)
                        for x, ch in enumerate(row)
                        if ch == "#"
                    }
                    self.assertTrue(forest_cells, "combined.json landscape should contain real forests")
                    self.assertTrue(cliff_cells, "combined.json landscape should contain real cliffs")

                    shares = {k: Counter() for k in homes}
                    food_per_seat = Counter()
                    by_seat_species = {k: {} for k in homes}
                    for uid, (_, sp, _, _, pos, *_) in here:
                        cx, cy = floor(pos[0]), floor(pos[1])
                        # Map edge margin >= 5
                        self.assertGreaterEqual(pos[0], 5.0)
                        self.assertLessEqual(pos[0], w.grid.width - 5.0)
                        self.assertGreaterEqual(pos[1], 5.0)
                        self.assertLessEqual(pos[1], w.grid.height - 5.0)
                        # Dry land & reachable from owning seat's starting villager
                        self.assertEqual(w.grid.rows[cy][cx], ".")
                        nearest = min(homes, key=lambda k: dist(homes[k], pos))
                        self.assertIn((cx, cy), _reachable(w, nearest))
                        # Avoid forest zone 2: Chebyshev distance > 2 from every forest tile
                        for fx, fy in forest_cells:
                            self.assertGreater(max(abs(cx - fx), abs(cy - fy)), 2)
                        # Avoid cliff zone 2: Chebyshev distance > 2 from every cliff tile
                        for qx, qy in cliff_cells:
                            self.assertGreater(max(abs(cx - qx), abs(cy - qy)), 2)
                        shares[nearest][sp] += 1
                        food_per_seat[nearest] += w.nodes[uid].amount
                        by_seat_species[nearest].setdefault(sp, []).append(pos)

                    # Team & seat fairness: identical species counts and food totals per seat.
                    self.assertEqual(len({tuple(sorted(s.items())) for s in shares.values()}), 1, shares)
                    self.assertEqual(len(set(food_per_seat.values())), 1, food_per_seat)

                    # Min group separation >= 6 between distinct species groups (and across seats!).
                    all_groups = []
                    for k, sp_map in by_seat_species.items():
                        for sp, pts in sp_map.items():
                            # Boar has repeats=2 (2 single-animal groups per seat), so each boar is its own group.
                            if sp in ("boar", "javelina"):
                                for p in pts:
                                    all_groups.append([p])
                            else:
                                all_groups.append(pts)
                    for i, ga in enumerate(all_groups):
                        for gb in all_groups[i + 1:]:
                            for pa in ga:
                                for pb in gb:
                                    self.assertGreaterEqual(dist(pa, pb), 6.0 - 1e-9)

    def test_failed_group_never_adds_partial_food_and_records_unplaced_cleanly(self):
        prof = wildlife.load()
        prof["groups"] = [
            {"species": "sheep", "count": 2, "distance": [4, 5], "spread": 1.5},
            # Impossible edge margin for a standard map: fails for all seats, zero partial food!
            {"species": "deer", "count": 3, "distance": [8, 12], "spread": 2, "min_distance_to_map_edge": 80},
            # Impossible min_group_separation with repeats=2: both repeats fail cleanly and are recorded!
            {"species": "boar", "count": 1, "repeats": 2, "distance": [10, 12], "spread": 0,
             "min_group_separation": 200},
        ]
        book = wildlife.opening(BASE, prof, rules=RULES)
        w, _ = setup(Match(teams=(1, 1, 2)), seed=5, rules=RULES, book=book, trace=True)
        audit(w)
        self.assertEqual(w.livestock.unplaced, ["deer:1", "boar:2#0", "boar:2#1"])
        self.assertEqual(w.livestock.tally["sheep/placed"], 6)
        self.assertEqual(w.livestock.tally.get("deer/placed", 0), 0)
        self.assertEqual(w.livestock.tally.get("boar/placed", 0), 0)
        unplaced_events = [e for e in w.events if e["event"] == "wildlife_unplaced"]
        self.assertEqual(len(unplaced_events), 3)
        self.assertEqual(unplaced_events[0]["species"], "deer")
        self.assertEqual((unplaced_events[1]["species"], unplaced_events[1]["repeat"]), ("boar", 0))
        self.assertEqual((unplaced_events[2]["species"], unplaced_events[2]["repeat"]), ("boar", 1))

    def test_short_recording_branch_ledger_seat_visibility_and_mock_native_parity(self):
        prof = wildlife.load()
        prof["groups"] = [
            {
                "species": ["sheep", "sheep", "goat"],
                "weights": [34, 33, 33],
                "count": 4,
                "distance": [4, 5],
                "spread": 1.5,
                "avoid_forest_zone": 1,
                "avoid_cliff_zone": 1,
                "min_distance_to_map_edge": 3,
            },
            {
                "species": "deer",
                "count": 3,
                "distance": [10, 14],
                "spread": 2,
                "min_group_separation": 5,
                "avoid_forest_zone": 1,
                "avoid_cliff_zone": 1,
            },
            {
                "species": ["boar", "javelina"],
                "weights": [65, 35],
                "count": 1,
                "distance": [10, 14],
                "spread": 0,
                "min_group_separation": 5,
                "avoid_forest_zone": 1,
                "avoid_cliff_zone": 1,
            },
            {
                "species": ["wolf", "jaguar"],
                "weights": [60, 40],
                "count": 2,
                "distance": [16, 21],
                "spread": 2,
                "min_group_separation": 5,
            },
        ]
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            rel_dir, pin = standin.write_wildlife_release(root, profile=prof)
            with standin.pinned(wildlife_pin=pin):
                book = wildlife.opening(BASE, rel_dir, rules=RULES)

                # 1. Short recording + Session save/load/fork + food/resource ledger + seat visibility.
                game = Session.match(Match(limit_s=120), seed=17, rules=RULES, book=book, manual=(1, 2))
                v1 = game.observe(1)
                v2 = game.observe(2)
                # Seat visibility: each seat sees only animals within sight, never enemy side's far wildlife.
                ref_count = len(game._world.systems.wildlife.referee(game._world))
                self.assertGreater(len(v1.wildlife), 0)
                self.assertLess(len(v1.wildlife), ref_count)
                self.assertNotIn("predator", {r[2] for r in v1.wildlife})
                self.assertNotIn("predator", {r[2] for r in v2.wildlife})
                # Issue gather orders on own herd so food is collected & decayed properly.
                herd_h = next(r[0] for r in v1.wildlife if r[2] == "herd")
                villagers = [u.id for u in v1.own if u.kind == "villager"]
                game.step({1: [Order(u, "gather", herd_h) for u in villagers], 2: []}, ticks=6)
                blob = game.dumps()
                loaded = Session.loads(blob)
                branch = loaded.fork()
                for _ in range(8):
                    game.step({1: [], 2: []}, ticks=6)
                    loaded.step({1: [], 2: []}, ticks=6)
                    branch.step({1: [], 2: []}, ticks=6)
                self.assertEqual(loaded.checksum, game.checksum)
                self.assertEqual(branch.checksum, game.checksum)
                self.assertEqual(branch.observe(1), game.observe(1))
                rep = branch.referee_report()["systems"]["wildlife"]
                self.assertTrue(rep["verified"])
                self.assertFalse(rep["calibrated"])
                self.assertFalse(rep["training_eligible"])
                for name, row in rep["species"].items():
                    if "food_left" in row:
                        sp_food = branch._world.systems.wildlife.species[name].food
                        self.assertEqual(
                            row["food_left"] + row["food_collected"] + row["food_decayed"],
                            sp_food * row["placed"],
                        )
                self.assertEqual(summarize(branch._world)["reconciliation"]["errors"], [])
                # Seat frame via viewer never leaks hidden animals.
                p1 = frame(branch._world, 1)["views"]["1"]["wildlife"]
                pref = frame(branch._world)["views"]["ref"]["wildlife"]
                self.assertLess(len(p1), len(pref))

                # 2. Python vs mock-native runtime parity on both mirrors.
                fake_lib = root / "mock_native.so"
                fake_lib.write_bytes(b"mock")
                from sim import native as sim_native

                def run_pair(rev, use_mock):
                    if use_mock:
                        with _mock_native_runtime(), sim_native.use_native(fake_lib):
                            return play(Match(limit_s=30), seed=17, rules=RULES, book=book, reverse=rev)
                    return play(Match(limit_s=30), seed=17, rules=RULES, book=book, reverse=rev)

                for rev in (False, True):
                    self.assertEqual(run_pair(rev, False), run_pair(rev, True))


if __name__ == "__main__":
    unittest.main()
