"""Offline unit tests for tools.check_observations using self-made small text files."""
from __future__ import annotations

import csv
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

from tools import check_observations as co

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_DIR = ROOT / "docs" / "examples" / "observation-intake-minimal"

DEFAULT_CSV_HEADER = list(co.REQUIRED_CSV_COLUMNS)


def _sha256_bytes(data: bytes) -> str:
    return sha256(data).hexdigest()


def _format_csv(header: list[str], rows: list[list[str]], *, newline: str = "\n") -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator=newline)
    writer.writerow(header)
    writer.writerows(rows)
    return buf.getvalue()


def _make_bundle(
    root: Path,
    *,
    build: str = "188329",
    files: dict[str, bytes] | None = None,
    rows: list[list[str]] | None = None,
    readme: str = "# Synthetic test bundle\n",
    manifest_extra: dict[str, object] | None = None,
    file_extra: dict[str, object] | None = None,
    uppercase_sha256: bool = False,
    csv_header: list[str] | None = None,
    bom: bool = False,
    crlf: bool = False,
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    if files is None:
        files = {
            "shots/a.txt": b"synthetic ui frame 00:01:00\n",
            "replays/r.txt": b"synthetic replay tick 120\n",
            "logs/p.txt": b"synthetic per log line 5\n",
        }
    manifest_files = []
    for rel, content in sorted(files.items()):
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        digest = _sha256_bytes(content)
        manifest_files.append({
            "path": rel, "size": len(content), "sha256": digest.upper() if uppercase_sha256 else digest,
            **(file_extra or {}),
        })

    manifest: dict[str, object] = {"build": build, "files": manifest_files}
    if manifest_extra:
        manifest.update(manifest_extra)

    if rows is None:
        rows = [
            [
                "case_ui",
                "run1",
                "60",
                "村民1",
                "伐木",
                "树木=橡树",
                "携带10木",
                "原版界面",
                "shots/a.txt",
                "00:01:00",
                "测试备注",
            ],
            [
                "case_replay",
                "run1",
                "30.5",
                "骑士1",
                "移动",
                "目标=20,20",
                "直线前进",
                "录像",
                "replays/r.txt",
                "tick=120",
                "",
            ],
            [
                "case_per",
                "run1",
                "12",
                "脚本席1",
                "搜索资源",
                "木材",
                "找到最近木材",
                "PER 日志",
                "logs/p.txt",
                "L5",
                "",
            ],
        ]

    nl = "\r\n" if crlf else "\n"
    enc = "utf-8-sig" if bom else "utf-8"

    manifest_text = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
    if crlf:
        manifest_text = manifest_text.replace("\n", "\r\n")
    (root / "manifest.json").write_bytes(manifest_text.encode(enc))

    csv_text = _format_csv(csv_header or DEFAULT_CSV_HEADER, rows, newline=nl)
    (root / "observations.csv").write_bytes(csv_text.encode(enc))

    readme_text = readme.replace("\n", "\r\n") if crlf else readme
    (root / "README.md").write_bytes(readme_text.encode(enc))
    return root


def _run_cli(*args: str) -> tuple[int, dict[str, object], str]:
    proc = subprocess.run(
        [sys.executable, "-E", "-S", "-B", "-m", "tools.check_observations", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    payload = json.loads(proc.stdout)
    return proc.returncode, payload, proc.stderr


class QualifiedExampleAndCliTests(unittest.TestCase):
    def test_repo_minimal_example_passes_and_never_claims_calibration(self):
        code, payload, stderr = _run_cli(str(EXAMPLE_DIR), "--build", "188329")
        self.assertEqual(code, 0, stderr)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["status"], "INTEGRITY_OK")
        self.assertEqual(payload["scope"], "metadata_and_file_integrity_only")
        self.assertIs(payload["calibrated"], False)
        self.assertIs(payload["training_eligible"], False)
        self.assertIs(payload["compatibility_verified"], False)
        self.assertEqual(
            payload["build"],
            {"expected": "188329", "declared": "188329", "matches": True},
        )
        self.assertEqual(payload["summary"]["measured_rows"], 3)
        self.assertEqual(payload["summary"]["complete_measured_rows"], 2)
        self.assertEqual(payload["summary"]["incomplete_measured_rows"], 1)
        self.assertEqual(
            payload["summary"]["measured_by_source"],
            {"per_log": 1, "ui": 1, "replay": 1},
        )
        self.assertEqual(payload["summary"]["inference_rows"], 1)
        self.assertEqual(payload["errors"], [])

        # Extra unverified manifest fields listed by key name only, never values.
        raw_out = json.dumps(payload, ensure_ascii=False)
        self.assertNotIn("example-ai", raw_out)
        self.assertNotIn("example-map", raw_out)
        self.assertNotIn("unverified synthetic note", raw_out)
        self.assertNotIn(str(EXAMPLE_DIR), raw_out)
        self.assertEqual(
            payload["unverified_metadata"]["manifest_extra_keys"],
            ["ai", "game_version", "map", "source"],
        )
        self.assertIs(payload["unverified_metadata"]["treated_as_verified"], False)

    def test_cli_build_mismatch_exits_nonzero(self):
        code, payload, _ = _run_cli(str(EXAMPLE_DIR), "--build", "188328")
        self.assertNotEqual(code, 0)
        self.assertFalse(payload["ok"])
        self.assertIs(payload["calibrated"], False)
        self.assertIs(payload["training_eligible"], False)
        self.assertEqual(payload["build"]["matches"], False)
        self.assertIn("build_mismatch", [e["code"] for e in payload["errors"]])

    def test_cli_list_sources_and_missing_directory_arg(self):
        code, payload, _ = _run_cli("--list-sources")
        self.assertEqual(code, 0)
        self.assertIs(payload["calibrated"], False)
        self.assertIs(payload["training_eligible"], False)
        self.assertEqual(set(payload["sources"]), {"per_log", "ui", "replay", "inference"})
        self.assertIs(payload["sources"]["inference"]["measured"], False)
        for measured_key in ("per_log", "ui", "replay"):
            self.assertIs(payload["sources"][measured_key]["measured"], True)

        code2, payload2, _ = _run_cli()
        self.assertNotEqual(code2, 0)
        self.assertFalse(payload2["ok"])
        self.assertIs(payload2["calibrated"], False)
        self.assertIs(payload2["training_eligible"], False)


class EncodingSourcesAndPartialObservationTests(unittest.TestCase):
    def test_utf8_bom_and_crlf_and_uppercase_sha256_accepted(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Match the uppercase digest produced by PowerShell Get-FileHash.
            bundle = _make_bundle(Path(tmp) / "bom_bundle", bom=True, crlf=True, uppercase_sha256=True)
            raw = (bundle / "manifest.json").read_bytes()
            self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
            self.assertIn(b"\r\n", raw)
            for item in json.loads(raw)["files"]:
                self.assertEqual(item["sha256"], item["sha256"].upper())

            report = co.check_observations(bundle, expected_build="188329")
            self.assertTrue(report["ok"], report["errors"])
            self.assertIs(report["calibrated"], False)
            self.assertIs(report["training_eligible"], False)
            self.assertEqual(report["summary"]["measured_rows"], 3)
            self.assertEqual(report["summary"]["complete_measured_rows"], 3)

    def test_all_source_aliases_and_strict_separation_from_inference(self):
        with tempfile.TemporaryDirectory() as tmp:
            files = {
                "logs/a.txt": b"log-a\n",
                "shots/b.txt": b"ui-b\n",
                "replays/c.txt": b"rec-c\n",
            }
            rows = [
                ["c1", "r1", "1", "a", "act", "in", "obs1", "PER 日志", "logs/a.txt", "L1", ""],
                ["c1", "r1", "2", "a", "act", "in", "obs2", "per_log", "logs/a.txt", "第2行", ""],
                ["c1", "r1", "3", "a", "act", "in", "obs3", "原版日志", "logs/a.txt", "line 3", ""],
                ["c2", "r1", "4", "a", "act", "in", "obs4", "原版界面", "shots/b.txt", "00:00:04", ""],
                ["c2", "r1", "5", "a", "act", "in", "obs5", "人工界面", "shots/b.txt", "frame=15", ""],
                ["c2", "r1", "6", "a", "act", "in", "obs6", "ui", "shots/b.txt", "第18帧", ""],
                ["c3", "r1", "7", "a", "act", "in", "obs7", "录像", "replays/c.txt", "00:07", ""],
                ["c3", "r1", "8", "a", "act", "in", "obs8", "replay", "replays/c.txt", "00:08-00:10", ""],
                ["c3", "r1", "9", "a", "act", "in", "obs9", "原版录像", "replays/c.txt", "第20拍", ""],
                ["c4", "r1", "10", "a", "act", "in", "obs10", "推断", "unknown", "unknown", ""],
                ["c4", "r1", "11", "a", "act", "in", "obs11", "inference", "logs/a.txt", "2026-12-26T08:00:00Z", ""],
            ]
            bundle = _make_bundle(Path(tmp) / "sources", files=files, rows=rows)
            report = co.check_observations(bundle, expected_build="188329")
            self.assertTrue(report["ok"], report["errors"])
            self.assertEqual(report["summary"]["measured_rows"], 9)
            self.assertEqual(
                report["summary"]["measured_by_source"],
                {"per_log": 3, "ui": 3, "replay": 3},
            )
            self.assertEqual(report["summary"]["inference_rows"], 2)
            self.assertEqual(report["summary"]["unknown_source_rows"], 0)
            self.assertEqual(report["gaps"]["cases_without_measured_evidence"], ["c4"])
            self.assertEqual(len(report["gaps"]["inference_rows_without_evidence"]), 1)

    def test_partial_observation_unknown_is_missing_and_unreferenced_file_is_gap(self):
        with tempfile.TemporaryDirectory() as tmp:
            files = {
                "shots/used.txt": b"used-shot\n",
                "shots/unused.txt": b"unused-shot\n",
            }
            rows = [
                [
                    "partial_case",
                    "run1",
                    "unknown",
                    "villager",
                    "gather",
                    "unknown",
                    "unknown",
                    "原版界面",
                    "shots/used.txt",
                    "12.5s",
                    "partial record",
                ]
            ]
            bundle = _make_bundle(Path(tmp) / "partial", files=files, rows=rows, readme="   \n")
            report = co.check_observations(bundle, expected_build=None)
            self.assertTrue(report["ok"], report["errors"])
            self.assertIs(report["calibrated"], False)
            self.assertIs(report["training_eligible"], False)
            self.assertEqual(report["summary"]["measured_rows"], 1)
            self.assertEqual(report["summary"]["complete_measured_rows"], 0)
            self.assertEqual(report["summary"]["incomplete_measured_rows"], 1)
            self.assertTrue(report["gaps"]["expected_build_not_specified"])
            self.assertTrue(report["gaps"]["readme_empty"])
            self.assertEqual(report["gaps"]["unreferenced_manifest_files"], ["shots/unused.txt"])
            self.assertEqual(
                report["gaps"]["missing_value_fields"],
                {"game_time_s": 1, "inputs": 1, "observed": 1},
            )
            self.assertTrue(report["gaps"]["has_gaps"])

    def test_private_fields_and_host_path_never_leaked_in_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            secret_dir_name = "PRIVATE_USER_MACHINE_XYZ"
            bundle = _make_bundle(
                Path(tmp) / secret_dir_name,
                manifest_extra={
                    "game_version": "PRIVATE_GAME_VER_SECRET",
                    "source": "PRIVATE_SOURCE_SECRET",
                    "ai": "PRIVATE_AI_BOT_SECRET",
                    "map": "PRIVATE_MAP_SECRET",
                },
                file_extra={"private_caption": "PRIVATE_FILE_CAPTION_SECRET"},
                csv_header=DEFAULT_CSV_HEADER + ["private_col"],
                rows=[
                    [
                        "case1",
                        "run1",
                        "10",
                        "villager",
                        "gather",
                        "PRIVATE_INPUTS_TOKEN",
                        "PRIVATE_OBSERVED_TOKEN",
                        "原版界面",
                        "shots/a.txt",
                        "00:00:10",
                        "PRIVATE_NOTES_TOKEN",
                        "PRIVATE_EXTRA_CELL_TOKEN",
                    ]
                ],
            )
            code, payload, stderr = _run_cli(str(bundle), "--build", "188329")
            self.assertEqual(code, 0, stderr)
            dumped = json.dumps(payload, ensure_ascii=False) + stderr
            for secret in (
                secret_dir_name,
                str(bundle),
                "PRIVATE_GAME_VER_SECRET",
                "PRIVATE_SOURCE_SECRET",
                "PRIVATE_AI_BOT_SECRET",
                "PRIVATE_MAP_SECRET",
                "PRIVATE_FILE_CAPTION_SECRET",
                "PRIVATE_INPUTS_TOKEN",
                "PRIVATE_OBSERVED_TOKEN",
                "PRIVATE_NOTES_TOKEN",
                "PRIVATE_EXTRA_CELL_TOKEN",
            ):
                self.assertNotIn(secret, dumped)
            self.assertEqual(
                payload["unverified_metadata"]["manifest_file_entry_extra_keys"],
                ["private_caption"],
            )
            self.assertEqual(payload["unverified_metadata"]["csv_extra_columns"], ["private_col"])

    def test_inference_only_partial_bundle_passes_with_zero_measured(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = _make_bundle(
                Path(tmp) / "inference_only",
                files={},
                rows=[
                    [
                        "hyp_case_1",
                        "run0",
                        "unknown",
                        "archer",
                        "attack_delay",
                        "source_code_reading",
                        "estimated_delay",
                        "推断",
                        "unknown",
                        "unknown",
                        "not measured yet",
                    ]
                ],
            )
            report = co.check_observations(bundle, expected_build="188329")
            self.assertTrue(report["ok"], report["errors"])
            self.assertIs(report["calibrated"], False)
            self.assertIs(report["training_eligible"], False)
            self.assertEqual(report["summary"]["measured_rows"], 0)
            self.assertEqual(report["summary"]["inference_rows"], 1)
            self.assertEqual(report["gaps"]["cases_without_measured_evidence"], ["hyp_case_1"])
            self.assertEqual(len(report["gaps"]["inference_rows_without_evidence"]), 1)


class RejectionAndSecurityTests(unittest.TestCase):
    def _assert_rejected(self, bundle: Path, expected_code: str, *, build: str | None = "188329"):
        report = co.check_observations(bundle, expected_build=build)
        self.assertFalse(report["ok"], f"expected failure {expected_code}, got ok")
        self.assertIs(report["calibrated"], False)
        self.assertIs(report["training_eligible"], False)
        self.assertIs(report["compatibility_verified"], False)
        codes = [e["code"] for e in report["errors"]]
        self.assertIn(expected_code, codes, f"expected {expected_code} in {codes}")
        return report

    def test_unknown_and_unsupported_sources_never_measured_and_rejected(self):
        for bad_source, expected_code, stat_key in (
            ("unknown", "unknown_source", "unknown_source_rows"),
            ("未知", "unknown_source", "unknown_source_rows"),
            ("wiki", "unsupported_source", "invalid_source_rows"),
            ("", "missing_source", "invalid_source_rows"),
        ):
            with tempfile.TemporaryDirectory() as tmp:
                bundle = _make_bundle(
                    Path(tmp) / "bad_src",
                    rows=[
                        [
                            "c1",
                            "r1",
                            "10",
                            "villager",
                            "gather",
                            "wood",
                            "10",
                            bad_source,
                            "shots/a.txt",
                            "00:00:10",
                            "",
                        ]
                    ],
                )
                report = self._assert_rejected(bundle, expected_code)
                self.assertEqual(report["summary"]["measured_rows"], 0)
                self.assertEqual(report["summary"][stat_key], 1)

    def test_missing_evidence_path_or_time_or_bad_time_rejected(self):
        cases = [
            ("unknown", "00:00:10", "missing_evidence_path"),
            ("", "00:00:10", "missing_evidence_path"),
            ("shots/a.txt", "unknown", "missing_evidence_time"),
            ("shots/a.txt", "", "missing_evidence_time"),
            ("shots/a.txt", "later", "invalid_evidence_time"),
            ("shots/a.txt", "-5s", "invalid_evidence_time"),
            ("shots/a.txt", "00:99:99", "invalid_evidence_time"),
            ("shots/a.txt", "L0", "invalid_evidence_time"),
            ("shots/a.txt", "L20-L10", "invalid_evidence_time"),
            ("shots/a.txt", "N/A", "invalid_evidence_time"),
            ("shots/not_in_manifest.txt", "00:00:10", "unlisted_evidence_path"),
            ("README.md", "00:00:10", "metadata_used_as_evidence"),
            ("manifest.json", "00:00:10", "metadata_used_as_evidence"),
            ("observations.csv", "00:00:10", "metadata_used_as_evidence"),
        ]
        for ev_path, ev_time, expected_code in cases:
            with tempfile.TemporaryDirectory() as tmp:
                bundle = _make_bundle(
                    Path(tmp) / "bad_ev",
                    rows=[
                        [
                            "c1",
                            "r1",
                            "10",
                            "villager",
                            "gather",
                            "wood",
                            "10",
                            "原版界面",
                            ev_path,
                            ev_time,
                            "",
                        ]
                    ],
                )
                self._assert_rejected(bundle, expected_code)

    def test_absolute_and_parent_paths_rejected_without_echoing_raw_path(self):
        bad_paths = [
            ("/etc/passwd", "absolute_path"),
            ("C:/Users/secret/shot.png", "absolute_path"),
            (r"C:\Users\secret\shot.png", "absolute_path"),
            (r"\\server\share\shot.png", "absolute_path"),
            ("../escape.txt", "parent_path"),
            ("shots/../../escape.txt", "parent_path"),
            (r"shots\..\escape.txt", "parent_path"),
            (r"shots\a.txt", "invalid_path"),
            ("./shots/a.txt", "invalid_path"),
            ("shots//a.txt", "invalid_path"),
            ("shots/con.txt", "invalid_path"),
        ]
        for bad_path, expected_code in bad_paths:
            with tempfile.TemporaryDirectory() as tmp:
                # 1) In manifest.json
                bundle_m = _make_bundle(Path(tmp) / "m")
                mpath = bundle_m / "manifest.json"
                mdata = json.loads(mpath.read_text(encoding="utf-8"))
                mdata["files"].append(
                    {"path": bad_path, "size": 1, "sha256": "0" * 64}
                )
                mpath.write_text(json.dumps(mdata), encoding="utf-8")
                report_m = self._assert_rejected(bundle_m, expected_code)
                self.assertNotIn(bad_path, json.dumps(report_m, ensure_ascii=False))

                # 2) In observations.csv
                bundle_c = _make_bundle(
                    Path(tmp) / "c",
                    rows=[
                        [
                            "c1",
                            "r1",
                            "10",
                            "v",
                            "act",
                            "in",
                            "obs",
                            "原版界面",
                            bad_path,
                            "00:00:10",
                            "",
                        ]
                    ],
                )
                report_c = self._assert_rejected(bundle_c, expected_code)
                self.assertNotIn(bad_path, json.dumps(report_c, ensure_ascii=False))

    def test_file_mismatches_and_unlisted_disk_file_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Size & SHA mismatch (modified evidence file after manifest creation)
            b1 = _make_bundle(Path(tmp) / "tampered_size")
            (b1 / "shots/a.txt").write_bytes(b"tampered longer content\n")
            r1 = self._assert_rejected(b1, "size_mismatch")
            self.assertIn("sha256_mismatch", [e["code"] for e in r1["errors"]])

            # Same size, different bytes (SHA mismatch only)
            b2 = _make_bundle(Path(tmp) / "tampered_hash")
            orig = (b2 / "shots/a.txt").read_bytes()
            (b2 / "shots/a.txt").write_bytes(b"X" * len(orig))
            self._assert_rejected(b2, "sha256_mismatch")

            # Missing enumerated file on disk
            b3 = _make_bundle(Path(tmp) / "missing_file")
            (b3 / "shots/a.txt").unlink()
            self._assert_rejected(b3, "missing_manifest_file")

            # Extra unmanifested file on disk
            b4 = _make_bundle(Path(tmp) / "extra_disk_file")
            (b4 / "shots/unlisted.txt").write_bytes(b"sneaky\n")
            self._assert_rejected(b4, "unlisted_disk_file")

            # Bool size and invalid sha256 format
            b5 = _make_bundle(Path(tmp) / "bad_types")
            mdata = json.loads((b5 / "manifest.json").read_text(encoding="utf-8"))
            mdata["files"][0]["size"] = True
            mdata["files"][0]["sha256"] = "not-a-sha"
            (b5 / "manifest.json").write_text(json.dumps(mdata), encoding="utf-8")
            r5 = self._assert_rejected(b5, "invalid_file_size")
            self.assertIn("invalid_file_sha256", [e["code"] for e in r5["errors"]])

    def test_duplicate_evidence_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 1) Duplicate path in manifest.json
            b1 = _make_bundle(Path(tmp) / "dup_path")
            mdata = json.loads((b1 / "manifest.json").read_text(encoding="utf-8"))
            mdata["files"].append(dict(mdata["files"][0]))
            (b1 / "manifest.json").write_text(json.dumps(mdata), encoding="utf-8")
            self._assert_rejected(b1, "duplicate_manifest_path")

            # 2) Case-colliding path in manifest.json
            b2 = _make_bundle(Path(tmp) / "case_dup")
            mdata2 = json.loads((b2 / "manifest.json").read_text(encoding="utf-8"))
            other = dict(mdata2["files"][0])
            other["path"] = other["path"].upper()
            other["sha256"] = "f" * 64
            mdata2["files"].append(other)
            (b2 / "manifest.json").write_text(json.dumps(mdata2), encoding="utf-8")
            self._assert_rejected(b2, "duplicate_manifest_path")

            # 3) Duplicate evidence content (same bytes / sha256 under two paths)
            b3 = _make_bundle(
                Path(tmp) / "dup_content",
                files={
                    "shots/a.txt": b"identical evidence bytes\n",
                    "shots/b.txt": b"identical evidence bytes\n",
                },
                rows=[
                    ["c1", "r1", "10", "v", "act", "in", "obs", "原版界面", "shots/a.txt", "00:00:10", ""]
                ],
            )
            self._assert_rejected(b3, "duplicate_evidence_sha256")

            # 4) Duplicate observation row in CSV
            dup_row = [
                "c1",
                "r1",
                "10",
                "v",
                "act",
                "in",
                "obs",
                "原版界面",
                "shots/a.txt",
                "00:00:10",
                "note 1",
            ]
            b4 = _make_bundle(Path(tmp) / "dup_row", rows=[dup_row, dup_row])
            self._assert_rejected(b4, "duplicate_observation_row")

    def test_metadata_aliases_cannot_supply_evidence_without_an_attachment(self):
        for name, original, error in (
            ("readme.md", "README.md", "metadata_used_as_evidence"),
            ("README.md.", "README.md", "invalid_path"),
            ("README.md ", "README.md", "invalid_path"),
            ("OBSERVATIONS.CSV", "observations.csv", "metadata_used_as_evidence"),
            ("observations.csv", "observations.csv", "metadata_used_as_evidence"),
        ):
            with self.subTest(alias=name), tempfile.TemporaryDirectory() as tmp:
                row = ["case", "run", "1", "a", "b", "c", "d", "ui", name, "1s", ""]
                readme = "Description only"
                text = readme if original == "README.md" else _format_csv(DEFAULT_CSV_HEADER, [row])
                data = text.encode("utf-8")
                entry = {"path": name, "size": len(data), "sha256": _sha256_bytes(data)}
                bundle = _make_bundle(Path(tmp), files={}, rows=[row], readme=readme,
                                      manifest_extra={"files": [entry]})
                self.assertEqual((bundle / original).read_bytes(), data)
                report = self._assert_rejected(bundle, error)
                self.assertEqual(report["summary"]["measured_rows"], 0)
                self.assertEqual(report["index"]["cases"][0]["evidence_files"], [])

    def test_attachment_name_must_match_the_directory_entry(self):
        for path in ("Shots/a.txt", "shots./a.txt", "shots /a.txt", "shots/a.txt "):
            with self.subTest(path=path), tempfile.TemporaryDirectory() as tmp:
                row = ["case", "run", "1", "a", "b", "c", "d", "ui", path, "1s", ""]
                bundle = _make_bundle(Path(tmp), files={"shots/a.txt": b"sample"}, rows=[row],
                                      file_extra={"path": path})
                error = "missing_manifest_file" if path == "Shots/a.txt" else "invalid_path"
                report = self._assert_rejected(bundle, error)
                self.assertEqual(report["summary"]["complete_measured_rows"], 0)

    def test_hard_links_to_metadata_and_external_files_are_not_independent(self):
        for kind in ("metadata", "outside"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as tmp:
                row = ["case", "run", "1", "a", "b", "c", "d", "ui", "proof.txt", "1s", ""]
                bundle = _make_bundle(Path(tmp) / "bundle", files={"proof.txt": b"sample"}, rows=[row],
                                      readme="sample")
                source = bundle / "README.md" if kind == "metadata" else Path(tmp) / "external.txt"
                if kind == "outside":
                    source.write_bytes(b"sample")
                attachment = bundle / "proof.txt"
                attachment.unlink()
                os.link(source, attachment)
                self.assertTrue(os.path.samefile(source, attachment))
                report = self._assert_rejected(bundle, "hardlink_rejected")
                self.assertEqual(report["summary"]["verified_manifest_files"], 0)
                self.assertEqual(report["summary"]["measured_rows"], 0)
                self.assertEqual(source.read_bytes(), b"sample")

    def test_directory_redirects_are_rejected_before_scanning(self):
        # A Windows junction is a directory reparse point but not a symlink.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            real = _make_bundle(base / "real")
            checked = _make_bundle(base / "checked")
            outside = base / "outside"
            outside.mkdir()
            (outside / "private-sibling-name.txt").write_bytes(b"outside")
            for link, target, inspected in (
                (base / "root-alias", real, base / "root-alias"),
                (checked / "directory-alias", outside, checked),
            ):
                if os.name == "nt":
                    import _winapi
                    _winapi.CreateJunction(str(target), str(link))
                else:
                    os.symlink(target, link, target_is_directory=True)
                try:
                    report = self._assert_rejected(inspected, "symlink_rejected")
                    self.assertNotIn("private-sibling-name.txt", json.dumps(report))
                finally:
                    if os.name == "nt":
                        link.rmdir()
                    else:
                        link.unlink()

    def test_bad_rows_and_empty_or_unverified_files_do_not_count_as_measurements(self):
        for data, time, error in (
            (b"", "1s", "empty_evidence"),
            (b"sample", "1s", "sha256_mismatch"),
            (b"sample", "unknown", "missing_evidence_time"),
        ):
            with self.subTest(error=error), tempfile.TemporaryDirectory() as tmp:
                row = ["case", "run", "1", "a", "b", "c", "d", "ui", "a.txt", time, ""]
                bundle = _make_bundle(Path(tmp), files={"a.txt": data}, rows=[row])
                if error == "sha256_mismatch":
                    (bundle / "a.txt").write_bytes(b"broken")
                report = self._assert_rejected(bundle, error)
                self.assertEqual(report["summary"]["measured_rows"], 0)
                self.assertEqual(report["summary"]["complete_measured_rows"], 0)
                self.assertEqual(report["gaps"]["cases_without_measured_evidence"], ["case"])
                self.assertEqual(report["index"]["files"][0]["referenced_measured_rows"], 0)

    def test_unclosed_quote_cannot_swallow_an_unknown_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = _make_bundle(Path(tmp), files={"a.txt": b"sample"})
            body = (",".join(DEFAULT_CSV_HEADER) + "\n"
                    'c1,r1,1,a,b,c,d,ui,a.txt,1s,"unfinished\n'
                    'c2,r2,2,a,b,c,d,unknown,a.txt,2s,should-not-disappear\n')
            (bundle / "observations.csv").write_text(body, encoding="utf-8")
            report = self._assert_rejected(bundle, "malformed_csv")
            self.assertEqual(report["summary"]["measured_rows"], 0)

    def test_cli_keeps_unicode_identifiers_and_rejects_absolute_identifiers(self):
        with tempfile.TemporaryDirectory() as tmp:
            label = "用例-\U0001f433"
            row = [label, "run", "1", "a", "b", "c", "d", "ui", "a.txt", "1s", ""]
            bundle = _make_bundle(Path(tmp), files={"a.txt": b"sample\r\n"}, rows=[row], crlf=True)
            code, report, stderr = _run_cli(str(bundle), "--build", "188329")
            self.assertEqual(code, 0, stderr)
            self.assertEqual(report["index"]["cases"][0]["case_id"], label)
            for idx, absolute in enumerate((str(bundle), "C:/local/observations")):
                row[0] = absolute
                bad = _make_bundle(Path(tmp) / str(idx), files={"a.txt": b"sample\r\n"}, rows=[row])
                report = self._assert_rejected(bad, "missing_required_field")
                self.assertNotIn(absolute, json.dumps(report).replace("\\\\", "\\"))

    def test_oversized_line_number_is_a_structured_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            row = ["case", "run", "1", "a", "b", "c", "d", "per_log", "a.txt", "L" + "1" * 5000, ""]
            bundle = _make_bundle(Path(tmp), files={"a.txt": b"sample"}, rows=[row])
            code, report, stderr = _run_cli(str(bundle), "--build", "188329")
            self.assertEqual((code, stderr), (1, ""))
            self.assertIn("invalid_evidence_time", [e["code"] for e in report["errors"]])
            self.assertEqual(report["summary"]["measured_rows"], 0)

    def test_symlinks_rejected_everywhere(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            outside = base / "outside.txt"
            outside.write_bytes(b"secret outside content\n")

            # Probe whether symlinks are permitted in this environment.
            probe = base / "probe_link"
            try:
                os.symlink(outside, probe)
                probe.unlink()
            except OSError:
                self.skipTest("symbolic links not supported in this environment")

            # 1) Target directory itself is a symlink
            real_bundle = _make_bundle(base / "real_bundle")
            link_bundle = base / "link_bundle"
            os.symlink(real_bundle, link_bundle)
            self._assert_rejected(link_bundle, "symlink_rejected")

            # 2) Evidence file is a symlink
            b_ev = _make_bundle(base / "ev_link")
            (b_ev / "shots/a.txt").unlink()
            os.symlink(outside, b_ev / "shots/a.txt")
            self._assert_rejected(b_ev, "symlink_rejected")

            # 3) Subdirectory is a symlink
            b_sub = _make_bundle(base / "sub_link")
            outside_dir = base / "outside_dir"
            outside_dir.mkdir()
            (outside_dir / "a.txt").write_bytes((b_sub / "shots/a.txt").read_bytes())
            (b_sub / "shots/a.txt").unlink()
            (b_sub / "shots").rmdir()
            os.symlink(outside_dir, b_sub / "shots")
            self._assert_rejected(b_sub, "symlink_rejected")

            # 4) Metadata file (README.md) is a symlink
            b_meta = _make_bundle(base / "meta_link")
            (b_meta / "README.md").unlink()
            os.symlink(outside, b_meta / "README.md")
            self._assert_rejected(b_meta, "symlink_rejected")

            # 5) Dangling extra symlink inside directory
            b_dangle = _make_bundle(base / "dangle_link")
            os.symlink(base / "does_not_exist", b_dangle / "dangling")
            self._assert_rejected(b_dangle, "symlink_rejected")

    def test_bad_json_csv_encoding_and_missing_metadata_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)

            # Missing directory
            self._assert_rejected(base / "missing", "directory_not_found")

            # File instead of directory
            f = base / "not_a_dir.txt"
            f.write_text("hi", encoding="utf-8")
            self._assert_rejected(f, "not_a_directory")

            # Missing README.md, manifest.json, observations.csv
            for filename, expected_code in (
                ("README.md", "missing_readme"),
                ("manifest.json", "missing_manifest"),
                ("observations.csv", "missing_observations_csv"),
            ):
                b = _make_bundle(base / f"miss_{filename}")
                (b / filename).unlink()
                self._assert_rejected(b, expected_code)

            # Duplicate keys in manifest.json
            b_dupkey = _make_bundle(base / "dupkey")
            (b_dupkey / "manifest.json").write_text(
                '{"build":"111","build":"188329","files":[]}\n', encoding="utf-8"
            )
            self._assert_rejected(b_dupkey, "invalid_manifest_json")

            # NaN in manifest.json
            b_nan = _make_bundle(base / "nan_json")
            (b_nan / "manifest.json").write_text(
                '{"build":"188329","extra":NaN,"files":[]}\n', encoding="utf-8"
            )
            self._assert_rejected(b_nan, "invalid_manifest_json")

            # Invalid UTF-8 in observations.csv
            b_utf8 = _make_bundle(base / "bad_utf8")
            (b_utf8 / "observations.csv").write_bytes(b"\xff\xfeinvalid")
            self._assert_rejected(b_utf8, "invalid_utf8")

            # Missing required CSV columns
            b_cols = _make_bundle(
                base / "missing_cols",
                csv_header=DEFAULT_CSV_HEADER[:-2],
                rows=[["c1", "r1", "1", "a", "b", "c", "d", "原版界面", "shots/a.txt"]],
            )
            self._assert_rejected(b_cols, "missing_csv_columns")

            # Empty CSV (0 data rows)
            b_empty = _make_bundle(base / "empty_rows", rows=[])
            self._assert_rejected(b_empty, "no_observation_rows")

            # Negative / non-numeric game_time_s
            for bad_t in ("-1", "abc", "NaN", "inf"):
                b_gt = _make_bundle(
                    base / f"bad_gt_{bad_t}",
                    rows=[
                        ["c1", "r1", bad_t, "a", "b", "c", "d", "原版界面", "shots/a.txt", "00:00:10", ""]
                    ],
                )
                self._assert_rejected(b_gt, "invalid_game_time_s")

            # manifest.json listing itself, non-string build, empty --build
            b_self = _make_bundle(base / "self_ref")
            mself = json.loads((b_self / "manifest.json").read_text(encoding="utf-8"))
            mself["files"].append({"path": "manifest.json", "size": 10, "sha256": "a" * 64})
            (b_self / "manifest.json").write_text(json.dumps(mself), encoding="utf-8")
            self._assert_rejected(b_self, "manifest_self_reference")

            b_int_build = _make_bundle(base / "int_build")
            mint = json.loads((b_int_build / "manifest.json").read_text(encoding="utf-8"))
            mint["build"] = 188329
            (b_int_build / "manifest.json").write_text(json.dumps(mint), encoding="utf-8")
            self._assert_rejected(b_int_build, "invalid_manifest_build")

            self._assert_rejected(_make_bundle(base / "empty_cli_build"), "invalid_expected_build", build="")

            # Duplicate CSV header columns, ragged row, unknown case_id, NUL byte in CSV
            b_dupcol = _make_bundle(
                base / "dupcol",
                csv_header=DEFAULT_CSV_HEADER + ["case_id"],
                rows=[["c1", "r1", "1", "a", "b", "c", "d", "原版界面", "shots/a.txt", "00:00:01", "", "c1"]],
            )
            self._assert_rejected(b_dupcol, "duplicate_csv_columns")

            b_ragged = _make_bundle(base / "ragged")
            with open(b_ragged / "observations.csv", "a", encoding="utf-8") as fh:
                fh.write("only,two\n")
            self._assert_rejected(b_ragged, "malformed_csv_row")

            b_unk_id = _make_bundle(
                base / "unk_id",
                rows=[["unknown", "r1", "1", "a", "b", "c", "d", "原版界面", "shots/a.txt", "00:00:01", ""]],
            )
            self._assert_rejected(b_unk_id, "missing_required_field")

            b_nul = _make_bundle(base / "nul_csv")
            (b_nul / "observations.csv").write_bytes(
                (b_nul / "observations.csv").read_bytes() + b"\x00"
            )
            self._assert_rejected(b_nul, "nul_byte_in_text")

            # Inference citing an unlisted path or missing evidence_time when path is provided
            b_inf_unlisted = _make_bundle(
                base / "inf_unlisted",
                rows=[["c1", "r1", "1", "a", "b", "c", "d", "推断", "shots/missing.txt", "00:00:01", ""]],
            )
            self._assert_rejected(b_inf_unlisted, "unlisted_evidence_path")

            b_inf_notime = _make_bundle(
                base / "inf_notime",
                rows=[["c1", "r1", "1", "a", "b", "c", "d", "推断", "shots/a.txt", "unknown", ""]],
            )
            self._assert_rejected(b_inf_notime, "missing_evidence_time")


class StreamingAndReadOnlyTests(unittest.TestCase):
    def test_streaming_sha256_across_multiple_chunks_and_read_only_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 160 KiB synthetic text file (> default 64 KiB chunk size)
            large_text = ("synthetic log line 0123456789abcdef\n" * 4600).encode("utf-8")
            self.assertGreater(len(large_text), co.CHUNK_SIZE * 2)

            bundle = _make_bundle(
                Path(tmp) / "streaming",
                files={"logs/big.txt": large_text},
                rows=[
                    [
                        "stream_case",
                        "run1",
                        "120",
                        "actor",
                        "log_check",
                        "size=large",
                        "matched",
                        "PER 日志",
                        "logs/big.txt",
                        "L100",
                        "",
                    ]
                ],
            )

            before = {
                str(p.relative_to(bundle)): (p.stat().st_size, p.stat().st_mtime_ns)
                for p in sorted(bundle.rglob("*"))
                if p.is_file()
            }

            # Verify both with default chunk size and a tiny 17-byte chunk size.
            r_default = co.check_observations(bundle, expected_build="188329")
            r_small = co.check_observations(bundle, expected_build="188329", chunk_size=17)
            self.assertTrue(r_default["ok"], r_default["errors"])
            self.assertEqual(r_default, r_small)
            self.assertEqual(
                r_default["index"]["files"][0]["sha256"],
                _sha256_bytes(large_text),
            )

            # On POSIX, verify checker works on a chmod 0o555 read-only directory.
            if os.name == "posix" and os.geteuid() != 0:
                sub = bundle / "logs"
                try:
                    os.chmod(sub, stat.S_IRUSR | stat.S_IXUSR | stat.S_IRGRP | stat.S_IXGRP)
                    os.chmod(bundle, stat.S_IRUSR | stat.S_IXUSR | stat.S_IRGRP | stat.S_IXGRP)
                    code, payload, stderr = _run_cli(str(bundle), "--build", "188329")
                    self.assertEqual(code, 0, stderr)
                    self.assertTrue(payload["ok"])
                finally:
                    os.chmod(bundle, 0o755)
                    os.chmod(sub, 0o755)

            after = {
                str(p.relative_to(bundle)): (p.stat().st_size, p.stat().st_mtime_ns)
                for p in sorted(bundle.rglob("*"))
                if p.is_file()
            }
            self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
