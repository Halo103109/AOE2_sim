"""Verify the flat DE calibration evidence v1 exchange format, offline.

File integrity and UI screenshot references only. No extraction, image decoding,
script execution, strict intake or training authorization. See docs/observation-archive.md.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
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
import struct
import warnings
import zipfile
import zlib

if __package__:
    from . import check_observations as safety
else:
    import check_observations as safety


CHUNK = 64 * 1024
MIB = 1024 * 1024
MAX_META = MIB
MAX_TOP = 128
MAX_RECORDS = 2048
MAX_MEMBERS = 512
END = struct.Struct("<4s4H2LH")
LOCAL = struct.Struct("<4s5H3L2H")
HEX = re.compile(r"[a-fA-F0-9]{64}")
BUILD = re.compile(r"[1-9][0-9]{0,11}")
STAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z")


class _Invalid(Exception):
    """Only static error codes may cross the reporting boundary."""


def _require(condition, code):
    if not condition:
        raise _Invalid(code)


def _leaf(name):
    # The exchange format has two flat namespaces. Never resolve a ZIP name.
    _require(isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,127}", name)
             and ".." not in name and not name.endswith("."), "unsafe_name")
    _require(not re.fullmatch(r"con|prn|aux|nul|com[0-9]|lpt[0-9]", name.split(".")[0].lower()),
             "unsafe_name")


def _inventory(root):
    for directory in (*reversed(root.parents), root):
        st = directory.lstat()
        _require(stat.S_ISDIR(st.st_mode) and not safety._redirected(st), "unsafe_directory")
    inventory = {}
    seen = set()
    with os.scandir(root) as entries:
        for entry in entries:
            name = entry.name
            _leaf(name)
            _require(name.lower() not in seen, "duplicate_name")
            seen.add(name.lower())
            _require(len(seen) <= MAX_TOP, "too_many_files")
            st = (root / name).lstat()
            _require(stat.S_ISREG(st.st_mode) and not safety._redirected(st) and st.st_nlink == 1,
                     "unsafe_file")
            inventory[name] = (st.st_size, st.st_dev, st.st_ino, st.st_mtime_ns)
    _require({"manifest.json", "observations.csv", "README.md"} <= inventory.keys(), "missing_metadata")
    return inventory


@contextmanager
def _open(root, name, size):
    fd, actual = safety._open_regular_readonly(root, root, name)
    with os.fdopen(fd, "rb") as stream:
        _require(actual == size, "size_mismatch")
        yield stream


def _text(blob):
    _require(b"\0" not in blob, "invalid_text")
    return blob.decode("utf-8-sig")


def _object(pairs):
    obj = dict(pairs)
    _require(len(obj) == len(pairs), "duplicate_json_key")
    return obj


def _number(token):
    number = float(token)
    _require(math.isfinite(number), "invalid_json_number")
    return number


def _json(blob):
    return json.loads(_text(blob), object_pairs_hook=_object, parse_float=_number, parse_constant=_number)


def _manifest(root, inventory, expected_build, pin):
    length = inventory["manifest.json"][0]
    _require(0 < length <= MAX_META, "metadata_limit")
    with _open(root, "manifest.json", length) as stream:
        raw = stream.read(length + 1)
    _require(len(raw) == length, "size_mismatch")
    if pin is not None:
        _require(isinstance(pin, str) and HEX.fullmatch(pin) and sha256(raw).hexdigest() == pin.lower(),
                 "manifest_pin_mismatch")
    doc = _json(raw)
    _require(type(doc) is dict and doc.get("format") == "DE calibration evidence v1"
             and type(doc.get("versions")) is dict, "invalid_manifest")
    build = doc["versions"].get("game_build")
    _require(type(build) is int and BUILD.fullmatch(str(build)), "invalid_build")
    if expected_build is not None:
        _require(str(build) == str(expected_build), "build_mismatch")
    _require(type(doc.get("observations")) is int and 1 <= doc["observations"] <= MAX_RECORDS,
             "invalid_count")
    rows = doc.get("files")
    _require(type(rows) is list and 1 <= len(rows) <= MAX_RECORDS, "invalid_records")
    top, groups = {}, {}
    names, digests = set(), set()
    disk = expanded = 0
    for row in rows:
        _require(type(row) is dict and row.keys() == {"path", "sha256", "bytes"}, "invalid_record")
        key, digest, size = row["path"], row["sha256"], row["bytes"]
        _require(isinstance(key, str), "unsafe_name")
        _require(type(size) is int and size >= 0, "invalid_size")
        archive, sep, leaf = key.partition("!/")
        _leaf(archive)
        if sep:
            _leaf(leaf)
            _require(archive.endswith(".zip") and (leaf == "index.json" or
                     leaf.endswith((".jpg", ".ai", ".per"))), "unsupported_member")
            expanded += size
        else:
            _require(archive.lower() != "manifest.json" and
                     archive.endswith((".zip", ".csv", ".md", ".json", ".png", ".jpg")), "unsupported_file")
            disk += size
        _require(key.lower() not in names, "duplicate_name")
        names.add(key.lower())
        _require(size <= (16 if sep else 32) * MIB, "invalid_size")
        _require(isinstance(digest, str) and HEX.fullmatch(digest), "invalid_hash")
        digest = digest.lower()
        if leaf.endswith(".ai"):
            _require(size == 0, "nonempty_ai")
        else:
            _require(size > 0, "invalid_size")
            _require(digest not in digests, "duplicate_content")
            digests.add(digest)
        if sep:
            groups.setdefault(archive, {})[leaf] = (size, digest)
        else:
            top[archive] = (size, digest)
    _require(disk <= 256 * MIB and expanded <= 512 * MIB, "archive_limit")
    _require(top.keys() == inventory.keys() - {"manifest.json"}, "file_set_mismatch")
    _require(groups.keys() == {k for k in top if k.endswith(".zip")}, "archive_set_mismatch")
    return doc, top, groups


def _verify(chunks, expected, keep=False):
    size, digest = expected
    _require(not keep or size <= MAX_META, "metadata_limit")
    saved = bytearray()
    hashed = sha256()
    total = 0
    for block in chunks:
        total += len(block)
        _require(total <= size, "size_mismatch")
        hashed.update(block)
        if keep:
            saved.extend(block)
    _require(total == size, "size_mismatch")
    _require(hashed.hexdigest() == digest, "hash_mismatch")
    return saved


def _directory(stream, size, count):
    # Bound the central directory before ZipFile can allocate per-entry objects.
    # Only single-disk non-ZIP64, comment-free v1 packets are accepted.
    _require(0 < count <= MAX_MEMBERS and size >= END.size + 20, "zip_limit")
    stream.seek(size - END.size - 20)
    _require(stream.read(20)[:4] != b"PK\x06\x07", "unsupported_zip")
    sig, disk, start, local, entries, length, offset, comment = END.unpack(stream.read(END.size))
    _require(sig == b"PK\x05\x06" and disk == start == comment == 0
             and count == local == entries and length <= 128 * 1024
             and offset + length + END.size == size, "invalid_zip_directory")
    # Extra fields can emit warnings containing local source paths.
    with warnings.catch_warnings(action="error"), zipfile.ZipFile(stream) as packet:
        members = packet.infolist()
    _require(len(members) == count, "member_count_mismatch")
    _require(length == sum(46 + len(item.orig_filename) for item in members), "invalid_zip_directory")
    return offset, sorted(members, key=lambda item: item.header_offset)


def _member(stream, item):
    # ZipExtFile may stop at the *declared* uncompressed length. Check EOF,
    # the local header, CRC and compressed boundaries even for empty .ai stubs.
    sig, version, flags, method, _, _, crc, packed, size, length, extra = LOCAL.unpack(stream.read(LOCAL.size))
    name = item.filename.encode("ascii")
    _require(sig == b"PK\x03\x04" and version == item.extract_version and
             flags == item.flag_bits and method == item.compress_type and crc == item.CRC
             and packed == item.compress_size and size == item.file_size and extra == 0
             and length == len(name) and stream.read(length) == name, "zip_header_mismatch")
    decode = zlib.decompressobj(-15) if method == zipfile.ZIP_DEFLATED else None
    checksum = 0
    while packed:
        data = stream.read(min(CHUNK, packed))
        _require(data, "truncated_member")
        packed -= len(data)
        while data:
            if decode is None:
                block, data = data, b""
            else:
                block = decode.decompress(data, CHUNK)
                _require(not decode.unused_data, "trailing_member_data")
                data = decode.unconsumed_tail
            checksum = zlib.crc32(block, checksum)
            yield block
    _require(decode is None or decode.eof, "truncated_member")
    _require(checksum == crc, "crc_mismatch")


def _packet(stream, size, records):
    end, items = _directory(stream, size, len(records))
    seen = set()
    index = None
    stream.seek(0)
    for item in items:
        name = item.orig_filename
        _leaf(name)
        _require(name == item.filename and name.lower() not in seen, "duplicate_member")
        seen.add(name.lower())
        _require(name in records and item.file_size == records[name][0], "member_mismatch")
        _require(item.flag_bits in (0, 0x800) and item.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                 and not (item.extra or item.comment or item.volume or item.external_attr & 0x410)
                 and stat.S_IFMT(item.external_attr >> 16) in (0, stat.S_IFREG), "unsupported_member")
        _require(stream.tell() == item.header_offset, "zip_offset_mismatch")
        content = _verify(_member(stream, item), records[name], name == "index.json")
        if name == "index.json":
            index = content
    _require(stream.tell() == end, "zip_offset_mismatch")
    return index


def _utc(value):
    _require(isinstance(value, str) and STAMP.fullmatch(value), "invalid_utc")
    try:
        return datetime.fromisoformat(value)
    except ValueError as error:
        raise _Invalid("invalid_utc") from error


def _dimensions(entry):
    if "rect_xyxy" in entry:
        rects = entry["rect_xyxy"]
        return (entry.keys() == {"tag", "utc", "rect_xyxy"} and type(rects) is list
                and 1 <= len(rects) <= 64 and all(
                    type(rect) is list and len(rect) == 4
                    and all(type(v) is int and 0 <= v <= 32768 for v in rect)
                    and rect[0] < rect[2] and rect[1] < rect[3] for rect in rects))
    return entry.keys() == {"tag", "utc", "width", "height"} and all(
        type(entry[k]) is int and 0 < entry[k] <= 32768 for k in ("width", "height"))


def _index(archive, records, raw):
    if raw is None:
        _require(all(key.endswith((".per", ".ai")) for key in records), "missing_index")
        _require({key[:-3] for key in records if key.endswith(".ai")} ==
                 {key[:-4] for key in records if key.endswith(".per")}, "unpaired_scripts")
        return {}
    images = set(records) - {"index.json"}
    rows = _json(raw)
    if type(rows) is dict:
        rows = [rows]
    _require(type(rows) is list and len(rows) == len(images) > 0, "index_count_mismatch")
    previous = None
    refs = {}
    for row in rows:
        _require(type(row) is dict and _dimensions(row), "invalid_index")
        tag = row["tag"]
        _require(isinstance(tag, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,124}", tag), "invalid_tag")
        name = tag + ".jpg"
        _require(name in images, "index_tag_mismatch")
        images.remove(name)
        when = _utc(row["utc"])
        _require(previous is None or when > previous, "index_time_order")
        refs[archive + "!/" + name] = when
        previous = when
    return refs


def _observations(raw, count, refs):
    reader = csv.reader(io.StringIO(_text(raw), newline=""), strict=True)
    header = safety.REQUIRED_CSV_COLUMNS
    _require(tuple(next(reader, ())) == header, "invalid_columns")
    seen, cases, runs = set(), set(), set()
    missing_clock = 0
    last_game = {}
    previous = None
    for cells in reader:
        _require(len(seen) < count and len(cells) == len(header)
                 and all(v.strip() and v == v.strip() for v in cells[:-1]), "invalid_row")
        row = dict(zip(header, cells))
        case, run = row["case_id"], row["run_id"]
        _require(all(re.fullmatch(r"[A-Za-z0-9_-]{1,80}", v) and v.lower() != "unknown"
                     for v in (case, run)), "invalid_ids")
        _require(row["source"] == "DE UI", "invalid_source")
        link = row["evidence_path"]
        _require(link in refs and link not in seen, "invalid_reference")
        when = _utc(row["evidence_time"])
        _require(when == refs[link], "reference_time_mismatch")
        _require(previous is None or when > previous, "observation_time_order")
        previous = when
        clock = row["game_time_s"]
        if clock == "unknown":
            missing_clock += 1
        else:
            _require(re.fullmatch(r"0|[1-9][0-9]{0,8}", clock), "invalid_game_time")
            _require(int(clock) > last_game.get(run, -1), "game_time_order")
            last_game[run] = int(clock)
        seen.add(link)
        cases.add(case)
        runs.add(run)
    _require(len(seen) == count, "observation_count_mismatch")
    return dict(references=len(seen), cases=len(cases), runs=len(runs), unknown_game_times=missing_clock)


def _check(directory, expected_build, pin, report):
    root = Path(directory)
    _require(not root.drive.startswith("\\\\") and not str(root).startswith("//"), "unsafe_directory")
    root = Path(os.path.abspath(root))
    inventory = _inventory(root)
    doc, top, groups = _manifest(root, inventory, expected_build, pin)
    report["manifest_pin_verified"] = pin is not None
    report["build_verified_against_argument"] = expected_build is not None
    refs = {}
    scripts = 0
    for name, (length, digest) in top.items():
        _require(inventory[name][0] == length, "size_mismatch")
        with _open(root, name, length) as stream:
            data = _verify(iter(lambda: stream.read(CHUNK), b""), (length, digest),
                           name in {"observations.csv", "00-provenance.json"})
            if name in groups:
                records = groups[name]
                index = _packet(stream, length, records)
                refs.update(_index(name, records, index))
                scripts += sum(key.endswith(".ai") for key in records)
            elif name == "observations.csv":
                observations = data
            elif name == "00-provenance.json":
                provenance = _json(data)
                _require(type(provenance) is dict and all(
                    k in provenance and json.dumps(v, sort_keys=True) == json.dumps(provenance[k], sort_keys=True)
                    for k, v in doc["versions"].items()), "provenance_mismatch")
    _require(_inventory(root) == inventory, "inventory_changed")
    report["archive_integrity"] = True
    report["counts"] = dict(top_files=len(top), archives=len(groups), members=sum(map(len, groups.values())),
                            indexed_images=len(refs), script_pairs=scripts)
    report["counts"].update(_observations(observations, doc["observations"], refs))
    report["references_verified"] = True
    report["status"] = "ARCHIVE_INTEGRITY_ONLY"


def _report():
    return dict(schema="tools.check_observation_archive.v1", status="FAILED",
                archive_integrity=False, references_verified=False, strict_intake="not_run",
                game_semantics="unknown", calibrated=False, compatibility_verified=False,
                training_eligible=False)


def check_observation_archive(directory, *, expected_build=None, manifest_sha256=None):
    """Return aggregate counters or a fixed failure code. Never echo untrusted input."""
    report = _report()
    try:
        _check(directory, expected_build, manifest_sha256, report)
    except _Invalid as error:
        report["error"] = error.args[0]
    except (OSError, safety._SafeFileError):
        report["error"] = "unreadable_file"
    except (zipfile.BadZipFile, zipfile.LargeZipFile, struct.error, zlib.error, NotImplementedError, Warning):
        report["error"] = "invalid_zip"
    except (ValueError, OverflowError, RecursionError, csv.Error):
        report["error"] = "invalid_metadata"
    return report


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse's default diagnostic can leak paths, flags or raw metadata.
        raise _Invalid("invalid_arguments")


def main(argv=None):
    parser = _Parser(prog="tools.check_observation_archive", allow_abbrev=False)
    parser.add_argument("directory")
    parser.add_argument("--build")
    parser.add_argument("--manifest-sha256")
    try:
        args = parser.parse_args(argv)
        report = check_observation_archive(args.directory, expected_build=args.build,
                                           manifest_sha256=args.manifest_sha256)
    except _Invalid:
        report = {**_report(), "error": "invalid_arguments"}
    print(json.dumps(report, sort_keys=True))
    return 0 if report["references_verified"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
