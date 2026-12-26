"""Read-only pre-intake integrity check and traceable index for local game observations.

Verifies a local observation directory containing UTF-8 (BOM-compatible)
``manifest.json``, ``observations.csv``, ``README.md``, and enumerated evidence
files. Streaming SHA-256 and byte-size verification runs strictly offline and
read-only: attachments are never executed, the network is never accessed, and
the target directory is never modified.

A passing check proves metadata and file integrity only. It NEVER certifies
simulator calibration, compatibility, or RL training eligibility:
``calibrated`` and ``training_eligible`` are always ``false``.
See docs/observation-intake.md.
"""
from __future__ import annotations

import argparse
from collections import Counter
import csv
from datetime import datetime
from hashlib import sha256
import io
import json
import math
import os
from pathlib import Path
import re
import stat
from typing import Any

SCHEMA = "tools.check_observations.v1"
SCOPE = "metadata_and_file_integrity_only"
CHUNK_SIZE = 65536
MAX_METADATA_BYTES = 16 * 1024 * 1024

METADATA_FILES = ("manifest.json", "observations.csv", "README.md")
METADATA_FILE_SET = frozenset(METADATA_FILES)
_METADATA_NAMES = frozenset(name.casefold() for name in METADATA_FILES)

REQUIRED_CSV_COLUMNS = (
    "case_id",
    "run_id",
    "game_time_s",
    "actor",
    "action",
    "inputs",
    "observed",
    "source",
    "evidence_path",
    "evidence_time",
    "notes",
)
REQUIRED_CSV_COLUMN_SET = frozenset(REQUIRED_CSV_COLUMNS)
MEASURED_SOURCES = ("per_log", "ui", "replay")

SOURCE_DEFINITIONS: dict[str, dict[str, Any]] = {
    "per_log": {
        "measured": True,
        "zh_label": "PER 日志",
        "aliases": (
            "per_log", "per-log", "per log",
            "PER 日志", "PER日志", "原版日志", "原版 PER 日志", "原版PER日志",
        ),
        "meaning": "原版游戏或原版 AI 输出的 PER 日志实测记录（与人工界面、录像、推断严格分开）。",
    },
    "ui": {
        "measured": True,
        "zh_label": "原版界面",
        "aliases": ("ui", "manual_ui", "game_ui", "原版界面", "人工界面"),
        "meaning": "原版游戏界面人工读取或截图的实测记录（与 PER 日志、录像、推断严格分开）。",
    },
    "replay": {
        "measured": True,
        "zh_label": "录像",
        "aliases": ("replay", "recorded_game", "rec", "录像", "原版录像"),
        "meaning": "原版游戏录像回放定位的实测记录（与 PER 日志、人工界面、推断严格分开）。",
    },
    "inference": {
        "measured": False,
        "zh_label": "推断",
        "aliases": ("inference", "inferred", "推断"),
        "meaning": "基于源码、机制公式或间接现象的推断，单独分类，绝不计入实测。",
    },
}


def _normalize_label(value: str) -> str:
    return " ".join(value.strip().split()).casefold()


_SOURCE_ALIAS_MAP: dict[str, str] = {
    _normalize_label(alias): canonical
    for canonical, meta in SOURCE_DEFINITIONS.items()
    for alias in meta["aliases"]
}

_UNKNOWN_FIELD_TOKENS = frozenset({"unknown"})
_UNKNOWN_SOURCE_TOKENS = frozenset({"unknown", "未知"})
_INVALID_TIME_TOKENS = frozenset({"未知", "n/a", "na", "none", "null", "-", "?"})

_HEX64_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_WIN_DEVICE_RE = re.compile(
    r"^(?:con|aux|nul|prn|conin\$|conout\$|(?:com|lpt)[1-9¹²³])(?:\..*)?$",
    re.IGNORECASE,
)

# Accepted locatable evidence_time formats
_TIMECODE_HMS_RE = re.compile(r"^(\d{1,4}):(\d{2}):(\d{2})(?:\.(\d{1,6}))?$")
_TIMECODE_MS_RE = re.compile(r"^(\d{1,4}):(\d{2})(?:\.(\d{1,6}))?$")
_SECONDS_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*(s|sec|ms)?$", re.IGNORECASE)
_INDEX_PATTERNS = (
    (re.compile(r"^(?:l|line[\s=]*)(\d+)(?:\s*-\s*(?:l)?(\d+))?$", re.IGNORECASE), 1),
    (re.compile(r"^第\s*(\d+)(?:\s*-\s*(\d+))?\s*行$"), 1),
    (re.compile(r"^(?:f|frame[\s=]*)(\d+)(?:\s*-\s*(?:f)?(\d+))?$", re.IGNORECASE), 0),
    (re.compile(r"^第\s*(\d+)(?:\s*-\s*(\d+))?\s*帧$"), 0),
    (re.compile(r"^(?:t|tick[\s=]*)(\d+)(?:\s*-\s*(?:t)?(\d+))?$", re.IGNORECASE), 0),
    (re.compile(r"^第\s*(\d+)(?:\s*-\s*(\d+))?\s*拍$"), 0),
)
_ISO_TS_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})$"
)


class _SafeFileError(Exception):
    """Internal file-open/read error carrying a fixed machine-readable code and safe message."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _add_error(errors: list[dict[str, str]], code: str, location: str, message: str) -> None:
    errors.append({"code": code, "location": location, "message": message})


def _has_control_chars(text: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in text)


def _is_unknown_value(value: str) -> bool:
    return value.strip().casefold() in _UNKNOWN_FIELD_TOKENS


def _is_unknown_source(value: str) -> bool:
    return _normalize_label(value) in _UNKNOWN_SOURCE_TOKENS


def normalize_source(raw: str) -> str | None:
    """Return canonical source key (per_log, ui, replay, inference) or None."""
    return _SOURCE_ALIAS_MAP.get(_normalize_label(raw))


def _absolute_path(value: str) -> bool:
    return value.startswith(("/", "\\")) or bool(_WIN_DRIVE_RE.match(value))


def _validate_build_string(raw: Any) -> bool:
    return (isinstance(raw, str) and bool(raw) and raw == raw.strip()
            and not _has_control_chars(raw) and not _absolute_path(raw))


def _validate_rel_path(raw: Any) -> tuple[str | None, str | None, str | None]:
    """Validate a bundle-relative POSIX path. Never echoes raw input in messages."""
    if not isinstance(raw, str):
        return None, "invalid_path", "path must be a string"
    if not raw or raw != raw.strip():
        return None, "invalid_path", "path must be a non-empty trimmed string"
    if "\x00" in raw or _has_control_chars(raw):
        return None, "invalid_path", "path must not contain control characters"
    if _absolute_path(raw):
        return None, "absolute_path", "absolute or drive-qualified paths are not allowed"
    if any(seg == ".." for seg in re.split(r"[/\\]", raw)):
        return None, "parent_path", "parent directory references ('..') are not allowed"
    if "\\" in raw:
        return None, "invalid_path", "path must use forward slashes ('/')"
    if ":" in raw:
        return None, "invalid_path", "path must not contain ':'"
    if raw.endswith("/") or "//" in raw:
        return None, "invalid_path", "path must not contain empty segments or trailing slash"

    segments = raw.split("/")
    for seg in segments:
        if not seg or seg == ".":
            return None, "invalid_path", "path must not contain '.' or empty segments"
        if seg.endswith((".", " ")):
            return None, "invalid_path", "path segments must not end with a dot or space"
        if _WIN_DEVICE_RE.match(seg):
            return None, "invalid_path", "path contains a reserved device filename"
    return "/".join(segments), None, None


def _parse_timecode_seconds(token: str) -> float | None:
    m = _TIMECODE_HMS_RE.match(token)
    if m:
        hours, mins, secs, frac = int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4)
        if mins >= 60 or secs >= 60:
            return None
        return hours * 3600.0 + mins * 60.0 + secs + (float(f"0.{frac}") if frac else 0.0)
    m = _TIMECODE_MS_RE.match(token)
    if m:
        mins, secs, frac = int(m.group(1)), int(m.group(2)), m.group(3)
        if secs >= 60:
            return None
        return mins * 60.0 + secs + (float(f"0.{frac}") if frac else 0.0)
    return None


def _validate_evidence_time(raw: str) -> bool:
    """Validate that evidence_time is a concrete, locatable reference timestamp or position."""
    value = raw.strip()
    if not value or _has_control_chars(value):
        return False
    if _is_unknown_value(value) or value.casefold() in _INVALID_TIME_TOKENS:
        return False
    if _parse_timecode_seconds(value) is not None:
        return True
    if "-" in value and "T" not in value:
        parts = [p.strip() for p in value.split("-")]
        if len(parts) == 2:
            t1, t2 = _parse_timecode_seconds(parts[0]), _parse_timecode_seconds(parts[1])
            if t1 is not None and t2 is not None and t1 <= t2:
                return True
    m = _SECONDS_RE.match(value)
    if m and math.isfinite(float(m.group(1))) and float(m.group(1)) >= 0.0:
        return True
    for pattern, min_val in _INDEX_PATTERNS:
        m = pattern.match(value)
        if m:
            try:
                start = int(m.group(1))
                end = int(m.group(2)) if m.group(2) is not None else start
            except ValueError:  # Python's integer conversion limit
                return False
            return start >= min_val and end >= start
    if _ISO_TS_RE.match(value):
        try:
            iso = value[:-1] + "+00:00" if value.endswith("Z") else value
            datetime.fromisoformat(iso)
            return True
        except ValueError:
            return False
    return False


def _redirected(st: os.stat_result) -> bool:
    # Windows junctions and other reparse points need not identify as symlinks.
    return stat.S_ISLNK(st.st_mode) or bool(
        getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    )


def _open_regular_readonly(root: Path, root_resolved: Path, rel_path: str) -> tuple[int, int]:
    """Open a bundle-relative regular file read-only without following any symlinks."""
    current = root
    segments = rel_path.split("/")
    for idx, seg in enumerate(segments):
        current = current / seg
        try:
            st = os.lstat(current)
        except FileNotFoundError as exc:
            raise _SafeFileError("file_not_found", "expected file does not exist") from exc
        except OSError as exc:
            raise _SafeFileError("file_unreadable", "file cannot be inspected") from exc
        if _redirected(st):
            raise _SafeFileError("symlink_rejected", "symbolic links and reparse points are not allowed")
        if idx == len(segments) - 1:
            if not stat.S_ISREG(st.st_mode):
                raise _SafeFileError("non_regular_file", "path must be a regular file")
        elif not stat.S_ISDIR(st.st_mode):
            raise _SafeFileError("non_directory_component", "intermediate path is not a directory")

    try:
        resolved = current.resolve(strict=True)
    except OSError as exc:
        raise _SafeFileError("file_unreadable", "file path cannot be resolved") from exc
    if not resolved.is_relative_to(root_resolved):
        raise _SafeFileError("path_escapes_root", "resolved path escapes observation directory")

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(current, flags)
    except FileNotFoundError as exc:
        raise _SafeFileError("file_not_found", "expected file does not exist") from exc
    except OSError as exc:
        if getattr(exc, "errno", None) == getattr(os, "ELOOP", -1):
            raise _SafeFileError("symlink_rejected", "symbolic links are not allowed") from exc
        raise _SafeFileError("file_unreadable", "file cannot be opened read-only") from exc

    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode):
            raise _SafeFileError("non_regular_file", "path must be a regular file")
        if not os.path.samestat(st, fst):
            raise _SafeFileError("file_changed_during_read", "file identity changed while opening")
        # A second name can point to metadata, another attachment, or a file
        # outside the bundle. Do not read any file with ambiguous ownership.
        if st.st_nlink != 1 or fst.st_nlink != 1:
            raise _SafeFileError("hardlink_rejected", "files must have exactly one hard link")
        return fd, fst.st_size
    except Exception:
        os.close(fd)
        raise


def _stream_hash_file(
    root: Path, root_resolved: Path, rel_path: str, *, chunk_size: int = CHUNK_SIZE
) -> tuple[int, str]:
    """Compute exact byte size and SHA-256 by streaming chunks read-only."""
    fd, stat_size = _open_regular_readonly(root, root_resolved, rel_path)
    hasher, actual_size = sha256(), 0
    with os.fdopen(fd, "rb") as stream:
        while chunk := stream.read(chunk_size):
            hasher.update(chunk)
            actual_size += len(chunk)
    if actual_size != stat_size:
        raise _SafeFileError("file_changed_during_read", "file size changed while streaming")
    return actual_size, hasher.hexdigest()


def _read_utf8_text(
    root: Path,
    root_resolved: Path,
    rel_path: str,
    *,
    chunk_size: int = CHUNK_SIZE,
    max_bytes: int = MAX_METADATA_BYTES,
) -> tuple[str, int, str]:
    """Read a UTF-8 (BOM-compatible) metadata text file safely and compute its raw SHA-256."""
    fd, stat_size = _open_regular_readonly(root, root_resolved, rel_path)
    if stat_size > max_bytes:
        os.close(fd)
        raise _SafeFileError("metadata_file_too_large", "metadata file exceeds size limit")

    hasher, buf = sha256(), bytearray()
    with os.fdopen(fd, "rb") as stream:
        while chunk := stream.read(chunk_size):
            if len(buf) + len(chunk) > max_bytes:
                raise _SafeFileError("metadata_file_too_large", "metadata file exceeds size limit")
            hasher.update(chunk)
            buf.extend(chunk)

    if len(buf) != stat_size:
        raise _SafeFileError("file_changed_during_read", "file size changed while reading")
    if b"\x00" in buf:
        raise _SafeFileError("nul_byte_in_text", "text file must not contain NUL bytes")
    try:
        text = bytes(buf).decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise _SafeFileError("invalid_utf8", "file is not valid UTF-8 (with or without BOM)") from exc
    return text, len(buf), hasher.hexdigest()


def _scan_directory(root: Path, errors: list[dict[str, str]]) -> set[str]:
    """Walk root without following symlinks; reject symlinks and non-regular files."""
    disk_files: set[str] = set()
    seen_dirs: set[tuple[int, int]] = set()
    stack: list[tuple[Path, str]] = [(root, "")]
    while stack:
        current_dir, prefix = stack.pop()
        try:
            directory = os.lstat(current_dir)
            if _redirected(directory):
                _add_error(errors, "symlink_rejected", "directory", "directory redirects are not allowed")
                continue
            identity = (directory.st_dev, directory.st_ino)
            if directory.st_ino and identity in seen_dirs:
                _add_error(errors, "directory_alias", "directory", "directory occurs under more than one name")
                continue
            seen_dirs.add(identity)
            entries = sorted(os.scandir(current_dir), key=lambda e: e.name)
        except OSError:
            loc = f"directory:{prefix}" if prefix else "directory"
            _add_error(errors, "directory_unreadable", loc, "directory cannot be scanned")
            continue
        for entry in entries:
            rel = f"{prefix}/{entry.name}" if prefix else entry.name
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError:
                _add_error(errors, "entry_unreadable", f"directory:{rel}", "entry cannot be stat'd")
                continue
            if _redirected(st):
                _add_error(errors, "symlink_rejected", f"directory:{rel}", "links and reparse points are not allowed")
            elif stat.S_ISDIR(st.st_mode):
                stack.append((Path(entry.path), rel))
            elif stat.S_ISREG(st.st_mode):
                disk_files.add(rel)
            else:
                _add_error(
                    errors, "non_regular_file", f"directory:{rel}",
                    "non-regular files are not allowed inside observation directory",
                )
    return disk_files


def _no_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate JSON object key")
        obj[key] = value
    return obj


def _reject_json_constant(_token: str) -> Any:
    raise ValueError("non-standard JSON numeric constant")


def _base_report(expected_build: str | None) -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "ok": False,
        "status": "FAILED",
        "scope": SCOPE,
        "calibrated": False,
        "training_eligible": False,
        "compatibility_verified": False,
        "build": {"expected": expected_build, "declared": None, "matches": None},
        "metadata_files": {
            name: {"present": False, "size": None, "sha256": None} for name in METADATA_FILES
        },
        "unverified_metadata": {
            "manifest_extra_keys": [],
            "manifest_file_entry_extra_keys": [],
            "csv_extra_columns": [],
            "treated_as_verified": False,
        },
        "summary": {
            "total_manifest_files": 0,
            "verified_manifest_files": 0,
            "total_manifest_bytes": 0,
            "total_rows": 0,
            "measured_rows": 0,
            "complete_measured_rows": 0,
            "incomplete_measured_rows": 0,
            "measured_by_source": {src: 0 for src in MEASURED_SOURCES},
            "inference_rows": 0,
            "unknown_source_rows": 0,
            "invalid_source_rows": 0,
            "distinct_cases": 0,
            "distinct_runs": 0,
            "partial_observation_supported": True,
        },
        "index": {"files": [], "cases": []},
        "gaps": {
            "expected_build_not_specified": expected_build is None,
            "readme_empty": False,
            "unreferenced_manifest_files": [],
            "empty_evidence_files": [],
            "cases_without_measured_evidence": [],
            "inference_rows_without_evidence": [],
            "missing_value_fields": {},
            "missing_value_rows": [],
            "has_gaps": expected_build is None,
        },
        "errors": [],
    }


def _finalize_report(report: dict[str, Any]) -> dict[str, Any]:
    gaps = report["gaps"]
    gaps["has_gaps"] = bool(
        gaps["expected_build_not_specified"]
        or gaps["readme_empty"]
        or gaps["unreferenced_manifest_files"]
        or gaps["empty_evidence_files"]
        or gaps["cases_without_measured_evidence"]
        or gaps["inference_rows_without_evidence"]
        or gaps["missing_value_fields"]
    )
    ok = len(report["errors"]) == 0
    report["ok"] = ok
    report["status"] = "INTEGRITY_OK" if ok else "FAILED"
    # Non-negotiable invariants: integrity check NEVER grants calibration, compatibility, or training eligibility.
    report["calibrated"] = False
    report["training_eligible"] = False
    report["compatibility_verified"] = False
    return report


def _check_manifest(
    root: Path,
    root_resolved: Path,
    disk_files: set[str],
    expected_build: str | None,
    chunk_size: int,
    report: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    errors: list[dict[str, str]] = report["errors"]
    manifest_entries: dict[str, dict[str, Any]] = {}
    try:
        manifest_text, size, digest = _read_utf8_text(
            root, root_resolved, "manifest.json", chunk_size=chunk_size
        )
        report["metadata_files"]["manifest.json"] = {"present": True, "size": size, "sha256": digest}
    except _SafeFileError as exc:
        code = "missing_manifest" if exc.code == "file_not_found" else exc.code
        msg = "manifest.json is missing" if code == "missing_manifest" else exc.message
        _add_error(errors, code, "manifest.json", msg)
        return manifest_entries

    try:
        manifest_data = json.loads(
            manifest_text,
            object_pairs_hook=_no_duplicate_json_keys,
            parse_constant=_reject_json_constant,
        )
    except (ValueError, RecursionError):
        _add_error(
            errors, "invalid_manifest_json", "manifest.json",
            "manifest.json is not valid strict JSON (or contains duplicate keys / NaN)",
        )
        return manifest_entries

    if not isinstance(manifest_data, dict):
        _add_error(
            errors, "invalid_manifest_structure", "manifest.json",
            "manifest.json root must be a JSON object",
        )
        return manifest_entries

    report["unverified_metadata"]["manifest_extra_keys"] = sorted(
        k for k in manifest_data if k not in {"build", "files"}
    )

    declared_build = manifest_data.get("build")
    if not _validate_build_string(declared_build):
        _add_error(
            errors, "invalid_manifest_build", "manifest.json:build",
            "manifest.json 'build' must be a non-empty trimmed string",
        )
    else:
        report["build"]["declared"] = declared_build
        if expected_build is not None:
            matches = declared_build == expected_build
            report["build"]["matches"] = matches
            if not matches:
                _add_error(
                    errors, "build_mismatch", "manifest.json:build",
                    "manifest build does not match expected --build",
                )

    raw_files = manifest_data.get("files")
    if not isinstance(raw_files, list):
        _add_error(errors, "invalid_manifest_files", "manifest.json:files", "manifest.json 'files' must be a list")
        return manifest_entries

    seen_paths: set[str] = set()
    seen_fold: set[str] = set()
    seen_declared_sha: set[str] = set()
    seen_actual_sha: set[str] = set()
    extra_entry_keys: set[str] = set()

    for idx, item in enumerate(raw_files):
        loc = f"manifest.json:files[{idx}]"
        if not isinstance(item, dict):
            _add_error(errors, "invalid_file_entry", loc, "each entry in manifest.json 'files' must be an object")
            continue
        for key in item:
            if key not in {"path", "size", "sha256"}:
                extra_entry_keys.add(str(key))

        rel_path, err_code, err_msg = _validate_rel_path(item.get("path"))
        if err_code is not None or rel_path is None:
            _add_error(errors, err_code or "invalid_path", f"{loc}.path", err_msg or "invalid file path")
            continue
        folded = rel_path.casefold()
        if folded == "manifest.json":
            _add_error(errors, "manifest_self_reference", f"{loc}.path", "manifest.json must not list itself in 'files'")
            continue
        if folded in _METADATA_NAMES and rel_path not in METADATA_FILE_SET:
            _add_error(errors, "metadata_alias", f"{loc}.path", "alternate metadata filenames are not allowed")
            continue
        if rel_path in seen_paths or folded in seen_fold:
            _add_error(errors, "duplicate_manifest_path", f"{loc}.path", "duplicate or case-colliding file path in manifest.json")
            continue
        seen_paths.add(rel_path)
        seen_fold.add(folded)

        declared_size = item.get("size")
        size_valid = type(declared_size) is int and declared_size >= 0
        if not size_valid:
            _add_error(errors, "invalid_file_size", f"{loc}.size", "file 'size' must be a non-negative integer")

        declared_sha_raw = item.get("sha256")
        sha_valid = isinstance(declared_sha_raw, str) and bool(_HEX64_RE.match(declared_sha_raw))
        declared_sha = declared_sha_raw.lower() if sha_valid else None
        declared_sha_dup = False
        if not sha_valid or declared_sha is None:
            _add_error(errors, "invalid_file_sha256", f"{loc}.sha256", "file 'sha256' must be a 64-character hex digest")
        elif declared_sha in seen_declared_sha:
            declared_sha_dup = True
            _add_error(errors, "duplicate_evidence_sha256", f"{loc}.sha256", "duplicate evidence digest across manifest entries")
        else:
            seen_declared_sha.add(declared_sha)

        entry_record: dict[str, Any] = {
            "path": rel_path,
            "size": declared_size if size_valid else None,
            "sha256": declared_sha,
            "verified": False,
            "referenced_rows": 0,
            "referenced_measured_rows": 0,
            "referenced_inference_rows": 0,
            "sources": set(),
        }
        manifest_entries[rel_path] = entry_record
        # Require the exact spelling returned by the directory scan. Merely
        # opening a path on Windows could resolve a case variant or short name.
        if rel_path not in disk_files:
            _add_error(errors, "missing_manifest_file", f"{loc}.path", "enumerated file not found by exact name")
            continue

        try:
            actual_size, actual_sha = _stream_hash_file(root, root_resolved, rel_path, chunk_size=chunk_size)
        except _SafeFileError as exc:
            code = "missing_manifest_file" if exc.code == "file_not_found" else exc.code
            msg = "enumerated manifest file is missing on disk" if code == "missing_manifest_file" else exc.message
            _add_error(errors, code, f"{loc}:{rel_path}", msg)
            continue

        duplicate = actual_sha in seen_actual_sha
        if duplicate:
            if not declared_sha_dup:
                _add_error(errors, "duplicate_evidence_content", f"{loc}:{rel_path}", "duplicate evidence file content detected on disk")
        else:
            seen_actual_sha.add(actual_sha)

        file_ok = not duplicate and not declared_sha_dup
        if not size_valid or actual_size != declared_size:
            file_ok = False
            if size_valid:
                _add_error(errors, "size_mismatch", f"{loc}:{rel_path}", "file size on disk does not match manifest.json")
        if not sha_valid or actual_sha != declared_sha:
            file_ok = False
            if sha_valid:
                _add_error(errors, "sha256_mismatch", f"{loc}:{rel_path}", "file SHA-256 on disk does not match manifest.json")
        if file_ok:
            entry_record["verified"] = True
            if actual_size == 0:
                report["gaps"]["empty_evidence_files"].append(rel_path)

    report["unverified_metadata"]["manifest_file_entry_extra_keys"] = sorted(extra_entry_keys)
    for disk_rel in sorted(disk_files):
        if disk_rel not in METADATA_FILE_SET and disk_rel not in manifest_entries:
            _add_error(errors, "unlisted_disk_file", f"directory:{disk_rel}", "file on disk is not enumerated in manifest.json")
    return manifest_entries


def _check_observations_csv(
    root: Path,
    root_resolved: Path,
    manifest_entries: dict[str, dict[str, Any]],
    chunk_size: int,
    report: dict[str, Any],
) -> tuple[dict[str, dict[str, Any]], set[str], Counter[str], list[dict[str, Any]], list[dict[str, Any]]]:
    errors: list[dict[str, str]] = report["errors"]
    case_stats: dict[str, dict[str, Any]] = {}
    all_runs: set[str] = set()
    missing_field_counts: Counter[str] = Counter()
    missing_value_rows: list[dict[str, Any]] = []
    inference_without_evidence: list[dict[str, Any]] = []

    try:
        csv_text, size, digest = _read_utf8_text(
            root, root_resolved, "observations.csv", chunk_size=chunk_size
        )
        report["metadata_files"]["observations.csv"] = {"present": True, "size": size, "sha256": digest}
    except _SafeFileError as exc:
        code = "missing_observations_csv" if exc.code == "file_not_found" else exc.code
        msg = "observations.csv is missing" if code == "missing_observations_csv" else exc.message
        _add_error(errors, code, "observations.csv", msg)
        return case_stats, all_runs, missing_field_counts, missing_value_rows, inference_without_evidence

    reader = csv.reader(io.StringIO(csv_text, newline=""), strict=True)
    try:
        header = next(reader, None)
    except csv.Error:
        _add_error(errors, "malformed_csv", "observations.csv", "observations.csv could not be parsed as CSV")
        return case_stats, all_runs, missing_field_counts, missing_value_rows, inference_without_evidence

    if header is None:
        _add_error(errors, "empty_csv", "observations.csv", "observations.csv has no header row")
        return case_stats, all_runs, missing_field_counts, missing_value_rows, inference_without_evidence

    header_ok = True
    if any(not col or col != col.strip() or _has_control_chars(col) for col in header):
        _add_error(errors, "invalid_csv_header", "observations.csv:header", "CSV header contains empty, untrimmed, or control-char column names")
        header_ok = False
    if len(set(header)) != len(header):
        _add_error(errors, "duplicate_csv_columns", "observations.csv:header", "CSV header contains duplicate column names")
        header_ok = False
    missing_cols = [col for col in REQUIRED_CSV_COLUMNS if col not in header]
    if missing_cols:
        _add_error(errors, "missing_csv_columns", "observations.csv:header", f"missing required CSV columns: {', '.join(missing_cols)}")
        header_ok = False

    report["unverified_metadata"]["csv_extra_columns"] = sorted(
        col for col in set(header) if col and col not in REQUIRED_CSV_COLUMN_SET
    )
    if not header_ok:
        return case_stats, all_runs, missing_field_counts, missing_value_rows, inference_without_evidence

    col_index = {name: idx for idx, name in enumerate(header)}
    seen_row_keys: set[tuple[str, ...]] = set()
    try:
        rows_iter = list(enumerate(reader, start=1))
    except csv.Error:
        _add_error(errors, "malformed_csv", "observations.csv", "observations.csv contains malformed CSV syntax")
        return case_stats, all_runs, missing_field_counts, missing_value_rows, inference_without_evidence

    if not rows_iter:
        _add_error(errors, "no_observation_rows", "observations.csv", "observations.csv contains no observation rows")
        return case_stats, all_runs, missing_field_counts, missing_value_rows, inference_without_evidence

    summary = report["summary"]
    for row_num, cells in rows_iter:
        row_loc = f"observations.csv:row {row_num}"
        if len(cells) != len(header):
            _add_error(errors, "malformed_csv_row", row_loc, "CSV row column count does not match header")
            continue

        errors_before_row = len(errors)
        row = {col: cells[col_index[col]].strip() for col in REQUIRED_CSV_COLUMNS}
        summary["total_rows"] += 1

        case_id, run_id = row["case_id"], row["run_id"]
        if not case_id or _is_unknown_value(case_id) or _has_control_chars(case_id) or _absolute_path(case_id):
            _add_error(errors, "missing_required_field", f"{row_loc}:case_id", "case_id must be a concrete non-unknown identifier")
            case_id = ""
        if not run_id or _is_unknown_value(run_id) or _has_control_chars(run_id) or _absolute_path(run_id):
            _add_error(errors, "missing_required_field", f"{row_loc}:run_id", "run_id must be a concrete non-unknown identifier")
            run_id = ""
        if run_id:
            all_runs.add(run_id)

        raw_source = row["source"]
        canonical_source: str | None = None
        if not raw_source:
            summary["invalid_source_rows"] += 1
            _add_error(errors, "missing_source", f"{row_loc}:source", "source is required and unknown/empty sources are never measured")
        elif _is_unknown_source(raw_source):
            summary["unknown_source_rows"] += 1
            _add_error(errors, "unknown_source", f"{row_loc}:source", "unknown source is treated as missing and never counted as measured")
        else:
            canonical_source = normalize_source(raw_source)
            if canonical_source is None:
                summary["invalid_source_rows"] += 1
                _add_error(errors, "unsupported_source", f"{row_loc}:source", "unsupported source label; unknown sources are never counted as measured")

        is_measured = canonical_source in MEASURED_SOURCES
        is_inference = canonical_source == "inference"
        row_missing: list[str] = []

        raw_time = row["game_time_s"]
        norm_time_key = raw_time
        if _is_unknown_value(raw_time):
            row_missing.append("game_time_s")
            norm_time_key = "unknown"
        elif not raw_time:
            _add_error(errors, "missing_required_field", f"{row_loc}:game_time_s", "game_time_s must be a non-negative number or 'unknown'")
        else:
            try:
                gt = float(raw_time)
                if not math.isfinite(gt) or gt < 0.0:
                    raise ValueError
                norm_time_key = f"{gt:.6f}"
            except ValueError:
                _add_error(errors, "invalid_game_time_s", f"{row_loc}:game_time_s", "game_time_s must be a finite non-negative number or 'unknown'")

        for field_name in ("actor", "action", "inputs", "observed"):
            val = row[field_name]
            if _is_unknown_value(val):
                row_missing.append(field_name)
            elif not val:
                _add_error(errors, "missing_required_field", f"{row_loc}:{field_name}", f"{field_name} must be filled or explicitly marked 'unknown'")

        if row_missing:
            for mf in row_missing:
                missing_field_counts[mf] += 1
            missing_value_rows.append({"row": row_num, "case_id": case_id or None, "fields": row_missing})

        raw_ev_path, raw_ev_time = row["evidence_path"], row["evidence_time"]
        has_ev_path = bool(raw_ev_path) and not _is_unknown_value(raw_ev_path)
        has_ev_time = bool(raw_ev_time) and not _is_unknown_value(raw_ev_time)
        verified_ev_path: str | None = None

        if is_measured:
            if not has_ev_path:
                _add_error(errors, "missing_evidence_path", f"{row_loc}:evidence_path", "measured observations require a concrete enumerated evidence_path")
            if not has_ev_time:
                _add_error(errors, "missing_evidence_time", f"{row_loc}:evidence_time", "measured observations require a locatable evidence_time")
        elif is_inference:
            if not has_ev_path:
                inference_without_evidence.append({"row": row_num, "case_id": case_id or None})
            elif not has_ev_time:
                _add_error(errors, "missing_evidence_time", f"{row_loc}:evidence_time", "rows citing an evidence_path require a locatable evidence_time")

        if has_ev_path:
            rel_ev, ev_code, ev_msg = _validate_rel_path(cells[col_index["evidence_path"]])
            if ev_code is not None or rel_ev is None:
                _add_error(errors, ev_code or "invalid_path", f"{row_loc}:evidence_path", ev_msg or "invalid evidence_path")
            elif rel_ev.casefold() in _METADATA_NAMES:
                _add_error(errors, "metadata_used_as_evidence", f"{row_loc}:evidence_path", "metadata files cannot be used as evidence_path")
            elif rel_ev not in manifest_entries:
                _add_error(errors, "unlisted_evidence_path", f"{row_loc}:evidence_path", "evidence_path is not enumerated in manifest.json")
            elif not manifest_entries[rel_ev]["verified"]:
                _add_error(errors, "unverified_evidence", f"{row_loc}:evidence_path", "evidence could not be verified")
            elif manifest_entries[rel_ev]["size"] == 0:
                _add_error(errors, "empty_evidence", f"{row_loc}:evidence_path", "cited evidence must not be empty")
            else:
                verified_ev_path = rel_ev

        if has_ev_time and not _validate_evidence_time(raw_ev_time):
            _add_error(
                errors, "invalid_evidence_time", f"{row_loc}:evidence_time",
                "evidence_time must be a valid timecode, seconds, line, frame, tick, or ISO-8601 timestamp",
            )

        dedup_key = (
            case_id, run_id, norm_time_key, row["actor"], row["action"],
            row["inputs"], row["observed"], canonical_source or _normalize_label(raw_source),
            verified_ev_path or raw_ev_path, raw_ev_time,
        )
        if dedup_key in seen_row_keys:
            _add_error(errors, "duplicate_observation_row", row_loc, "duplicate observation row detected")
        else:
            seen_row_keys.add(dedup_key)

        # A rejected row may be reported, but cannot substantiate a case.
        if len(errors) != errors_before_row:
            is_measured = is_inference = False
            verified_ev_path = None

        if is_measured and canonical_source is not None:
            summary["measured_rows"] += 1
            summary["measured_by_source"][canonical_source] += 1
            summary["incomplete_measured_rows" if row_missing else "complete_measured_rows"] += 1
        elif is_inference:
            summary["inference_rows"] += 1

        if verified_ev_path is not None:
            entry = manifest_entries[verified_ev_path]
            entry["referenced_rows"] += 1
            if is_measured:
                entry["referenced_measured_rows"] += 1
            elif is_inference:
                entry["referenced_inference_rows"] += 1
            if canonical_source is not None:
                entry["sources"].add(canonical_source)

        if case_id:
            cstat = case_stats.setdefault(
                case_id,
                {
                    "case_id": case_id,
                    "run_ids": set(),
                    "total_rows": 0,
                    "measured_rows": 0,
                    "complete_measured_rows": 0,
                    "measured_by_source": {src: 0 for src in MEASURED_SOURCES},
                    "inference_rows": 0,
                    "missing_field_rows": 0,
                    "evidence_files": {},
                },
            )
            if run_id:
                cstat["run_ids"].add(run_id)
            cstat["total_rows"] += 1
            if is_measured and canonical_source is not None:
                cstat["measured_rows"] += 1
                cstat["measured_by_source"][canonical_source] += 1
                if not row_missing:
                    cstat["complete_measured_rows"] += 1
            elif is_inference:
                cstat["inference_rows"] += 1
            if row_missing:
                cstat["missing_field_rows"] += 1
            if verified_ev_path is not None:
                entry = manifest_entries[verified_ev_path]
                cstat["evidence_files"][verified_ev_path] = (entry["sha256"], entry["verified"])

    return case_stats, all_runs, missing_field_counts, missing_value_rows, inference_without_evidence


def check_observations(
    directory: str | Path,
    *,
    expected_build: str | None = None,
    chunk_size: int = CHUNK_SIZE,
) -> dict[str, Any]:
    """Run read-only integrity check and build a sanitized traceable index."""
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")

    if expected_build is not None and not _validate_build_string(expected_build):
        report = _base_report(None)
        _add_error(
            report["errors"], "invalid_expected_build", "cli:--build",
            "expected build must be a non-empty trimmed string without control characters",
        )
        return _finalize_report(report)

    report = _base_report(expected_build)
    errors: list[dict[str, str]] = report["errors"]
    root = Path(directory)

    try:
        root_st = os.lstat(root)
    except FileNotFoundError:
        _add_error(errors, "directory_not_found", "directory", "observation directory does not exist")
        return _finalize_report(report)
    except OSError:
        _add_error(errors, "directory_unreadable", "directory", "observation directory cannot be inspected")
        return _finalize_report(report)

    if _redirected(root_st):
        _add_error(errors, "symlink_rejected", "directory", "observation directory itself must not be a symbolic link")
        return _finalize_report(report)
    if not stat.S_ISDIR(root_st.st_mode):
        _add_error(errors, "not_a_directory", "directory", "target path must be a directory")
        return _finalize_report(report)

    try:
        root_resolved = root.resolve(strict=True)
    except (OSError, RuntimeError):
        _add_error(errors, "directory_unreadable", "directory", "directory cannot be resolved")
        return _finalize_report(report)
    disk_files = _scan_directory(root, errors)

    try:
        readme_text, readme_size, readme_sha = _read_utf8_text(
            root, root_resolved, "README.md", chunk_size=chunk_size
        )
        report["metadata_files"]["README.md"] = {
            "present": True, "size": readme_size, "sha256": readme_sha,
        }
        if not readme_text.strip():
            report["gaps"]["readme_empty"] = True
    except _SafeFileError as exc:
        code = "missing_readme" if exc.code == "file_not_found" else exc.code
        _add_error(errors, code, "README.md", "README.md is missing" if code == "missing_readme" else exc.message)

    manifest_entries = _check_manifest(
        root, root_resolved, disk_files, expected_build, chunk_size, report
    )
    case_stats, all_runs, missing_field_counts, missing_value_rows, inference_without_evidence = (
        _check_observations_csv(root, root_resolved, manifest_entries, chunk_size, report)
    )

    sorted_files = [manifest_entries[p] for p in sorted(manifest_entries)]
    report["summary"]["total_manifest_files"] = len(sorted_files)
    report["summary"]["verified_manifest_files"] = sum(1 for e in sorted_files if e["verified"])
    report["summary"]["total_manifest_bytes"] = sum(
        e["size"] for e in sorted_files if e["verified"] and isinstance(e["size"], int)
    )
    report["summary"]["distinct_cases"] = len(case_stats)
    report["summary"]["distinct_runs"] = len(all_runs)

    report["index"]["files"] = [
        {
            "path": e["path"],
            "size": e["size"],
            "sha256": e["sha256"],
            "verified": e["verified"],
            "referenced_rows": e["referenced_rows"],
            "referenced_measured_rows": e["referenced_measured_rows"],
            "referenced_inference_rows": e["referenced_inference_rows"],
            "sources": sorted(e["sources"]),
        }
        for e in sorted_files
    ]
    report["index"]["cases"] = [
        {
            "case_id": c["case_id"],
            "run_ids": sorted(c["run_ids"]),
            "total_rows": c["total_rows"],
            "measured_rows": c["measured_rows"],
            "complete_measured_rows": c["complete_measured_rows"],
            "measured_by_source": c["measured_by_source"],
            "inference_rows": c["inference_rows"],
            "missing_field_rows": c["missing_field_rows"],
            "evidence_files": [
                {"path": p, "sha256": c["evidence_files"][p][0], "verified": c["evidence_files"][p][1]}
                for p in sorted(c["evidence_files"])
            ],
        }
        for c in (case_stats[cid] for cid in sorted(case_stats))
    ]

    gaps = report["gaps"]
    gaps["unreferenced_manifest_files"] = sorted(
        e["path"]
        for e in sorted_files
        if e["referenced_rows"] == 0 and e["path"] not in METADATA_FILE_SET
    )
    gaps["empty_evidence_files"] = sorted(gaps["empty_evidence_files"])
    gaps["cases_without_measured_evidence"] = sorted(
        cid for cid, c in case_stats.items() if c["measured_rows"] == 0
    )
    gaps["inference_rows_without_evidence"] = inference_without_evidence
    gaps["missing_value_fields"] = {k: missing_field_counts[k] for k in sorted(missing_field_counts)}
    gaps["missing_value_rows"] = missing_value_rows
    return _finalize_report(report)


def _source_table_payload() -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "calibrated": False,
        "training_eligible": False,
        "compatibility_verified": False,
        "sources": {
            key: {
                "measured": meta["measured"],
                "zh_label": meta["zh_label"],
                "aliases": list(meta["aliases"]),
                "meaning": meta["meaning"],
            }
            for key, meta in SOURCE_DEFINITIONS.items()
        },
        "unknown_policy": "unknown 只能作缺失标记，未知来源不得算实测并会被拒绝。",
    }


def build_parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(
        prog="python -m tools.check_observations",
        description=(
            "Read-only pre-intake integrity check and traceable index for local game observations. "
            "Integrity pass never implies calibration, compatibility, or training eligibility."
        ),
    )
    cli.add_argument(
        "directory",
        nargs="?",
        type=Path,
        help="Path to the local observation directory to inspect (read-only).",
    )
    cli.add_argument(
        "--build",
        dest="expected_build",
        default=None,
        help="Expected game build string (e.g. 188329). Mismatch exits non-zero.",
    )
    cli.add_argument(
        "--list-sources",
        action="store_true",
        help="Print supported observation source labels and meanings as JSON and exit 0.",
    )
    return cli


def main(argv: list[str] | None = None) -> int:
    cli = build_parser()
    args = cli.parse_args(argv)
    if args.list_sources:
        print(json.dumps(_source_table_payload(), indent=2, allow_nan=False))
        return 0
    if args.directory is None:
        report = _base_report(None)
        _add_error(
            report["errors"], "missing_directory_argument", "cli:directory",
            "an observation directory argument is required",
        )
        print(json.dumps(_finalize_report(report), indent=2, allow_nan=False))
        return 2

    report = check_observations(args.directory, expected_build=args.expected_build)
    # ASCII JSON escapes round-trip even if a Windows pipe uses a legacy code page.
    print(json.dumps(report, indent=2, allow_nan=False))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
