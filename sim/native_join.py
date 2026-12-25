"""Strictly validate and merge sharded sim.native_check reports.

Inputs must come from trusted local runs of sim.native_check. Digests and call
counts alone cannot prove that the native library executed.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
from dataclasses import asdict
import json
from math import ceil, isfinite
from pathlib import Path
from statistics import median
import sys

from . import match, native_check
from .native import evidence
from .rules import Rules, digest

SCHEMA = "sim.native-check.v1"
_HEX = frozenset("0123456789abcdef")
_CALL_ORDER = ("visible", "straight", "route", "advance")
_CALL_KEYS = frozenset(_CALL_ORDER)
_TOP_KEYS = frozenset((
    "schema", "platform", "machine", "python", "library_sha256",
    "seed", "limit_s", "repeats", "combined",
    "match_rules", "openings", "counts", "cases", "session",
))
_CUSTOM_TOP_KEYS = _TOP_KEYS | frozenset(("custom_profile",))
# Written since coverage is tracked per scope. A shard has all of these or none.
_EVIDENCE_KEYS = frozenset(("engine", "library", "required", "coverage", "status", "problems"))
_LIBRARY_KEYS = frozenset(("abi", "sha256", "crate", "profile", "target", "source",
                           "expected_source", "compiler", "problems"))
_SCOPE_KEYS = frozenset(("case", "reverse", "phase", "backend", "runs", "steps", "required",
                         "exempt", "error", "uncovered", *evidence.COUNTERS))
_SESSION_PHASES = ("load", "fork", "original", "branch", "save", "reload")
_BOOKKEEPING = frozenset(("fork", "save", "reload"))    # no kernel is required here
_ROW_KEYS = frozenset(("case", "reverse", "settings", "ticks", "trace", "calls", "final", "summary"))
_TIMING_KEYS = frozenset(("ticks", "final", "calls", "seconds", "median_speedup"))
_SESSION_KEYS = frozenset(("ticks", "checkpoint", "calls"))
_HEADER_KEYS = (
    "platform", "machine", "python", "library_sha256",
    "seed", "repeats", "combined", "match_rules", "openings",
)
# resume() runs Match(teams=(1, 1, 2), terrain="coast", limit_s=300) at hz=2.
_SESSION_MAX_TICKS = 600
_PROFILE_CACHE: dict[bool, tuple[str, str]] = {}


def _reject_constant(token: str):
    raise ValueError(f"invalid JSON constant: {token}")


def _unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"duplicate JSON key: {key!r}")
        obj[key] = value
    return obj


def load_report(path: Path | str) -> dict:
    """Load one shard JSON file, rejecting non-finite constants and duplicate keys."""
    source = Path(path)
    if not source.is_file():
        raise ValueError(f"{source}: expected an existing regular file")
    text = source.read_text(encoding="utf-8")
    data = json.loads(text, parse_constant=_reject_constant, object_pairs_hook=_unique_object)
    if type(data) is not dict:
        raise ValueError(f"{source}: top-level JSON value must be an object")
    return data


def _profile_digests(combined: bool) -> tuple[str, str]:
    cached = _PROFILE_CACHE.get(combined)
    if cached is None:
        configured = native_check.inputs(combined)
        rules = (configured.get("rules") or Rules.load()).fingerprint
        book = digest(configured.get("book") or match.openings())
        cached = (rules, book)
        _PROFILE_CACHE[combined] = cached
    return cached


def _custom_profile_digests(rules, openings, games: dict) -> tuple[str, str]:
    configured = native_check.inputs(False, rules=rules, openings=openings)
    plans = {configured["book"]["default"]}
    for game in games.values():
        if isinstance(game, match.Match):
            plans.update(game.strategies)
    native_check._validate_openings(configured["book"], configured["rules"], sorted(plans))
    return configured["rules"].fingerprint, digest(configured["book"])


def _require_dict(value, expected: frozenset[str], label: str) -> dict:
    if type(value) is not dict:
        raise ValueError(f"{label} must be an object")
    actual = set(value)
    if actual != expected:
        missing = sorted(expected - actual)
        extra = sorted(actual - expected)
        raise ValueError(f"{label} keys mismatch (missing={missing}, extra={extra})")
    return value


def _require_text(value, label: str) -> str:
    if type(value) is not str or not value.strip():
        raise ValueError(f"{label} must be a non-empty string")
    return value


def _require_hex64(value, label: str) -> str:
    if type(value) is not str or len(value) != 64 or not all(ch in _HEX for ch in value):
        raise ValueError(f"{label} must be a 64-character lowercase hex digest")
    return value


def _require_int(value, label: str, *, minimum: int | None = None, maximum: int | None = None) -> int:
    if type(value) is not int:
        raise ValueError(f"{label} must be an integer")
    if minimum is not None and value < minimum:
        raise ValueError(f"{label} must be >= {minimum}, got {value}")
    if maximum is not None and value > maximum:
        raise ValueError(f"{label} must be <= {maximum}, got {value}")
    return value


def _require_pos_number(value, label: str) -> int | float:
    if type(value) not in (int, float) or not isfinite(value) or value <= 0:
        raise ValueError(f"{label} must be a finite positive number")
    return value


def _require_calls(value, label: str, *, require_core: bool = False) -> dict[str, int]:
    _require_dict(value, _CALL_KEYS, label)
    out = {k: _require_int(value[k], f"{label}.{k}", minimum=0) for k in _CALL_ORDER}
    if require_core and (out["visible"] <= 0 or out["advance"] <= 0):
        raise ValueError(f"{label} must exercise native sight and movement kernels")
    return out


def _validate_timing(timing, row_ticks: int, row_final: str, repeats: int, label: str) -> None:
    _require_dict(timing, _TIMING_KEYS, label)
    if _require_int(timing["ticks"], f"{label}.ticks", minimum=1) != row_ticks:
        raise ValueError(f"{label}.ticks does not match row ticks")
    if _require_hex64(timing["final"], f"{label}.final") != row_final:
        raise ValueError(f"{label}.final does not match row final checksum")
    _require_calls(timing["calls"], f"{label}.calls", require_core=True)
    seconds = _require_dict(timing["seconds"], frozenset(("python", "native")), f"{label}.seconds")
    samples = {}
    for backend in ("python", "native"):
        seq = seconds[backend]
        if type(seq) is not list or len(seq) != repeats:
            raise ValueError(f"{label}.seconds.{backend} must be a list of length {repeats}")
        samples[backend] = [_require_pos_number(v, f"{label}.seconds.{backend}[{i}]")
                            for i, v in enumerate(seq)]
    speedup = _require_pos_number(timing["median_speedup"], f"{label}.median_speedup")
    expected = round(median(samples["python"]) / median(samples["native"]), 4)
    if speedup != expected:
        raise ValueError(f"{label}.median_speedup {speedup} does not match expected {expected}")


def _validate_session(session, label: str) -> dict:
    _require_dict(session, _SESSION_KEYS, label)
    return dict(
        ticks=_require_int(session["ticks"], f"{label}.ticks", minimum=1, maximum=_SESSION_MAX_TICKS),
        checkpoint=_require_hex64(session["checkpoint"], f"{label}.checkpoint"),
        calls=_require_calls(session["calls"], f"{label}.calls", require_core=True),
    )


def _validate_scope(scope, required, explicit, repeats: int, label: str) -> dict:
    """Recompute what a scope claims from its counters instead of trusting its labels."""
    _require_dict(scope, _SCOPE_KEYS, label)
    for group, names in evidence.COUNTERS.items():
        row = _require_dict(scope[group], frozenset(names), f"{label}.{group}")
        for k in names:
            _require_int(row[k], f"{label}.{group}.{k}", minimum=0)
    for k in evidence.KERNELS:
        ended = scope["completed"][k] + scope["failed"][k] + scope["retries"].get(k, 0)
        if ended != scope["calls"][k]:
            raise ValueError(f"{label} call outcomes for {k} do not add up")
    phase, case = scope["phase"], scope["case"]
    phases = ("trace", "timing") if case is not None else _SESSION_PHASES
    if type(phase) is not str or phase not in phases:
        raise ValueError(f"{label}.phase is not valid here: {phase!r}")
    runs = _require_int(scope["runs"], f"{label}.runs", minimum=1)
    if runs != (repeats + 1 if phase == "timing" else 1):
        raise ValueError(f"{label}.runs does not match repeats")
    if scope["backend"] != ("python" if phase == "reload" else "native"):
        raise ValueError(f"{label}.backend does not match its phase")
    if scope["error"] is not None:
        raise ValueError(f"{label} recorded an error: {scope['error']!r}")
    expected = [] if phase in _BOOKKEEPING else required
    exempt = ["route"] if case in native_check.NO_ROUTE and not explicit else []
    if scope["required"] != expected or scope["exempt"] != exempt:
        raise ValueError(f"{label} changes which kernels are required")
    missing = evidence.uncovered(scope, expected)
    if scope["uncovered"] != missing and not (runs > 1 and set(missing) <= set(scope["uncovered"])
                                              <= set(expected)):
        raise ValueError(f"{label}.uncovered does not match its counters")
    if phase == "reload" and any(scope["calls"].values()):
        raise ValueError(f"{label} is a Python phase with native calls")
    return deepcopy(scope)


def _validate_evidence(report, clean_session, repeats: int, tag: str):
    """Return (shared header, case scopes, session scopes) of a shard with coverage records."""
    info = _require_dict(report["library"], _LIBRARY_KEYS, f"{tag}.library")
    if info["sha256"] != report["library_sha256"]:
        raise ValueError(f"{tag}.library.sha256 does not match library_sha256")
    if info["problems"] or info["abi"] != 1 or not info["source"] or info["source"] != info["expected_source"]:
        raise ValueError(f"{tag}.library is not an identified build of these sources")
    if report["status"] == "fail":
        raise ValueError(f"{tag} is a failed run")
    required = report["required"]
    if type(required) is not list or not required or required != [
            k for k in evidence.KERNELS if k in required]:
        raise ValueError(f"{tag}.required must list kernels in order")
    scopes = report["coverage"]
    if type(scopes) is not list:
        raise ValueError(f"{tag}.coverage must be a list")
    # Without exemptions the kernels were named with --require. That is visible in any
    # exempt case, and has no effect on the others.
    explicit = len(required) < len(evidence.KERNELS) or any(
        type(s) is dict and s.get("case") in native_check.NO_ROUTE and s.get("exempt") == []
        for s in scopes)
    clean = [_validate_scope(s, required, explicit, repeats, f"{tag}.coverage[{i}]")
             for i, s in enumerate(scopes)]
    cases, session = {}, []
    for scope in clean:
        if scope["case"] is None:
            session.append(scope)
        elif cases.setdefault((scope["case"], scope["reverse"], scope["phase"]), scope) is not scope:
            raise ValueError(f"{tag}.coverage repeats {evidence.name(scope)}")
    if tuple(s["phase"] for s in session) != _SESSION_PHASES:
        raise ValueError(f"{tag}.coverage must record every resume phase once")
    if {k: sum(s["calls"][k] for s in session) for k in _CALL_ORDER} != clean_session["calls"]:
        raise ValueError(f"{tag}.coverage does not match the session calls")
    wanted = {}
    for row in report["cases"]:
        wanted[row["case"], row["reverse"], "trace"] = row["calls"]
        if repeats:
            wanted[row["case"], row["reverse"], "timing"] = {
                k: n * (repeats + 1) for k, n in row["timing"]["calls"].items()}
    if {k: s["calls"] for k, s in cases.items()} != wanted:
        raise ValueError(f"{tag}.coverage does not match the calls of its cases")
    return dict(engine=report["engine"], library=deepcopy(info), required=list(required)), cases, session


def _validate_row(row, games: dict, settings_json: dict[str, str],
                  repeats: int, mirror: bool, label: str):
    expected_keys = _ROW_KEYS | ({"timing"} if repeats else set())
    _require_dict(row, expected_keys, label)
    name = row["case"]
    if type(name) is not str or name not in games:
        raise ValueError(f"{label}.case is not a known native_check case: {name!r}")
    reverse = row["reverse"]
    if type(reverse) is not bool:
        raise ValueError(f"{label}.reverse must be a boolean")
    if not mirror and reverse:
        raise ValueError(f"{label}.reverse=True is not allowed when mirror=False")
    settings = row["settings"]
    if type(settings) is not dict:
        raise ValueError(f"{label}.settings must be an object")
    if json.dumps(settings, allow_nan=False, sort_keys=True) != settings_json[name]:
        raise ValueError(f"{label}.settings does not match native_check.cases()[{name!r}]")
    game = games[name]
    max_ticks = ceil(game.limit_s * game.hz - 1e-10)
    ticks = _require_int(row["ticks"], f"{label}.ticks", minimum=1, maximum=max_ticks)
    _require_hex64(row["trace"], f"{label}.trace")
    final = _require_hex64(row["final"], f"{label}.final")
    _require_hex64(row["summary"], f"{label}.summary")
    calls = _require_calls(row["calls"], f"{label}.calls", require_core=True)
    if repeats:
        _validate_timing(row["timing"], ticks, final, repeats, f"{label}.timing")
    return (name, reverse), calls, deepcopy(row)


def join_reports(reports, *, mirror: bool = True, labels=None, rules=None, openings=None) -> dict:
    """Validate and merge sharded sim.native-check.v1 reports in cases() order."""
    if type(mirror) is not bool:
        raise TypeError("mirror must be a boolean")
    if (rules is None) != (openings is None):
        raise ValueError("--rules and --openings must be provided together")
    custom_mode = rules is not None
    items = list(reports)
    if not items:
        raise ValueError("at least one shard report is required")
    names = list(labels) if labels is not None else [f"shard[{i}]" for i in range(len(items))]
    if len(names) != len(items):
        raise ValueError("labels length must match reports length")
    games = native_check.cases()
    expected_custom = _custom_profile_digests(rules, openings, games) if custom_mode else None
    settings_json = {k: json.dumps(asdict(g), allow_nan=False, sort_keys=True) for k, g in games.items()}

    header = None
    session = None
    proof = None
    case_scopes = {}
    by_key = {}
    for tag, report in zip(names, items):
        if type(report) is not dict:
            raise ValueError(f"{tag} must be an object")
        extra = _EVIDENCE_KEYS if _EVIDENCE_KEYS & set(report) else frozenset()
        if custom_mode:
            if "custom_profile" not in report:
                raise ValueError(f"{tag} is not a custom profile report (missing custom_profile)")
            _require_dict(report, _CUSTOM_TOP_KEYS | extra, tag)
            if report["custom_profile"] is not True:
                raise ValueError(f"{tag}.custom_profile must be true")
        else:
            if "custom_profile" in report:
                raise ValueError(f"{tag} is a custom profile report; pass matching --rules and --openings")
            _require_dict(report, _TOP_KEYS | extra, tag)
        if type(report["schema"]) is not str or report["schema"] != SCHEMA:
            raise ValueError(f"{tag}.schema must be {SCHEMA!r}")
        if report["limit_s"] is not None:
            raise ValueError(f"{tag}.limit_s must be null (truncated shards are not allowed)")
        combined = report["combined"]
        if type(combined) is not bool:
            raise ValueError(f"{tag}.combined must be a boolean")
        if custom_mode:
            if combined:
                raise ValueError(f"{tag}.combined must be false for custom profile reports")
            expected_rules, expected_openings = expected_custom
        else:
            expected_rules, expected_openings = _profile_digests(combined)
        match_rules = _require_hex64(report["match_rules"], f"{tag}.match_rules")
        openings_digest = _require_hex64(report["openings"], f"{tag}.openings")
        if match_rules != expected_rules:
            if custom_mode:
                raise ValueError(f"{tag}.match_rules does not match supplied --rules")
            raise ValueError(f"{tag}.match_rules does not match bundled profile for combined={combined}")
        if openings_digest != expected_openings:
            if custom_mode:
                raise ValueError(f"{tag}.openings does not match supplied --openings")
            raise ValueError(f"{tag}.openings does not match bundled profile for combined={combined}")
        shard_header = dict(
            platform=_require_text(report["platform"], f"{tag}.platform"),
            machine=_require_text(report["machine"], f"{tag}.machine"),
            python=_require_text(report["python"], f"{tag}.python"),
            library_sha256=_require_hex64(report["library_sha256"], f"{tag}.library_sha256"),
            seed=_require_int(report["seed"], f"{tag}.seed"),
            repeats=_require_int(report["repeats"], f"{tag}.repeats", minimum=0),
            combined=combined,
            match_rules=match_rules,
            openings=openings_digest,
        )
        shard_session = _validate_session(report["session"], f"{tag}.session")
        if header is None:
            header, session = shard_header, shard_session
        else:
            for field in _HEADER_KEYS:
                if shard_header[field] != header[field]:
                    raise ValueError(f"{tag}.{field} differs from {names[0]}.{field}")
            if shard_session != session:
                raise ValueError(f"{tag}.session differs from {names[0]}.session")

        rows = report["cases"]
        if type(rows) is not list or not rows:
            raise ValueError(f"{tag}.cases must be a non-empty list")
        shard_sum = {k: 0 for k in _CALL_ORDER}
        for idx, row in enumerate(rows):
            key, calls, clean_row = _validate_row(
                row, games, settings_json, header["repeats"], mirror, f"{tag}.cases[{idx}]"
            )
            if key in by_key:
                raise ValueError(f"{tag}.cases[{idx}] duplicates case entry {key!r}")
            by_key[key] = clean_row
            for k in _CALL_ORDER:
                shard_sum[k] += calls[k]

        shard_counts = _require_calls(report["counts"], f"{tag}.counts", require_core=True)
        if shard_counts != shard_sum:
            raise ValueError(f"{tag}.counts does not match sum of row calls")
        shared, scopes, phases = (_validate_evidence(report, shard_session, header["repeats"], tag)
                                  if extra else (None, {}, None))
        if proof is None:
            proof = (shared, phases)
        elif (shared, phases) != proof:
            raise ValueError(f"{tag} coverage evidence differs from {names[0]}")
        case_scopes.update(scopes)

    orientations = (False, True) if mirror else (False,)
    expected_keys = [(name, rev) for name in games for rev in orientations]
    missing = [key for key in expected_keys if key not in by_key]
    if missing:
        raise ValueError(f"missing required case entries: {missing}")

    merged_rows = [by_key[key] for key in expected_keys]
    total_counts = {k: sum(row["calls"][k] for row in merged_rows) for k in _CALL_ORDER}
    uncovered = [k for k in _CALL_ORDER if total_counts[k] <= 0]
    if uncovered:
        raise ValueError(f"merged suite must exercise all native kernels, zero counts for: {uncovered}")

    merged = dict(
        schema=SCHEMA,
        platform=header["platform"],
        machine=header["machine"],
        python=header["python"],
        library_sha256=header["library_sha256"],
        seed=header["seed"],
        limit_s=None,
        repeats=header["repeats"],
        combined=header["combined"],
        match_rules=header["match_rules"],
        openings=header["openings"],
        counts=total_counts,
        cases=merged_rows,
        session=session,
    )
    if custom_mode:
        merged["custom_profile"] = True
    shared, phases = proof
    if shared is not None:
        order = [(*key, phase) for key in expected_keys for phase in ("trace", "timing")]
        merged.update(shared, coverage=[case_scopes[k] for k in order if k in case_scopes] + phases)
        merged["status"], merged["problems"] = evidence.verdict(
            merged["coverage"], shared["library"], shared["required"])
    return merged


def join_files(paths, *, mirror: bool = True, rules=None, openings=None) -> dict:
    """Load, validate, and merge shard JSON files."""
    if (rules is None) != (openings is None):
        raise ValueError("--rules and --openings must be provided together")
    sources = [Path(p) for p in paths]
    if not sources:
        raise ValueError("at least one shard file is required")
    reports = [load_report(p) for p in sources]
    return join_reports(reports, mirror=mirror, labels=[str(p) for p in sources],
                        rules=rules, openings=openings)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("shards", nargs="+", type=Path, help="shard JSON files from sim.native_check")
    parser.add_argument("--no-mirror", action="store_true",
                        help="expect reverse=False only instead of both orientations")
    parser.add_argument("--rules", type=Path,
                        help="external sim.rules.v1 JSON file for custom profile shards (requires --openings)")
    parser.add_argument("--openings", type=Path,
                        help="external sim.openings.v1 JSON file for custom profile shards (requires --rules)")
    parser.add_argument("--output", type=Path, help="write a new merged JSON report")
    args = parser.parse_args(argv)
    if (args.rules is None) != (args.openings is None):
        parser.error("--rules and --openings must be provided together")
    if args.output and (args.output.exists() or args.output.is_symlink()):
        parser.error("output already exists")
    try:
        result = join_files(args.shards, mirror=not args.no_mirror,
                            rules=args.rules, openings=args.openings)
        data = json.dumps(result, allow_nan=False, indent=2, sort_keys=True)
        if args.output:
            with args.output.open("x", encoding="utf-8", newline="\n") as out:
                out.write(data + "\n")
        else:
            print(data)
    except (OSError, UnicodeDecodeError, ValueError, TypeError) as exc:
        parser.error(str(exc))
    status = result.get("status")
    if status is None:
        print("These older shards carry no per-phase coverage, so the merge does not prove any.",
              file=sys.stderr)
        return 0
    print(f"Result: {status}", *result["problems"], sep="\n  ", file=sys.stderr)
    return 0 if status in ("pass", "partial") else native_check.INCOMPLETE


if __name__ == "__main__":
    sys.exit(main())
