"""Build and verify a reproducible standalone ZIP bundle of tracked sim/ files."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
FORMAT = "sim.bundle.v1"
MANIFEST = "sim-bundle.json"
PREFIX = "sim"
FIXED_TIME = (1980, 1, 1, 0, 0, 0)
FIXED_MODE = 0o100644 << 16
COMPRESS_LEVEL = 9

ALLOWED_SUFFIXES = frozenset(
    {".py", ".json", ".md", ".txt", ".html", ".css", ".js", ".mjs", ".svg", ".rs", ".toml"}
)
ALLOWED_NAMES = frozenset({".gitignore"})
FORBIDDEN_SEGMENTS = frozenset(
    {
        ".git",
        "target",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".cache",
        ".venv",
        "node_modules",
    }
)
FORBIDDEN_NAMES = frozenset(
    {
        ".env",
        ".netrc",
        ".npmrc",
        ".pypirc",
        "id_rsa",
        "id_ed25519",
        "id_ecdsa",
        "id_dsa",
        "credential.json",
        "credentials.json",
        "secret.json",
        "secrets.json",
    }
)
PRIVATE_KEY_RE = re.compile(rb"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")
HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
ALLOWED_CTRL = frozenset((9, 10, 12, 13))
# ZIPs may be created on Linux and extracted on Windows. Device aliases
# remain reserved with extensions, including the superscript port digits.
DEVICE = re.compile(r"(?:con|aux|nul|prn|conin\$|conout\$|(?:com|lpt)[1-9¹²³])", re.I)


class BundleError(ValueError):
    """Raised when bundle inputs, manifest, or archive checks fail."""


@dataclass(frozen=True)
class FileEntry:
    path: str
    data: bytes
    sha256: str
    size: int

    def record(self) -> dict[str, object]:
        return {"path": self.path, "sha256": self.sha256, "bytes": self.size}


@dataclass(frozen=True)
class SourceSnapshot:
    commit: str
    tracked_changes: bool
    files: tuple[FileEntry, ...]

    def manifest_dict(self) -> dict[str, object]:
        return {
            "format": FORMAT,
            "source": {
                "commit": self.commit,
                "tracked_changes": self.tracked_changes,
            },
            "files": [entry.record() for entry in self.files],
        }

    def manifest_bytes(self) -> bytes:
        text = json.dumps(self.manifest_dict(), ensure_ascii=False, indent=2, allow_nan=False)
        return (text + "\n").encode("utf-8")


def _run_git(root: Path, *args: str) -> bytes:
    proc = subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", errors="replace").strip() or f"exit {proc.returncode}"
        raise BundleError(f"git {' '.join(args)} failed: {detail}")
    return proc.stdout


def _decode_path(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise BundleError(f"non-UTF-8 path in git index: {raw!r}") from exc


def validate_relpath(rel: str) -> tuple[str, ...]:
    """Validate that rel is a safe, non-escaping, allowed POSIX path under sim/."""
    if not rel or "\x00" in rel or "\\" in rel:
        raise BundleError(f"unsafe path: {rel!r}")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in rel):
        raise BundleError(f"control character in path: {rel!r}")
    if rel.startswith("/") or rel.endswith("/"):
        raise BundleError(f"path must be relative file path: {rel!r}")
    parts = tuple(rel.split("/"))
    if any(part in ("", ".", "..") or ":" in part for part in parts):
        raise BundleError(f"path escape or invalid segment: {rel!r}")
    if len(parts) < 2 or parts[0] != PREFIX:
        raise BundleError(f"path outside {PREFIX}/: {rel!r}")
    if PurePosixPath(*parts).as_posix() != rel:
        raise BundleError(f"non-canonical path: {rel!r}")

    lower_parts = [part.lower() for part in parts]
    for seg in lower_parts:
        if (seg.endswith((" ", ".")) or DEVICE.fullmatch(seg.split(".", 1)[0].rstrip())
                or any(c in seg for c in '<>"|?*')):
            raise BundleError(f"non-portable name: {rel}")
        if seg in FORBIDDEN_SEGMENTS:
            raise BundleError(f"forbidden path segment {seg!r}: {rel}")

    name = parts[-1]
    lower_name = name.lower()
    if lower_name in FORBIDDEN_NAMES or lower_name.startswith(".env."):
        raise BundleError(f"forbidden secret/config file: {rel}")

    suffix = PurePosixPath(lower_name).suffix
    if lower_name not in ALLOWED_NAMES and suffix not in ALLOWED_SUFFIXES:
        raise BundleError(f"disallowed or binary file type: {rel}")
    return parts


def validate_text_bytes(rel: str, data: bytes) -> None:
    """Reject unexpected binary payloads, invalid UTF-8, and embedded private keys."""
    if b"\x00" in data:
        raise BundleError(f"unexpected binary NUL byte in {rel}")
    try:
        data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise BundleError(f"unexpected non-UTF-8 binary content in {rel}") from exc
    if any(byte < 32 and byte not in ALLOWED_CTRL for byte in data):
        raise BundleError(f"unexpected binary control byte in {rel}")
    if PRIVATE_KEY_RE.search(data):
        raise BundleError(f"private key material detected in {rel}")


def _read_regular_file(root_resolved: Path, rel: str, parts: tuple[str, ...]) -> bytes:
    cur = root_resolved
    for index, part in enumerate(parts):
        cur = cur / part
        try:
            st = os.lstat(cur)
        except FileNotFoundError as exc:
            raise BundleError(f"tracked file missing on disk: {rel}") from exc
        if stat.S_ISLNK(st.st_mode):
            raise BundleError(f"symlink not allowed: {rel}")
        is_last = index == len(parts) - 1
        if is_last:
            if not stat.S_ISREG(st.st_mode):
                raise BundleError(f"tracked entry is not a regular file: {rel}")
        elif not stat.S_ISDIR(st.st_mode):
            raise BundleError(f"invalid parent directory for {rel}")
    resolved = cur.resolve()
    sim_root = root_resolved / PREFIX
    if not resolved.is_relative_to(sim_root):
        raise BundleError(f"resolved path escapes {PREFIX}/: {rel}")
    return cur.read_bytes()


def collect_source(root: Path = ROOT) -> SourceSnapshot:
    """Collect and validate all git-tracked files under sim/."""
    root_resolved = Path(root).resolve()
    toplevel = Path(_run_git(root_resolved, "rev-parse", "--show-toplevel").decode("utf-8").strip())
    if toplevel.resolve() != root_resolved:
        raise BundleError(f"root is not a git repository top-level: {root_resolved}")

    commit = _run_git(root_resolved, "rev-parse", "--verify", "HEAD").decode("utf-8").strip()
    if not HEX40_RE.fullmatch(commit):
        raise BundleError(f"invalid HEAD commit: {commit!r}")

    raw_paths = _run_git(root_resolved, "ls-files", "-z", "--", PREFIX)
    listed = [_decode_path(item) for item in raw_paths.split(b"\x00") if item]
    if not listed:
        raise BundleError(f"no tracked files found under {PREFIX}/")
    if len(listed) != len(set(listed)):
        raise BundleError("duplicate entries returned by git ls-files")
    if len(listed) != len({p.lower() for p in listed}):
        raise BundleError("case-colliding paths in git ls-files")

    raw_stage = _run_git(root_resolved, "ls-files", "-s", "-z", "--", PREFIX)
    staged_paths: list[str] = []
    for item in raw_stage.split(b"\x00"):
        if not item:
            continue
        meta_raw, sep, path_raw = item.partition(b"\t")
        if not sep:
            raise BundleError("malformed git ls-files -s output")
        meta = meta_raw.decode("ascii", errors="strict").split(" ")
        if len(meta) != 3:
            raise BundleError("malformed git index metadata")
        mode, _oid, stage = meta
        rel = _decode_path(path_raw)
        if stage != "0":
            raise BundleError(f"unmerged git index entry not allowed: {rel}")
        if mode == "120000":
            raise BundleError(f"tracked symlink not allowed: {rel}")
        if mode not in ("100644", "100755"):
            raise BundleError(f"unsupported git index mode {mode} for {rel}")
        staged_paths.append(rel)
    if sorted(staged_paths) != sorted(listed):
        raise BundleError("git ls-files and index stage listing mismatch")

    status = _run_git(
        root_resolved, "status", "--porcelain=v1", "-z", "--untracked-files=no", "--", PREFIX
    )
    tracked_changes = bool(status)

    entries: list[FileEntry] = []
    for rel in sorted(listed):
        parts = validate_relpath(rel)
        data = _read_regular_file(root_resolved, rel, parts)
        validate_text_bytes(rel, data)
        entries.append(
            FileEntry(
                path=rel,
                data=data,
                sha256=sha256(data).hexdigest(),
                size=len(data),
            )
        )
    return SourceSnapshot(commit=commit, tracked_changes=tracked_changes, files=tuple(entries))


def _zip_info(arcname: str) -> ZipInfo:
    info = ZipInfo(filename=arcname, date_time=FIXED_TIME)
    info.compress_type = ZIP_DEFLATED
    info.create_system = 3
    info.create_version = 20
    info.extract_version = 20
    info.internal_attr = 0
    info.external_attr = FIXED_MODE
    info.extra = b""
    info.comment = b""
    return info


def build_bundle(output: Path, root: Path = ROOT) -> dict[str, object]:
    """Create a new reproducible ZIP bundle at output; never overwrite an existing file."""
    target = Path(output)
    if target.exists() or target.is_symlink():
        raise FileExistsError(f"refusing to overwrite existing output: {target.name}")

    snapshot = collect_source(root)
    manifest_bytes = snapshot.manifest_bytes()

    target.parent.mkdir(parents=True, exist_ok=True)
    created = False
    try:
        with target.open("xb") as handle:
            created = True
            with ZipFile(handle, "w", compression=ZIP_DEFLATED, compresslevel=COMPRESS_LEVEL) as zf:
                zf.comment = b""
                zf.writestr(
                    _zip_info(MANIFEST),
                    manifest_bytes,
                    compress_type=ZIP_DEFLATED,
                    compresslevel=COMPRESS_LEVEL,
                )
                for entry in snapshot.files:
                    zf.writestr(
                        _zip_info(entry.path),
                        entry.data,
                        compress_type=ZIP_DEFLATED,
                        compresslevel=COMPRESS_LEVEL,
                    )
    except Exception:
        if created:
            target.unlink(missing_ok=True)
        raise

    archive_bytes = target.read_bytes()
    return {
        "ok": True,
        "format": FORMAT,
        "commit": snapshot.commit,
        "tracked_changes": snapshot.tracked_changes,
        "files": len(snapshot.files),
        "total_bytes": sum(entry.size for entry in snapshot.files),
        "manifest_sha256": sha256(manifest_bytes).hexdigest(),
        "archive_sha256": sha256(archive_bytes).hexdigest(),
    }


def _loads_no_dups(raw: bytes) -> object:
    def hook(pairs: list[tuple[str, object]]) -> dict[str, object]:
        obj: dict[str, object] = {}
        for key, value in pairs:
            if key in obj:
                raise BundleError(f"duplicate JSON key in manifest: {key!r}")
            obj[key] = value
        return obj

    try:
        text = raw.decode("utf-8")
        return json.loads(text, object_pairs_hook=hook)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BundleError(f"invalid manifest JSON: {exc}") from exc


def _parse_manifest(raw: bytes) -> tuple[str, bool, list[dict[str, object]]]:
    data = _loads_no_dups(raw)
    if not isinstance(data, dict) or set(data) != {"format", "source", "files"}:
        raise BundleError("manifest top-level schema mismatch")
    if data["format"] != FORMAT:
        raise BundleError(f"unsupported manifest format: {data['format']!r}")

    source = data["source"]
    if not isinstance(source, dict) or set(source) != {"commit", "tracked_changes"}:
        raise BundleError("manifest source schema mismatch")
    commit = source["commit"]
    tracked_changes = source["tracked_changes"]
    if not isinstance(commit, str) or not HEX40_RE.fullmatch(commit):
        raise BundleError(f"invalid manifest commit: {commit!r}")
    if type(tracked_changes) is not bool:
        raise BundleError("manifest tracked_changes must be boolean")

    files = data["files"]
    if not isinstance(files, list) or not files:
        raise BundleError("manifest files must be a non-empty list")

    parsed: list[dict[str, object]] = []
    paths: list[str] = []
    for item in files:
        if not isinstance(item, dict) or set(item) != {"path", "sha256", "bytes"}:
            raise BundleError("manifest file entry schema mismatch")
        rel = item["path"]
        digest = item["sha256"]
        size = item["bytes"]
        if not isinstance(rel, str):
            raise BundleError("manifest file path must be string")
        validate_relpath(rel)
        if not isinstance(digest, str) or not HEX64_RE.fullmatch(digest):
            raise BundleError(f"invalid manifest sha256 for {rel}")
        if type(size) is not int or size < 0:
            raise BundleError(f"invalid manifest bytes for {rel}")
        paths.append(rel)
        parsed.append({"path": rel, "sha256": digest, "bytes": size})

    if paths != sorted(paths):
        raise BundleError("manifest files are not in sorted order")
    if len(paths) != len(set(paths)) or len(paths) != len({p.lower() for p in paths}):
        raise BundleError("duplicate or case-colliding paths in manifest")
    return commit, tracked_changes, parsed


def _check_zip_info(info: ZipInfo) -> None:
    name = info.filename
    if info.is_dir() or name.endswith("/"):
        raise BundleError(f"directory entry not allowed in bundle: {name!r}")
    unix_mode = info.external_attr >> 16
    if unix_mode:
        if stat.S_ISLNK(unix_mode):
            raise BundleError(f"symlink entry not allowed in bundle: {name!r}")
        if stat.S_IFMT(unix_mode) and not stat.S_ISREG(unix_mode):
            raise BundleError(f"non-regular entry not allowed in bundle: {name!r}")
    if name != MANIFEST:
        validate_relpath(name)


def check_bundle(archive: Path, root: Path = ROOT) -> dict[str, object]:
    """Verify archive integrity, manifest consistency, and exact match with local tracked sim/."""
    target = Path(archive)
    if not target.is_file():
        raise BundleError("bundle archive does not exist or is not a regular file")

    try:
        zf_ctx = ZipFile(target, "r")
    except BadZipFile as exc:
        raise BundleError(f"invalid ZIP archive: {exc}") from exc

    with zf_ctx as zf:
        bad_member = zf.testzip()
        if bad_member is not None:
            raise BundleError(f"corrupt ZIP member: {bad_member}")

        infos = zf.infolist()
        if not infos:
            raise BundleError("empty ZIP archive")

        seen: dict[str, ZipInfo] = {}
        seen_lower: set[str] = set()
        for info in infos:
            name = info.filename
            if name in seen or name.lower() in seen_lower:
                raise BundleError(f"duplicate or colliding ZIP entry: {name!r}")
            _check_zip_info(info)
            seen[name] = info
            seen_lower.add(name.lower())

        if MANIFEST not in seen:
            raise BundleError(f"missing manifest {MANIFEST}")

        manifest_raw = zf.read(seen[MANIFEST])
        commit, tracked_changes, manifest_files = _parse_manifest(manifest_raw)

        zip_sim_paths = sorted(name for name in seen if name != MANIFEST)
        manifest_paths = [str(row["path"]) for row in manifest_files]
        if zip_sim_paths != manifest_paths:
            missing = sorted(set(manifest_paths) - set(zip_sim_paths))
            extra = sorted(set(zip_sim_paths) - set(manifest_paths))
            raise BundleError(
                f"archive entries do not match manifest (missing={missing[:3]}, extra={extra[:3]})"
            )

        actual_payloads: dict[str, bytes] = {}
        for row in manifest_files:
            rel = str(row["path"])
            info = seen[rel]
            data = zf.read(info)
            validate_text_bytes(rel, data)
            if len(data) != row["bytes"] or info.file_size != row["bytes"]:
                raise BundleError(f"byte length mismatch for {rel}")
            if sha256(data).hexdigest() != row["sha256"]:
                raise BundleError(f"sha256 mismatch for {rel}")
            actual_payloads[rel] = data

    local = collect_source(root)
    if commit != local.commit:
        raise BundleError(f"commit mismatch: bundle={commit} local={local.commit}")
    if tracked_changes != local.tracked_changes:
        raise BundleError(
            f"tracked_changes mismatch: bundle={tracked_changes} local={local.tracked_changes}"
        )

    local_records = [entry.record() for entry in local.files]
    if manifest_files != local_records:
        raise BundleError("bundle manifest does not match current tracked sim/ source")
    for entry in local.files:
        if actual_payloads.get(entry.path) != entry.data:
            raise BundleError(f"archive content differs from local source: {entry.path}")

    return {
        "ok": True,
        "format": FORMAT,
        "commit": commit,
        "tracked_changes": tracked_changes,
        "files": len(manifest_files),
        "total_bytes": sum(entry.size for entry in local.files),
        "manifest_sha256": sha256(manifest_raw).hexdigest(),
        "archive_sha256": sha256(target.read_bytes()).hexdigest(),
    }


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(prog="python -m tools.sim_bundle", description=__doc__)
    mode = cli.add_mutually_exclusive_group(required=True)
    mode.add_argument("--output", type=Path, help="write a new reproducible ZIP bundle")
    mode.add_argument("--check", type=Path, help="verify an existing ZIP bundle against manifest and source")
    cli.add_argument("--root", type=Path, default=ROOT, help="git repository root (default: repo root)")
    return cli


def main(argv: list[str] | None = None) -> int:
    cli = parser()
    args = cli.parse_args(argv)
    try:
        result = (
            build_bundle(args.output, root=args.root)
            if args.output is not None
            else check_bundle(args.check, root=args.root)
        )
    except (BundleError, FileExistsError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
