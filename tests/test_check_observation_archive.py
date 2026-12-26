"""Self-authored exchange packets. No real images, game files, scripts or identifiers."""
from __future__ import annotations

import csv
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import stat
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from tools import check_observation_archive as archive
from tools import check_observations as strict


def encode(obj):
    return json.dumps(obj).encode("utf-8-sig")


def digest(blob):
    return sha256(blob).hexdigest()


def packet(items, method=zipfile.ZIP_DEFLATED):
    sink = io.BytesIO()
    with zipfile.ZipFile(sink, "w", compression=method) as output:
        for name, content in items:
            output.writestr(name, content)
    return sink.getvalue()


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "private-sample"
        self.root.mkdir()
        self.header = list(strict.REQUIRED_CSV_COLUMNS)
        self.index = [
            {"tag": "alpha", "utc": "2020-03-01T01:02:03.120Z", "width": 10, "height": 20},
            {"tag": "beta", "utc": "2020-03-01T01:02:04Z", "rect_xyxy": [[0, 1, 5, 10]]},
        ]
        self.rows = [
            ["sample", "one", "10", "widget", "turn", "click", "blue", "DE UI",
             "pictures.zip!/alpha.jpg", "2020-03-01T01:02:03.12Z", ""],
            ["sample", "one", "unknown", "widget", "turn", "click", "red", "DE UI",
             "pictures.zip!/beta.jpg", "2020-03-01T01:02:04Z", "private-note"],
        ]
        self.images = {"alpha.jpg": b"not a photograph", "beta.jpg": b"dummy picture"}
        self.scripts = {"left.ai": b"", "right.ai": b"", "left.per": b"sample A", "right.per": b"sample B"}
        self.provenance = {"game_build": 17, "detail": "private-detail"}
        self.manifest = self.root / "manifest.json"
        self.write()

    def write(self, *, pictures=None, mutate=None, method=zipfile.ZIP_DEFLATED):
        text = io.StringIO(newline="")
        csv.writer(text).writerows([self.header, *self.rows])
        files = {
            "README.md": b"self-authored test",
            "observations.csv": text.getvalue().encode("utf-8-sig"),
            "00-provenance.json": encode(self.provenance),
        }
        if pictures is None:
            pictures = {**self.images, "index.json": encode(self.index)}
        for name, items in (("pictures.zip", pictures), ("text.zip", self.scripts)):
            raw = packet(items.items(), method)
            files[name] = mutate(raw) if mutate and name == "pictures.zip" else raw
            files.update({name + "!/" + k: v for k, v in items.items()})
        for name, data in files.items():
            if "!/" not in name:
                (self.root / name).write_bytes(data)
        self.doc = {
            "format": "DE calibration evidence v1",
            "versions": {"game_build": 17},
            "observations": len(self.rows),
            "files": [{"path": key, "bytes": len(value), "sha256": digest(value)}
                      for key, value in files.items()],
        }
        self.save()

    def save(self):
        self.manifest.write_bytes(encode(self.doc))

    def record(self, name):
        return next(item for item in self.doc["files"] if item["path"] == name)

    def check(self, *, error=None, **options):
        result = archive.check_observation_archive(self.root, **options)
        self.assertEqual(result.get("error"), error, result)
        self.assertEqual(result["status"], "FAILED" if error else "ARCHIVE_INTEGRITY_ONLY")
        self.assertIs(result["references_verified"], not error)
        self.assertEqual(result["game_semantics"], "unknown")
        self.assertEqual(result["strict_intake"], "not_run")
        for key in ("calibrated", "training_eligible", "compatibility_verified"):
            self.assertIs(result[key], False)
        self.assertNotIn("private", json.dumps(result))
        return result

    def test_matched_files_are_never_training_or_strict_intake(self):
        def inventory():
            return {p.name: (p.stat().st_mtime_ns, digest(p.read_bytes())) for p in self.root.iterdir()}

        before = inventory()
        with patch.object(zipfile.ZipFile, "extract", side_effect=AssertionError), \
                patch.object(zipfile.ZipFile, "extractall", side_effect=AssertionError):
            result = self.check(expected_build="17", manifest_sha256=digest(self.manifest.read_bytes()))
        self.assertTrue(result["archive_integrity"])
        self.assertTrue(result["manifest_pin_verified"])
        self.assertTrue(result["build_verified_against_argument"])
        self.assertEqual(result["counts"], dict(top_files=5, archives=2, members=7, indexed_images=2,
                                               script_pairs=2, references=2, cases=1, runs=1, unknown_game_times=1))
        self.assertEqual(strict.check_observations(self.root, expected_build="17")["status"], "FAILED")
        self.assertEqual(inventory(), before)

    def test_single_image_index_and_stored_data(self):
        self.index = self.index[0]
        self.rows.pop()
        self.images.pop("beta.jpg")
        self.write(method=zipfile.ZIP_STORED)
        self.assertEqual(self.check()["counts"]["references"], 1)

    def test_streaming_does_not_buffer_large_images(self):
        self.images["alpha.jpg"] = b"q" * (10 * archive.CHUNK)
        self.write()
        with patch.object(archive, "MAX_META", 8192), patch.object(archive, "CHUNK", 127):
            self.check()

    def test_build_pin_format_and_versions(self):
        self.check(error="build_mismatch", expected_build="19")
        self.check(error="manifest_pin_mismatch", manifest_sha256="3" * 64)
        self.doc["versions"]["game_build"] = False
        self.save()
        self.check(error="invalid_build")
        self.doc["versions"]["game_build"] = 18
        self.save()
        self.check(error="provenance_mismatch")
        self.doc["format"] = "generic"
        self.save()
        self.check(error="invalid_manifest")

    def test_bad_metadata_and_nonfinite_values(self):
        for blob, error in ((b'{"a":1,"a":2}', "duplicate_json_key"),
                            (b'{"a":1e9999}', "invalid_json_number"),
                            (b'[NaN]', "invalid_json_number"), (b'\0', "invalid_text"),
                            (b'\xff', "invalid_metadata"), (b'{', "invalid_metadata")):
            self.manifest.write_bytes(blob)
            self.check(error=error)

    def test_unsafe_paths_do_not_resolve(self):
        for value in ("../file", "/file", "c:/file", "\\\\server\\file", ".hidden", "a..b",
                      "nul.png", "x:stream", "d./x", "p.zip!/../a", "x.zip!/sub/a",
                      "x.zip!/a.zip!/b", "x.zip!/", "a.jpg ", "q\0.jpg", "a.zip!/COM1.jpg"):
            with self.subTest(value=value), patch.object(archive, "_json", return_value=self.doc):
                self.doc["files"][0]["path"] = value
                self.check(error="unsafe_name")
        self.doc["files"][0]["path"] = "manifest.json"
        self.save()
        self.check(error="unsupported_file")

    def test_duplicate_casefolded_paths_and_nonempty_content(self):
        for value in ("README.md", "readme.md", "Pictures.zip!/ALPHA.jpg"):
            self.doc["files"].append(dict(self.doc["files"][0], path=value))
            self.save()
            self.check(error="duplicate_name")
            self.doc["files"].pop()
        self.images["alpha.jpg"] = self.images["beta.jpg"]
        self.write()
        self.check(error="duplicate_content")

    def test_only_paired_empty_script_stubs(self):
        self.scripts["left.ai"] = b"not empty"
        self.write()
        self.check(error="nonempty_ai")
        del self.scripts["left.ai"]
        self.write()
        self.check(error="unpaired_scripts")

    def test_missing_and_extra_top_level_files(self):
        extra = self.root / "unlisted.png"
        extra.write_bytes(b"extra")
        self.check(error="file_set_mismatch")
        extra.unlink()
        (self.root / "pictures.zip").unlink()
        self.check(error="file_set_mismatch")

    def test_reject_hard_links(self):
        try:
            os.link(self.manifest, self.root / "extra.json")
        except OSError:
            self.skipTest("Hard links unavailable")
        self.check(error="unsafe_file")

    def test_reparse_point_rejected_before_read(self):
        with patch.object(archive.safety, "_redirected", return_value=True), \
                patch.object(archive, "_open", side_effect=AssertionError):
            self.check(error="unsafe_directory")

    def test_reject_symlinks(self):
        try:
            (self.root / "link.md").symlink_to(self.root / "README.md")
        except OSError:
            self.skipTest("Symbolic links unavailable")
        self.check(error="unsafe_file")

    def test_invalid_sizes_and_digests(self):
        record = self.record("pictures.zip!/alpha.jpg")
        original = dict(record)
        for key, value, error in (("bytes", True, "invalid_size"), ("bytes", -1, "invalid_size"),
                                  ("bytes", 17 * archive.MIB, "invalid_size"),
                                  ("bytes", 5, "member_mismatch"), ("sha256", "x", "invalid_hash"),
                                  ("sha256", "2" * 64, "hash_mismatch")):
            record.update(original)
            record[key] = value
            self.save()
            self.check(error=error)
        record.update(original)
        self.record("pictures.zip")["sha256"] = "1" * 64
        self.save()
        self.check(error="hash_mismatch")
        self.record("README.md")["bytes"] += 1
        self.save()
        self.check(error="size_mismatch")

    def test_bounded_metadata_file_and_zip_counts(self):
        for name, limit, code in (("MAX_META", 42, "metadata_limit"), ("MAX_RECORDS", 4, "invalid_records"),
                                  ("MAX_TOP", 2, "too_many_files"), ("MAX_MEMBERS", 2, "zip_limit")):
            with patch.object(archive, name, limit):
                self.check(error=code)

    def test_zip_member_set_and_unlisted_member(self):
        self.doc["files"].remove(self.record("pictures.zip!/alpha.jpg"))
        self.save()
        self.check(error="invalid_zip_directory")
        self.write()
        self.record("pictures.zip!/beta.jpg")["path"] = "pictures.zip!/other.jpg"
        self.save()
        self.check(error="member_mismatch")

    def test_zip_duplicate_member_even_when_manifest_is_distinct(self):
        def duplicate(_):
            items = [("alpha.jpg", b"first"), ("ALPHA.jpg", b"other"), ("index.json", b"[]")]
            return packet([(k, self.images.get(k, v)) for k, v in items])

        self.write(mutate=duplicate)
        self.check(error="duplicate_member")

    def test_zip_link_and_encryption_cannot_be_masqueraded(self):
        def change(raw, offset, data):
            content = bytearray(raw)
            pos = content.index(b"PK\x01\x02") + offset
            content[pos:pos + len(data)] = data
            return bytes(content)

        for where, payload in ((38, struct.pack("<L", (stat.S_IFLNK | 0o777) << 16)), (8, b"\x01\x00"),
                               (38, struct.pack("<L", 0x400))):
            self.write(mutate=lambda raw: change(raw, where, payload))
            self.check(error="unsupported_member")

    def test_zip_local_header_and_central_directory_boundaries(self):
        self.write(mutate=lambda raw: raw + b"suffix")
        self.check(error="invalid_zip_directory")
        self.write(mutate=lambda raw: raw.replace(b"alpha.jpg", b"ALPHA.jpg", 1))
        self.check(error="zip_header_mismatch")
        self.write(mutate=lambda raw: b"prefix" + raw)
        self.check(error="invalid_zip_directory")
        self.write(mutate=lambda raw: raw.replace(b"not a photograph", b"NOT a photograph", 1),
                   method=zipfile.ZIP_STORED)
        self.check(error="crc_mismatch")

    def test_zip_cannot_truncate_output_to_forged_size(self):
        def forged(raw):
            data = bytearray(raw)
            central = data.index(b"PK\x01\x02")
            for offset in (22, central + 24):
                struct.pack_into("<L", data, offset, 1)
            return bytes(data)

        self.write(mutate=forged)
        self.record("pictures.zip!/alpha.jpg").update(bytes=1, sha256=digest(b"n"))
        self.save()
        self.check(error="size_mismatch")

    def test_missing_index_or_malformed_index(self):
        self.write(pictures=self.images)
        self.check(error="missing_index")
        self.write(pictures={**self.images, "index.json": b'{"tag":"one","tag":"two"}'})
        self.check(error="duplicate_json_key")
        self.index[1]["rect_xyxy"] = [[5, 3, 1, 2]]
        self.write()
        self.check(error="invalid_index")
        self.index.pop()
        self.write()
        self.check(error="index_count_mismatch")

    def test_index_needs_matching_tags_and_increasing_utc(self):
        for key, new, code in (("tag", "alpha", "index_tag_mismatch"), ("tag", "../a", "invalid_tag"),
                               ("utc", "2020-02-31T00:00:00Z", "invalid_utc"),
                               ("utc", "2020-03-01T01:02:04.0000001Z", "invalid_utc"),
                               ("utc", "2020-03-01T01:02:03Z", "index_time_order")):
            old = self.index[1][key]
            self.index[1][key] = new
            self.write()
            self.check(error=code)
            self.index[1][key] = old

    def test_failed_references_are_separate_from_valid_archive(self):
        for column, value, code in ((8, "text.zip!/left.ai", "invalid_reference"),
                                    (8, "pictures.zip!/alpha.jpg", "invalid_reference"),
                                    (8, "pictures.zip!/missing.jpg", "invalid_reference"),
                                    (8, "pictures.zip!/index.json", "invalid_reference"),
                                    (9, "2020-03-01T01:02:04.001Z", "reference_time_mismatch"),
                                    (9, "2020-03-01T01:02:04", "invalid_utc"),
                                    (7, "guess", "invalid_source"), (0, "unknown", "invalid_ids"),
                                    (2, "-1", "invalid_game_time"), (2, "10", "game_time_order")):
            old = self.rows[1][column]
            self.rows[1][column] = value
            self.write()
            self.assertTrue(self.check(error=code)["archive_integrity"])
            self.rows[1][column] = old

    def test_csv_counts_columns_and_order(self):
        self.doc["observations"] += 1
        self.save()
        self.check(error="observation_count_mismatch")
        self.rows.reverse()
        self.write()
        self.check(error="observation_time_order")
        self.header[-1] = self.header[0]
        self.write()
        self.check(error="invalid_columns")

    def test_cli_does_not_disclose_inputs(self):
        for extra, expected in (([], 0), (["--unknown", "private-value"], 1),
                                (["--build", "private-value"], 1)):
            cmd = [sys.executable, "-B", "-E", "-S", "-m", "tools.check_observation_archive",
                   str(self.root), *extra]
            completed = subprocess.run(cmd, cwd=Path(__file__).resolve().parents[1],
                                       capture_output=True, text=True, timeout=15)
            self.assertEqual(completed.returncode, expected)
            self.assertNotIn("private", completed.stdout)
            self.assertEqual(completed.stderr, "")
            self.assertFalse(json.loads(completed.stdout)["training_eligible"])


if __name__ == "__main__":
    unittest.main()
