"""Offline tests for sim.native_join using small synthetic shard fixtures.

No dynamic libraries are loaded and no full simulations are executed.
"""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import ctypes
from dataclasses import asdict
from functools import lru_cache
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sim import match, native_check
from sim.native import current
from sim.native_join import join_files, join_reports, load_report, main
from sim.rules import Rules, digest


def _hex(tag: str) -> str:
    return sha256(tag.encode("utf-8")).hexdigest()


@lru_cache(maxsize=4)
def _profile(combined: bool) -> tuple[str, str]:
    cfg = native_check.inputs(combined)
    rules = (cfg.get("rules") or Rules.load()).fingerprint
    book = digest(cfg.get("book") or match.openings())
    return rules, book


@lru_cache(maxsize=16)
def _settings_template(name: str) -> str:
    return json.dumps(asdict(native_check.cases()[name]), allow_nan=False)


def _settings_json_obj(name: str) -> dict:
    return json.loads(_settings_template(name))


def _make_row(name: str, reverse: bool, *, calls=None, repeats: int = 0, ticks: int = 12) -> dict:
    call_map = dict(visible=15, straight=4, route=2, advance=10)
    if calls is not None:
        call_map.update(calls)
    tag = f"{name}:{reverse}"
    final = _hex(f"final:{tag}")
    row = dict(
        case=name,
        reverse=reverse,
        settings=_settings_json_obj(name),
        ticks=ticks,
        trace=_hex(f"trace:{tag}"),
        calls=call_map,
        final=final,
        summary=_hex(f"summary:{tag}"),
    )
    if repeats:
        py_samples = [0.25 + 0.01 * i for i in range(repeats)]
        nat_samples = [0.10 + 0.005 * i for i in range(repeats)]
        row["timing"] = dict(
            ticks=ticks,
            final=final,
            calls=dict(call_map),
            seconds={"python": py_samples, "native": nat_samples},
            median_speedup=round(median(py_samples) / median(nat_samples), 4),
        )
    return row


def _make_shard(rows: list[dict], *, combined: bool = False, seed: int = 77,
                repeats: int = 0, platform: str = "Linux", machine: str = "x86_64",
                python: str = "3.11.9", library_sha256: str | None = None,
                limit_s=None, session: dict | None = None) -> dict:
    rules_fp, openings_fp = _profile(combined)
    counts = {k: sum(r["calls"][k] for r in rows) for k in ("visible", "straight", "route", "advance")}
    if session is None:
        session = dict(
            ticks=114,
            checkpoint=_hex(f"session:{seed}:{combined}"),
            calls=dict(visible=14, straight=2, route=0, advance=14),
        )
    return dict(
        schema="sim.native-check.v1",
        platform=platform,
        machine=machine,
        python=python,
        library_sha256=library_sha256 or _hex("libaoes_native"),
        seed=seed,
        limit_s=limit_s,
        repeats=repeats,
        combined=combined,
        match_rules=rules_fp,
        openings=openings_fp,
        counts=counts,
        cases=rows,
        session=session,
    )


def _split_shards(*, combined: bool = False, repeats: int = 0, mirror: bool = True,
                  zero_route_first: bool = True, seed: int = 77) -> list[dict]:
    names = list(native_check.cases())
    groups = [names[0:2], names[2:5], names[5:]]
    orientations = (False, True) if mirror else (False,)
    shards = []
    for idx, group in enumerate(groups):
        rows = []
        # Deliberately shuffle group/orientation order to verify canonical sorting.
        for name in reversed(group):
            for rev in reversed(orientations):
                calls = dict(visible=10 + idx, straight=0 if (zero_route_first and idx == 0) else 3,
                             route=0 if (zero_route_first and idx == 0) else 2, advance=8 + idx)
                rows.append(_make_row(name, rev, calls=calls, repeats=repeats))
        shards.append(_make_shard(rows, combined=combined, repeats=repeats, seed=seed))
    return list(reversed(shards))


def _write_json(path: Path, data: dict) -> Path:
    path.write_text(json.dumps(data, allow_nan=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


class NativeJoinTests(unittest.TestCase):
    def test_join_mirrored_default_matches_single_run_and_never_loads_cdll(self):
        shards = _split_shards(combined=False, repeats=0, mirror=True, zero_route_first=True)
        # Confirm one shard truly has zero route and straight calls.
        self.assertTrue(any(s["counts"]["route"] == 0 and s["counts"]["straight"] == 0 for s in shards))

        with patch.object(ctypes, "CDLL", side_effect=AssertionError("must not load native library")):
            merged = join_reports(shards)
        self.assertIsNone(current())

        expected_order = [(name, rev) for name in native_check.cases() for rev in (False, True)]
        self.assertEqual([(r["case"], r["reverse"]) for r in merged["cases"]], expected_order)
        self.assertEqual(merged["schema"], "sim.native-check.v1")
        self.assertIsNone(merged["limit_s"])
        self.assertFalse(merged["combined"])
        self.assertEqual(merged["repeats"], 0)
        for k in ("visible", "straight", "route", "advance"):
            self.assertEqual(merged["counts"][k], sum(r["calls"][k] for r in merged["cases"]))
            self.assertGreater(merged["counts"][k], 0)

        # Build the equivalent single-run report from the same sorted rows and verify exact JSON equality.
        single = _make_shard(deepcopy(merged["cases"]), combined=False, repeats=0)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            part_paths = [_write_json(root / f"part{i}.json", s) for i, s in enumerate(shards)]
            out_path = root / "merged.json"
            main([*(str(p) for p in part_paths), "--output", str(out_path)])
            expected_text = json.dumps(single, allow_nan=False, indent=2, sort_keys=True) + "\n"
            self.assertEqual(out_path.read_text(encoding="utf-8"), expected_text)

    def test_join_combined_with_timing_and_cli_module_entry(self):
        shards = _split_shards(combined=True, repeats=3, mirror=True, zero_route_first=True, seed=99)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            parts = [_write_json(root / f"c{i}.json", s) for i, s in enumerate(shards)]
            out_path = root / "combined_merged.json"
            proc = subprocess.run(
                [sys.executable, "-E", "-S", "-B", "-m", "sim.native_join",
                 *(str(p) for p in parts), "--output", str(out_path)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            merged = load_report(out_path)
            self.assertTrue(merged["combined"])
            self.assertEqual(merged["repeats"], 3)
            self.assertEqual(merged["seed"], 99)
            self.assertEqual(len(merged["cases"]), len(native_check.cases()) * 2)
            for row in merged["cases"]:
                self.assertEqual(len(row["timing"]["seconds"]["python"]), 3)
                self.assertEqual(len(row["timing"]["seconds"]["native"]), 3)

    def test_join_no_mirror_mode(self):
        shards = _split_shards(mirror=False)
        merged = join_reports(shards, mirror=False)
        expected_order = [(name, False) for name in native_check.cases()]
        self.assertEqual([(r["case"], r["reverse"]) for r in merged["cases"]], expected_order)

        # Default mirror=True rejects non-mirrored shards as missing reverse=True.
        with self.assertRaisesRegex(ValueError, "missing required case entries"):
            join_reports(shards)

        # mirror=False rejects reverse=True rows.
        mirrored = _split_shards(mirror=True)
        with self.assertRaisesRegex(ValueError, "reverse=True is not allowed"):
            join_reports(mirrored, mirror=False)

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            parts = [_write_json(root / f"nm{i}.json", s) for i, s in enumerate(shards)]
            out_path = root / "no_mirror.json"
            main([*(str(p) for p in parts), "--no-mirror", "--output", str(out_path)])
            self.assertEqual(load_report(out_path), merged)

    def test_cli_stdout_and_refuse_overwrite(self):
        shards = _split_shards()
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            parts = [_write_json(root / f"p{i}.json", s) for i, s in enumerate(shards)]
            buf = StringIO()
            with redirect_stdout(buf):
                main([str(p) for p in parts])
            parsed = json.loads(buf.getvalue())
            self.assertEqual(parsed, join_files(parts))

            existing = root / "exists.json"
            existing.write_text("keep\n", encoding="utf-8")
            err = StringIO()
            with redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
                main([*(str(p) for p in parts), "--output", str(existing)])
            self.assertEqual(ctx.exception.code, 2)
            self.assertEqual(existing.read_text(encoding="utf-8"), "keep\n")

            # Failed validation must not create the output file.
            out_new = root / "should_not_exist.json"
            err = StringIO()
            with redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
                main([str(parts[0]), "--output", str(out_new)])
            self.assertEqual(ctx.exception.code, 2)
            self.assertFalse(out_new.exists())

    def test_output_isolated_from_input_mutation(self):
        shards = _split_shards()
        merged = join_reports(shards)
        shards[0]["cases"][0]["calls"]["visible"] = 999999
        shards[0]["session"]["ticks"] = 1
        self.assertNotEqual(merged["session"]["ticks"], 1)
        self.assertTrue(all(r["calls"]["visible"] != 999999 for r in merged["cases"]))

    def test_reject_empty_inputs_and_empty_shard(self):
        with self.assertRaisesRegex(ValueError, "at least one shard"):
            join_reports([])
        with self.assertRaisesRegex(ValueError, "at least one shard"):
            join_files([])

        shards = _split_shards()
        empty_shard = _make_shard([])
        empty_shard["counts"] = dict(visible=1, straight=1, route=1, advance=1)
        with self.assertRaisesRegex(ValueError, "non-empty list"):
            join_reports([*shards, empty_shard])

    def test_reject_duplicates_and_missing(self):
        # Cross-shard duplicate.
        shards = _split_shards()
        extra_row = deepcopy(shards[0]["cases"][0])
        dup_shard = _make_shard([extra_row])
        with self.assertRaisesRegex(ValueError, "duplicates case entry"):
            join_reports([*shards, dup_shard])

        # Intra-shard duplicate.
        shards = _split_shards()
        row0 = deepcopy(shards[0]["cases"][0])
        shards[0]["cases"].append(row0)
        for k in shards[0]["counts"]:
            shards[0]["counts"][k] += row0["calls"][k]
        with self.assertRaisesRegex(ValueError, "duplicates case entry"):
            join_reports(shards)

        # Missing a single orientation.
        shards = _split_shards()
        dropped = shards[0]["cases"].pop()
        for k in shards[0]["counts"]:
            shards[0]["counts"][k] -= dropped["calls"][k]
        with self.assertRaisesRegex(ValueError, "missing required case entries"):
            join_reports(shards)

        # Missing an entire shard / case.
        shards = _split_shards()
        with self.assertRaisesRegex(ValueError, "missing required case entries"):
            join_reports(shards[:-1])

    def test_reject_truncated_shards(self):
        for bad_limit in (90, 0, False, "90"):
            shards = _split_shards()
            shards[1]["limit_s"] = bad_limit
            with self.subTest(limit_s=bad_limit):
                with self.assertRaisesRegex(ValueError, "limit_s must be null"):
                    join_reports(shards)

    def test_reject_wrong_config_and_profile_mixing(self):
        # Mixing default and combined shards.
        default_shards = _split_shards(combined=False)
        combined_shards = _split_shards(combined=True)
        with self.assertRaisesRegex(ValueError, "combined differs"):
            join_reports([default_shards[0], combined_shards[1], combined_shards[2]])

        # Wrong match_rules / openings for declared combined flag.
        shards = _split_shards(combined=False)
        comb_rules, comb_book = _profile(True)
        shards[0]["match_rules"] = comb_rules
        with self.assertRaisesRegex(ValueError, "match_rules does not match"):
            join_reports(shards)

        shards = _split_shards(combined=False)
        shards[0]["openings"] = comb_book
        with self.assertRaisesRegex(ValueError, "openings does not match"):
            join_reports(shards)

        # Unknown case name.
        shards = _split_shards()
        shards[0]["cases"][0]["case"] = "unknown_case"
        with self.assertRaisesRegex(ValueError, "not a known native_check case"):
            join_reports(shards)

        # Wrong settings value and wrong numeric type (int vs float).
        shards = _split_shards()
        shards[0]["cases"][0]["settings"]["limit_s"] = 120
        with self.assertRaisesRegex(ValueError, "settings does not match"):
            join_reports(shards)

        shards = _split_shards()
        choke_row = next(r for s in shards for r in s["cases"] if r["case"] == "choke")
        choke_row["settings"]["interval"] = 1  # Arena.interval is 1.0 (float), not 1 (int)
        with self.assertRaisesRegex(ValueError, "settings does not match"):
            join_reports(shards)

        # Wrong schema and extra/missing top-level keys.
        shards = _split_shards()
        shards[0]["schema"] = "sim.native-check.v2"
        with self.assertRaisesRegex(ValueError, "schema must be"):
            join_reports(shards)

        shards = _split_shards()
        shards[0]["extra_key"] = 1
        with self.assertRaisesRegex(ValueError, "keys mismatch"):
            join_reports(shards)

    def test_reject_header_and_session_mismatches(self):
        for field, value in (
            ("platform", "Windows"),
            ("machine", "arm64"),
            ("python", "3.12.1"),
            ("library_sha256", _hex("different_lib")),
            ("seed", 78),
        ):
            shards = _split_shards()
            shards[1][field] = value
            with self.subTest(field=field):
                with self.assertRaisesRegex(ValueError, f"{field} differs"):
                    join_reports(shards)

        # Session checkpoint, ticks, and calls mismatches.
        for mutate in (
            lambda s: s.__setitem__("ticks", 120),
            lambda s: s.__setitem__("checkpoint", _hex("other_checkpoint")),
            lambda s: s["calls"].__setitem__("visible", 99),
        ):
            shards = _split_shards()
            mutate(shards[1]["session"])
            with self.assertRaisesRegex(ValueError, "session differs"):
                join_reports(shards)

        # Invalid session contents.
        for mutate in (
            lambda s: s.__setitem__("ticks", 0),
            lambda s: s.__setitem__("ticks", 601),
            lambda s: s.__setitem__("checkpoint", "not-hex"),
            lambda s: s["calls"].__setitem__("visible", 0),
            lambda s: s["calls"].__setitem__("advance", 0),
        ):
            shards = _split_shards()
            for sh in shards:
                mutate(sh["session"])
            with self.assertRaises(ValueError):
                join_reports(shards)

    def test_reject_forged_counts_and_missing_kernel_coverage(self):
        # Forged shard counts != sum of row calls.
        shards = _split_shards()
        shards[0]["counts"]["route"] += 1
        with self.assertRaisesRegex(ValueError, "counts does not match sum of row calls"):
            join_reports(shards)

        # Zero visible or zero advance in a row.
        for key in ("visible", "advance"):
            shards = _split_shards()
            row = shards[0]["cases"][0]
            shards[0]["counts"][key] -= row["calls"][key]
            row["calls"][key] = 0
            with self.subTest(zero_row_key=key):
                with self.assertRaisesRegex(ValueError, "sight and movement"):
                    join_reports(shards)

        # Full merged suite missing route or straight coverage across all shards.
        for key in ("route", "straight"):
            shards = _split_shards()
            for sh in shards:
                for row in sh["cases"]:
                    row["calls"][key] = 0
                sh["counts"][key] = 0
            with self.subTest(zero_suite_key=key):
                with self.assertRaisesRegex(ValueError, "zero counts"):
                    join_reports(shards)

        # Extra or missing key in counts/calls.
        shards = _split_shards()
        shards[0]["counts"]["extra"] = 1
        with self.assertRaisesRegex(ValueError, "keys mismatch"):
            join_reports(shards)

    def test_reject_timing_inconsistencies(self):
        # Repeats mismatch across shards.
        s0 = _split_shards(repeats=0)
        s2 = _split_shards(repeats=2)
        with self.assertRaisesRegex(ValueError, "repeats differs"):
            join_reports([s0[0], s2[1], s2[2]])

        s3 = _split_shards(repeats=3)
        with self.assertRaisesRegex(ValueError, "repeats differs"):
            join_reports([s2[0], s3[1], s3[2]])

        # Timing present when repeats == 0.
        shards = _split_shards(repeats=0)
        shards[0]["cases"][0]["timing"] = _make_row("choke", False, repeats=1)["timing"]
        with self.assertRaisesRegex(ValueError, "keys mismatch"):
            join_reports(shards)

        # Timing missing when repeats > 0.
        shards = _split_shards(repeats=2)
        del shards[0]["cases"][0]["timing"]
        with self.assertRaisesRegex(ValueError, "keys mismatch"):
            join_reports(shards)

        # Wrong sample length.
        shards = _split_shards(repeats=2)
        shards[0]["cases"][0]["timing"]["seconds"]["native"].append(0.12)
        with self.assertRaisesRegex(ValueError, "list of length 2"):
            join_reports(shards)

        # Forged median_speedup, mismatched ticks/final, non-positive sample, zero timing calls.
        for desc, mutate in (
            ("bad_speedup", lambda t: t.__setitem__("median_speedup", 9.9999)),
            ("bad_ticks", lambda t: t.__setitem__("ticks", t["ticks"] + 1)),
            ("bad_final", lambda t: t.__setitem__("final", _hex("wrong_final"))),
            ("zero_sample", lambda t: t["seconds"]["native"].__setitem__(0, 0.0)),
            ("neg_sample", lambda t: t["seconds"]["python"].__setitem__(0, -0.1)),
            ("bool_sample", lambda t: t["seconds"]["python"].__setitem__(0, True)),
            ("nan_speedup", lambda t: t.__setitem__("median_speedup", float("nan"))),
            ("zero_timing_calls", lambda t: t["calls"].__setitem__("advance", 0)),
        ):
            shards = _split_shards(repeats=2)
            mutate(shards[0]["cases"][0]["timing"])
            with self.subTest(desc=desc):
                with self.assertRaises(ValueError):
                    join_reports(shards)

    def test_reject_invalid_values_and_malformed_json_files(self):
        # Type confusion and invalid bounds in Python dicts.
        cases_to_fail = [
            ("bool_seed", lambda ss: [s.__setitem__("seed", True) for s in ss]),
            ("float_seed", lambda ss: [s.__setitem__("seed", 77.0) for s in ss]),
            ("neg_repeats", lambda ss: [s.__setitem__("repeats", -1) for s in ss]),
            ("int_combined", lambda ss: [s.__setitem__("combined", 0) for s in ss]),
            ("empty_platform", lambda ss: [s.__setitem__("platform", "  ") for s in ss]),
            ("upper_sha", lambda ss: [s.__setitem__("library_sha256", "A" * 64) for s in ss]),
            ("short_sha", lambda ss: [s.__setitem__("library_sha256", "a" * 63) for s in ss]),
            ("int_reverse", lambda ss: ss[0]["cases"][0].__setitem__("reverse", 0)),
            ("bool_ticks", lambda ss: ss[0]["cases"][0].__setitem__("ticks", True)),
            ("zero_ticks", lambda ss: ss[0]["cases"][0].__setitem__("ticks", 0)),
            ("excess_ticks", lambda ss: next(
                r for s in ss for r in s["cases"] if r["case"] == "choke"
            ).__setitem__("ticks", 721)),
            ("bad_trace_hex", lambda ss: ss[0]["cases"][0].__setitem__("trace", "z" * 64)),
            ("neg_calls", lambda ss: (
                ss[0]["cases"][0]["calls"].__setitem__("route", -1),
                ss[0]["counts"].__setitem__("route", -1),
            )),
            ("bool_calls", lambda ss: (
                ss[0]["cases"][0]["calls"].__setitem__("route", True),
                ss[0]["counts"].__setitem__("route", True),
            )),
        ]
        for desc, mutate in cases_to_fail:
            shards = _split_shards()
            mutate(shards)
            with self.subTest(desc=desc):
                with self.assertRaises(ValueError):
                    join_reports(shards)

        # Invalid mirror argument type.
        with self.assertRaises(TypeError):
            join_reports(_split_shards(), mirror="yes")

        # File-level rejections: duplicate JSON keys, NaN/Infinity, non-object root, directory, missing.
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            dup_json = root / "dup.json"
            dup_json.write_text('{"schema": "a", "schema": "sim.native-check.v1"}\n', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "duplicate JSON key"):
                load_report(dup_json)

            nan_json = root / "nan.json"
            nan_json.write_text('{"x": NaN}\n', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "invalid JSON constant"):
                load_report(nan_json)

            inf_json = root / "inf.json"
            inf_json.write_text('{"x": Infinity}\n', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "invalid JSON constant"):
                load_report(inf_json)

            list_json = root / "list.json"
            list_json.write_text("[]\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "must be an object"):
                load_report(list_json)

            with self.assertRaisesRegex(ValueError, "regular file"):
                load_report(root)

            with self.assertRaisesRegex(ValueError, "regular file"):
                load_report(root / "missing.json")

            bad_syntax = root / "bad.json"
            bad_syntax.write_text("{not-json\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_report(bad_syntax)

            bad_utf8 = root / "bad_utf8.json"
            bad_utf8.write_bytes(b"\xff\xfe")
            err = StringIO()
            with redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
                main([str(bad_utf8)])
            self.assertEqual(ctx.exception.code, 2)

            # Same shard file passed twice on CLI is rejected as duplicate.
            one_shard = _write_json(root / "one.json", _split_shards()[0])
            err = StringIO()
            with redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
                main([str(one_shard), str(one_shard)])
            self.assertEqual(ctx.exception.code, 2)
            self.assertIn("duplicates case entry", err.getvalue())


if __name__ == "__main__":
    unittest.main()
