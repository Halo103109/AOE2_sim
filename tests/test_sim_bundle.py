"""Offline tests for reproducible standalone sim/ bundling and verification."""
from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import warnings
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from tools import sim_bundle as sb

ROOT = Path(__file__).resolve().parents[1]


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _init_repo(repo: Path) -> str:
    _git(repo, "init", "-q")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.com")
    (repo / "sim" / "examples").mkdir(parents=True)
    (repo / "sim" / "__init__.py").write_text('"""Demo sim."""\n', encoding="utf-8")
    (repo / "sim" / "examples" / "sample.json").write_text('{"ok": true}\n', encoding="utf-8")
    (repo / "README.md").write_text("root doc\n", encoding="utf-8")
    _git(repo, "add", "sim", "README.md")
    _git(repo, "commit", "-q", "-m", "initial")
    return _git(repo, "rev-parse", "HEAD")


def _rewrite_zip(src: Path, dst: Path, mutate) -> None:
    with ZipFile(src, "r") as zin, ZipFile(dst, "w", compression=ZIP_DEFLATED) as zout:
        entries = [(info, zin.read(info)) for info in zin.infolist()]
        for info, data in mutate(entries):
            clone = ZipInfo(filename=info.filename, date_time=info.date_time)
            clone.compress_type = info.compress_type
            clone.create_system = info.create_system
            clone.external_attr = info.external_attr
            zout.writestr(clone, data)


class SimBundleRealRepoTests(unittest.TestCase):
    def test_reproducible_bytes_manifest_and_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            out1 = base / "bundle1.zip"
            out2 = base / "sub" / "bundle2.zip"
            r1 = sb.build_bundle(out1, root=ROOT)
            r2 = sb.build_bundle(out2, root=ROOT)

            b1 = out1.read_bytes()
            b2 = out2.read_bytes()
            self.assertEqual(b1, b2)
            self.assertEqual(r1["archive_sha256"], r2["archive_sha256"])
            self.assertEqual(r1["manifest_sha256"], r2["manifest_sha256"])

            checked = sb.check_bundle(out1, root=ROOT)
            self.assertEqual(checked, r1)

            with ZipFile(out1, "r") as zf:
                infos = zf.infolist()
                names = [info.filename for info in infos]
                self.assertEqual(names[0], sb.MANIFEST)
                sim_names = names[1:]
                self.assertEqual(sim_names, sorted(sim_names))
                self.assertTrue(all(name.startswith("sim/") for name in sim_names))
                for info in infos:
                    self.assertEqual(info.date_time, sb.FIXED_TIME)
                    self.assertEqual(info.external_attr, sb.FIXED_MODE)
                manifest_raw = zf.read(sb.MANIFEST).decode("utf-8")
                self.assertNotIn(str(ROOT), manifest_raw)
                self.assertNotIn(str(base), manifest_raw)
                manifest = json.loads(manifest_raw)
                self.assertEqual(set(manifest), {"format", "source", "files"})
                self.assertEqual(manifest["format"], sb.FORMAT)
                self.assertEqual(set(manifest["source"]), {"commit", "tracked_changes"})
                self.assertEqual(len(manifest["files"]), len(sim_names))
                self.assertIn("sim/__main__.py", sim_names)
                self.assertIn("sim/reference.json", sim_names)
                self.assertIn("sim/viewer/page.html", sim_names)
                self.assertIn("sim/examples/shore.json", sim_names)
                self.assertFalse(any("__pycache__" in n or "/target/" in n or ".git/" in n for n in sim_names))

    def test_refuses_overwrite_existing_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "existing.zip"
            target.write_bytes(b"keep-me")
            with self.assertRaises(FileExistsError):
                sb.build_bundle(target, root=ROOT)
            self.assertEqual(target.read_bytes(), b"keep-me")

    def test_unpacked_bundle_runs_standalone_cli_and_arena(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            archive = base / "sim.zip"
            unpack_dir = base / "unpacked"
            sb.build_bundle(archive, root=ROOT)
            with ZipFile(archive, "r") as zf:
                zf.extractall(unpack_dir)

            env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
            help_proc = subprocess.run(
                [sys.executable, "-E", "-S", "-B", "-m", "sim", "--help"],
                cwd=unpack_dir,
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(help_proc.returncode, 0, help_proc.stderr)
            self.assertIn("arena", help_proc.stdout)
            self.assertIn("match", help_proc.stdout)

            arena_proc = subprocess.run(
                [
                    sys.executable,
                    "-E",
                    "-S",
                    "-B",
                    "-m",
                    "sim",
                    "arena",
                    "--left",
                    "knight:2",
                    "--right",
                    "pikeman:3",
                    "--seconds",
                    "30",
                    "--seed",
                    "1",
                ],
                cwd=unpack_dir,
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(arena_proc.returncode, 0, arena_proc.stderr)
            payload = json.loads(arena_proc.stdout)
            self.assertEqual(payload["mode"], "arena")
            self.assertEqual(payload["status"], "win")
            self.assertEqual(payload["winners"], [2])

    def test_cli_build_check_and_overwrite_rejection(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "cli.zip"
            build_proc = subprocess.run(
                [sys.executable, "-E", "-S", "-B", "-m", "tools.sim_bundle", "--output", str(archive)],
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(build_proc.returncode, 0, build_proc.stderr)
            built = json.loads(build_proc.stdout)
            self.assertTrue(built["ok"])

            check_proc = subprocess.run(
                [sys.executable, "-E", "-S", "-B", "-m", "tools.sim_bundle", "--check", str(archive)],
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(check_proc.returncode, 0, check_proc.stderr)
            self.assertEqual(json.loads(check_proc.stdout), built)

            overwrite_proc = subprocess.run(
                [sys.executable, "-E", "-S", "-B", "-m", "tools.sim_bundle", "--output", str(archive)],
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertNotEqual(overwrite_proc.returncode, 0)
            self.assertIn("overwrite", overwrite_proc.stderr)


class SimBundleValidationAndTamperTests(unittest.TestCase):
    def test_ignores_untracked_and_outside_changes_tracks_sim_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            repo.mkdir()
            commit = _init_repo(repo)

            z_clean = base / "clean.zip"
            r_clean = sb.build_bundle(z_clean, root=repo)
            self.assertEqual(r_clean["commit"], commit)
            self.assertFalse(r_clean["tracked_changes"])

            # Untracked files, caches, target/, and edits outside sim/ must not affect bundle
            (repo / "sim" / "untracked.py").write_text("x = 1\n", encoding="utf-8")
            (repo / "sim" / "__pycache__").mkdir()
            (repo / "sim" / "__pycache__" / "a.pyc").write_bytes(b"\x00\x01\x02")
            (repo / "sim" / "target").mkdir()
            (repo / "sim" / "target" / "lib.so").write_bytes(b"\x7fELF")
            (repo / "README.md").write_text("edited outside sim\n", encoding="utf-8")

            z_clean2 = base / "clean2.zip"
            sb.build_bundle(z_clean2, root=repo)
            self.assertEqual(z_clean.read_bytes(), z_clean2.read_bytes())
            sb.check_bundle(z_clean, root=repo)

            # Tracked modification inside sim/ marks tracked_changes=True and fails old bundle check
            (repo / "sim" / "__init__.py").write_text('"""Edited."""\n', encoding="utf-8")
            with self.assertRaises(sb.BundleError):
                sb.check_bundle(z_clean, root=repo)

            z_dirty = base / "dirty.zip"
            r_dirty = sb.build_bundle(z_dirty, root=repo)
            self.assertTrue(r_dirty["tracked_changes"])
            sb.check_bundle(z_dirty, root=repo)

    def test_rejects_missing_tracked_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            repo.mkdir()
            _init_repo(repo)
            (repo / "sim" / "__init__.py").unlink()
            with self.assertRaisesRegex(sb.BundleError, "missing"):
                sb.build_bundle(base / "out.zip", root=repo)

    def test_rejects_symlink_file_and_symlink_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            repo.mkdir()
            _init_repo(repo)

            # Replace tracked file with symlink
            target = repo / "sim" / "__init__.py"
            target.unlink()
            target.symlink_to(repo / "README.md")
            with self.assertRaisesRegex(sb.BundleError, "symlink"):
                sb.build_bundle(base / "out1.zip", root=repo)

            # Tracked symlink in git index
            target.unlink()
            _git(repo, "checkout", "--", "sim/__init__.py")
            link = repo / "sim" / "link.py"
            link.symlink_to("__init__.py")
            _git(repo, "add", "sim/link.py")
            with self.assertRaisesRegex(sb.BundleError, "symlink"):
                sb.build_bundle(base / "out2.zip", root=repo)

            # Parent directory replaced by symlink escaping repo
            _git(repo, "rm", "-q", "-f", "sim/link.py")
            outside = base / "outside"
            outside.mkdir()
            (outside / "sample.json").write_text('{"ok": true}\n', encoding="utf-8")
            shutil.rmtree(repo / "sim" / "examples")
            (repo / "sim" / "examples").symlink_to(outside)
            with self.assertRaisesRegex(sb.BundleError, "symlink"):
                sb.build_bundle(base / "out3.zip", root=repo)

    def test_rejects_binary_cache_target_and_secret_tracked_files(self):
        cases = [
            ("sim/blob.bin", b"plain text\n", "disallowed"),
            ("sim/embedded_nul.py", b"a = 1\x00\n", "binary"),
            ("sim/badutf8.py", b"\xff\xfe\xfd", "binary"),
            ("sim/target/out.txt", b"build artifact\n", "forbidden"),
            ("sim/__pycache__/x.py", b"cache\n", "forbidden"),
            ("sim/.env", b"TOKEN=1\n", "forbidden"),
            ("sim/credentials.json", b"{}\n", "forbidden"),
            ("sim/leak.txt", b"-----BEGIN PRIVATE KEY-----\nabc\n", "private key"),
        ]
        for rel, payload, pattern in cases:
            with self.subTest(rel=rel):
                with tempfile.TemporaryDirectory() as tmp:
                    base = Path(tmp)
                    repo = base / "repo"
                    repo.mkdir()
                    _init_repo(repo)
                    path = repo / rel
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(payload)
                    _git(repo, "add", "-f", rel)
                    with self.assertRaisesRegex(sb.BundleError, pattern):
                        sb.build_bundle(base / "out.zip", root=repo)

    def test_validate_relpath_rejects_escapes(self):
        for bad in (
            "",
            "/sim/a.py",
            "sim/",
            "sim/../README.md",
            "../sim/a.py",
            "sim/./a.py",
            "sim\\a.py",
            "sim/a:b.py",
            "other/a.py",
            "sim/.git/config",
            "sim/native/target/a.rs",
            "sim/NUL.py",
            "sim/con.py",
            "sim/aux .py",
            "sim/Com2.py",
            "sim/LPT³.py",
            "sim/x./a.py",
            "sim/data /a.json",
        ):
            with self.subTest(path=bad):
                with self.assertRaises(sb.BundleError):
                    sb.validate_relpath(bad)

    def test_check_rejects_tamper_duplicates_symlink_and_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            repo.mkdir()
            _init_repo(repo)
            good = base / "good.zip"
            sb.build_bundle(good, root=repo)
            sb.check_bundle(good, root=repo)

            # 1. Tamper file content (same byte length -> sha256 mismatch) without updating manifest
            tampered_content = base / "tampered_content.zip"
            _rewrite_zip(
                good,
                tampered_content,
                lambda items: [
                    (info, data.replace(b"Demo", b"Xemo", 1) if info.filename == "sim/__init__.py" else data)
                    for info, data in items
                ],
            )
            with self.assertRaisesRegex(sb.BundleError, "sha256"):
                sb.check_bundle(tampered_content, root=repo)

            # 2. Tamper both file content AND manifest to match each other -> caught by local source
            tampered_both = base / "tampered_both.zip"
            fake_bytes = b'"""tampered"""\n'

            def mutate_both(items):
                out = []
                for info, data in items:
                    if info.filename == "sim/__init__.py":
                        out.append((info, fake_bytes))
                    elif info.filename == sb.MANIFEST:
                        m = json.loads(data.decode("utf-8"))
                        for row in m["files"]:
                            if row["path"] == "sim/__init__.py":
                                row["bytes"] = len(fake_bytes)
                                row["sha256"] = sha256(fake_bytes).hexdigest()
                        out.append((info, (json.dumps(m, indent=2) + "\n").encode("utf-8")))
                    else:
                        out.append((info, data))
                return out

            _rewrite_zip(good, tampered_both, mutate_both)
            with self.assertRaisesRegex(sb.BundleError, "does not match|differs"):
                sb.check_bundle(tampered_both, root=repo)

            # 3. Duplicate ZIP entry
            dup_zip = base / "dup.zip"
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                _rewrite_zip(
                    good,
                    dup_zip,
                    lambda items: items + [next(x for x in items if x[0].filename == "sim/__init__.py")],
                )
            with self.assertRaisesRegex(sb.BundleError, "duplicate"):
                sb.check_bundle(dup_zip, root=repo)

            # 4. Extra entry in ZIP
            extra_zip = base / "extra.zip"
            extra_info = ZipInfo("sim/extra.py", date_time=sb.FIXED_TIME)
            extra_info.external_attr = sb.FIXED_MODE
            _rewrite_zip(good, extra_zip, lambda items: items + [(extra_info, b"x = 1\n")])
            with self.assertRaisesRegex(sb.BundleError, "do not match manifest"):
                sb.check_bundle(extra_zip, root=repo)

            # 5. Symlink entry inside ZIP
            sym_zip = base / "sym.zip"

            def make_symlink_entry(items):
                out = []
                for info, data in items:
                    if info.filename == "sim/__init__.py":
                        info = ZipInfo(info.filename, date_time=info.date_time)
                        info.external_attr = 0o120777 << 16
                    out.append((info, data))
                return out

            _rewrite_zip(good, sym_zip, make_symlink_entry)
            with self.assertRaisesRegex(sb.BundleError, "symlink"):
                sb.check_bundle(sym_zip, root=repo)

            # 6. Path escape entry inside ZIP
            escape_zip = base / "escape.zip"
            esc_info = ZipInfo("../evil.py", date_time=sb.FIXED_TIME)
            esc_info.external_attr = sb.FIXED_MODE
            _rewrite_zip(good, escape_zip, lambda items: items + [(esc_info, b"x = 1\n")])
            with self.assertRaisesRegex(sb.BundleError, "escape|outside"):
                sb.check_bundle(escape_zip, root=repo)

            # 7. Commit drift on local repo causes check to fail
            (repo / "sim" / "extra_commit.py").write_text("y = 2\n", encoding="utf-8")
            _git(repo, "add", "sim/extra_commit.py")
            _git(repo, "commit", "-q", "-m", "second")
            with self.assertRaisesRegex(sb.BundleError, "commit mismatch"):
                sb.check_bundle(good, root=repo)


if __name__ == "__main__":
    unittest.main()
