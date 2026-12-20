"""Offline tests for paired external --rules and --openings in native_check and native_join.

Uses standard-library synthetic profiles and mocked native kernels only.
Real ctypes.CDLL is never called so no untrusted/missing/fake dynamic libraries
are loaded and no OS loader dialogs can occur.
"""
from __future__ import annotations

from contextlib import contextmanager, redirect_stderr, redirect_stdout
from copy import deepcopy
import ctypes
from dataclasses import asdict
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sim import combat, match, native as sim_native, native_check, native_join
from sim.native import current
from sim.native import engine as native_engine
from sim.rules import Rules, digest

SIM_DIR = Path(native_check.__file__).resolve().parent
SECRET_LABEL = "SYNTH_SECRET_LABEL_9173"
SECRET_DIR_TAG = "private_profile_dir_8241"
SECRET_RULES_TAG = "custom_rules_secret_5501.json"
SECRET_OPENINGS_TAG = "custom_openings_secret_6602.json"


def _hex(tag: str) -> str:
    return sha256(tag.encode("utf-8")).hexdigest()


def _write_json(path: Path, data: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, allow_nan=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def _make_profiles(root: Path) -> dict[str, Path]:
    """Synthesize paired external rules/openings using stdlib + bundled reference templates."""
    secret_dir = root / SECRET_DIR_TAG
    openings_base = json.loads((SIM_DIR / "openings.json").read_text(encoding="utf-8"))

    # Two distinct rules files that intentionally share the EXACT same label.
    rules_a = {
        "schema": "sim.rules.v1",
        "label": SECRET_LABEL,
        "extends": "reference",
        "rates": {"food": 0.41},
        "types": {"villager": {"hp": 29}},
    }
    rules_b_same_label = {
        "schema": "sim.rules.v1",
        "label": SECRET_LABEL,
        "extends": "reference",
        "rates": {"food": 0.44},
        "types": {"villager": {"hp": 33}},
    }

    openings_a = deepcopy(openings_base)
    openings_a["stock"] = [245, 215, 115, 155]
    openings_a["site_variation"] = 0.05

    openings_b = deepcopy(openings_base)
    openings_b["stock"] = [265, 225, 125, 165]
    openings_b["site_variation"] = 0.06

    return {
        "rules_a": _write_json(secret_dir / SECRET_RULES_TAG, rules_a),
        "rules_b": _write_json(secret_dir / "custom_rules_same_label_alt.json", rules_b_same_label),
        "openings_a": _write_json(secret_dir / SECRET_OPENINGS_TAG, openings_a),
        "openings_b": _write_json(secret_dir / "custom_openings_alt.json", openings_b),
    }


class _MockNativeAPI:
    """In-process reference-equivalent mock for NativeAPI without loading any shared library."""

    def __init__(self, path: str):
        self.path = path
        self._calls = {"visible": 0, "straight": 0, "route": 0, "advance": 0}

    @property
    def calls(self) -> dict[str, int]:
        return dict(self._calls)

    def visible(self, watches, points, seats: int) -> bytearray:
        w = list(watches)
        p = list(points)
        n_pts = len(p) // 2
        out = bytearray(seats * n_pts)
        for wi in range(0, len(w), 4):
            seat = int(w[wi])
            wx, wy, rad = w[wi + 1], w[wi + 2], w[wi + 3]
            r2 = rad * rad
            base = seat * n_pts
            for pi in range(n_pts):
                dx = p[pi * 2] - wx
                dy = p[pi * 2 + 1] - wy
                if dx * dx + dy * dy <= r2:
                    out[base + pi] = 1
        self._calls["visible"] += 1
        return out

    def straight(self, grid, a, b, medium: str) -> bool:
        token = sim_native._CURRENT.set(None)
        try:
            result = grid.straight(a, b, medium)
        finally:
            sim_native._CURRENT.reset(token)
        self._calls["straight"] += 1
        return result

    def route(self, grid, start, end, medium: str, radius, facing: int = 1):
        token = sim_native._CURRENT.set(None)
        try:
            result = grid.route(start, end, medium, radius, facing)
        finally:
            sim_native._CURRENT.reset(token)
        self._calls["route"] += 1
        return result


def _mock_steering(api, w, moves, sidestep):
    token = sim_native._CURRENT.set(None)
    try:
        changes = combat._steering(w, moves, sidestep)
    finally:
        sim_native._CURRENT.reset(token)
    api._calls["advance"] += 1
    return changes


@contextmanager
def _mock_native_runtime():
    """Block ctypes.CDLL and back use_native() with the exact reference mock."""
    def fake_load(path):
        return _MockNativeAPI(sim_native._validate_path(path))

    with (
        patch.object(ctypes, "CDLL", side_effect=AssertionError("must never load real CDLL")),
        patch.object(sim_native, "_load_native", side_effect=fake_load),
        patch.object(native_engine, "steering", side_effect=_mock_steering),
    ):
        yield


def _make_fake_lib_file(root: Path) -> Path:
    lib = root / "trusted_mock_native_lib.bin"
    lib.write_bytes(b"synthetic-offline-native-fixture-v1")
    return lib.resolve()


def _make_row(name: str, reverse: bool, *, calls=None, repeats: int = 0, ticks: int = 12) -> dict:
    call_map = dict(visible=16, straight=4, route=2, advance=10)
    if calls is not None:
        call_map.update(calls)
    tag = f"{name}:{reverse}"
    final = _hex(f"final:{tag}")
    row = dict(
        case=name,
        reverse=reverse,
        settings=json.loads(json.dumps(asdict(native_check.cases()[name]), allow_nan=False)),
        ticks=ticks,
        trace=_hex(f"trace:{tag}"),
        calls=call_map,
        final=final,
        summary=_hex(f"summary:{tag}"),
    )
    if repeats:
        py_s = [0.24 + 0.01 * i for i in range(repeats)]
        nat_s = [0.11 + 0.005 * i for i in range(repeats)]
        row["timing"] = dict(
            ticks=ticks,
            final=final,
            calls=dict(call_map),
            seconds={"python": py_s, "native": nat_s},
            median_speedup=round(median(py_s) / median(nat_s), 4),
        )
    return row


def _make_shard(rows: list[dict], *, combined: bool = False, rules_fp: str | None = None,
                openings_fp: str | None = None, custom_profile: bool = False,
                seed: int = 77, repeats: int = 0) -> dict:
    if rules_fp is None or openings_fp is None:
        cfg = native_check.inputs(combined)
        rules_fp = rules_fp or (cfg.get("rules") or Rules.load()).fingerprint
        openings_fp = openings_fp or digest(cfg.get("book") or match.openings())
    counts = {k: sum(r["calls"][k] for r in rows) for k in ("visible", "straight", "route", "advance")}
    shard = dict(
        schema="sim.native-check.v1",
        platform="Linux",
        machine="x86_64",
        python="3.11.9",
        library_sha256=_hex("mock_native_library"),
        seed=seed,
        limit_s=None,
        repeats=repeats,
        combined=combined,
        match_rules=rules_fp,
        openings=openings_fp,
        counts=counts,
        cases=rows,
        session=dict(
            ticks=114,
            checkpoint=_hex(f"session:{seed}:{combined}:{custom_profile}:{rules_fp}:{openings_fp}"),
            calls=dict(visible=18, straight=2, route=1, advance=14),
        ),
    )
    if custom_profile:
        shard["custom_profile"] = True
    return shard


def _split_shards(*, combined: bool = False, rules_fp: str | None = None,
                  openings_fp: str | None = None, custom_profile: bool = False,
                  mirror: bool = True, repeats: int = 0, seed: int = 77) -> list[dict]:
    names = list(native_check.cases())
    groups = [names[0:3], names[3:6], names[6:]]
    orientations = (False, True) if mirror else (False,)
    shards = []
    for idx, group in enumerate(groups):
        rows = []
        for name in reversed(group):
            for rev in reversed(orientations):
                calls = dict(
                    visible=12 + idx,
                    straight=0 if idx == 0 else 3,
                    route=0 if idx == 0 else 2,
                    advance=9 + idx,
                )
                rows.append(_make_row(name, rev, calls=calls, repeats=repeats))
        shards.append(_make_shard(
            rows, combined=combined, rules_fp=rules_fp, openings_fp=openings_fp,
            custom_profile=custom_profile, seed=seed, repeats=repeats,
        ))
    return list(reversed(shards))


def _assert_no_private_leak(case: unittest.TestCase, report_text: str, *forbidden: str) -> None:
    for token in forbidden:
        case.assertNotIn(token, report_text)


class NativeCheckProfileTests(unittest.TestCase):
    def test_mutually_exclusive_and_missing_pair_rejected(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            p = _make_profiles(root)
            lib = _make_fake_lib_file(root)
            out = root / "should_not_exist.json"

            with patch.object(ctypes, "CDLL", side_effect=AssertionError("must never load CDLL")):
                for args in (
                    (True, p["rules_a"], p["openings_a"]),
                    (True, p["rules_a"], None),
                    (True, None, p["openings_a"]),
                    (False, p["rules_a"], None),
                    (False, None, p["openings_a"]),
                ):
                    with self.subTest(inputs_args=args):
                        with self.assertRaises(ValueError):
                            native_check.inputs(*args)

                for cli_args in (
                    [str(lib), "--combined", "--rules", str(p["rules_a"]), "--openings", str(p["openings_a"]), "--output", str(out)],
                    [str(lib), "--combined", "--rules", str(p["rules_a"]), "--output", str(out)],
                    [str(lib), "--combined", "--openings", str(p["openings_a"]), "--output", str(out)],
                    [str(lib), "--rules", str(p["rules_a"]), "--output", str(out)],
                    [str(lib), "--openings", str(p["openings_a"]), "--output", str(out)],
                ):
                    with self.subTest(cli_args=cli_args):
                        err = StringIO()
                        with redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
                            native_check.main(cli_args)
                        self.assertEqual(ctx.exception.code, 2)
                        self.assertFalse(out.exists())

    def test_loading_failures_never_fallback_silently(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            p = _make_profiles(root)
            lib = _make_fake_lib_file(root)

            missing = root / "does_not_exist.json"
            bad_json = root / "bad.json"
            bad_json.write_text("{broken\n", encoding="utf-8")
            dup_json = root / "dup.json"
            dup_json.write_text('{"schema": "sim.rules.v1", "schema": "sim.rules.v1"}\n', encoding="utf-8")
            nan_json = root / "nan.json"
            nan_json.write_text('{"schema": "sim.openings.v1", "site_variation": NaN}\n', encoding="utf-8")
            bad_utf8 = root / "bad_utf8.json"
            bad_utf8.write_bytes(b"\xff\xfe")
            list_json = root / "list.json"
            list_json.write_text("[]\n", encoding="utf-8")
            base_openings = json.loads(p["openings_a"].read_text(encoding="utf-8"))
            bad_openings = _write_json(root / "bad_openings.json", {
                **base_openings,
                "worker": "nonexistent_unit_type",
            })
            bad_depots = _write_json(root / "bad_depots.json", {
                **base_openings,
                "depots": ["not", "a", "mapping"],
            })
            missing_plan = _write_json(root / "missing_rush.json", {
                **base_openings,
                "plans": {"balanced": base_openings["plans"]["balanced"]},
            })

            with patch.object(ctypes, "CDLL", side_effect=AssertionError("must never load CDLL")):
                for desc, r_arg, o_arg in (
                    ("missing_rules", missing, p["openings_a"]),
                    ("missing_openings", p["rules_a"], missing),
                    ("dir_rules", root, p["openings_a"]),
                    ("dir_openings", p["rules_a"], root),
                    ("empty_rules", "", p["openings_a"]),
                    ("empty_openings", p["rules_a"], ""),
                    ("bad_json_rules", bad_json, p["openings_a"]),
                    ("dup_keys_rules", dup_json, p["openings_a"]),
                    ("nan_openings", p["rules_a"], nan_json),
                    ("bad_utf8_rules", bad_utf8, p["openings_a"]),
                    ("list_openings", p["rules_a"], list_json),
                    ("wrong_schema_swapped", p["openings_a"], p["rules_a"]),
                    ("incompatible_unit", p["rules_a"], bad_openings),
                    ("non_mapping_depots", p["rules_a"], bad_depots),
                ):
                    with self.subTest(desc=desc):
                        with self.assertRaises((ValueError, UnicodeDecodeError)):
                            native_check.inputs(False, rules=r_arg, openings=o_arg)
                        err = StringIO()
                        with redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
                            native_check.main([
                                str(lib), "--case", "duel", "--seconds", "2",
                                "--rules", str(r_arg), "--openings", str(o_arg),
                            ])
                        self.assertEqual(ctx.exception.code, 2)

                # Missing strategy needed by selected Match case fails before running.
                err = StringIO()
                with redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
                    native_check.main([
                        str(lib), "--case", "duel", "--seconds", "2",
                        "--rules", str(p["rules_a"]), "--openings", str(missing_plan),
                    ])
                self.assertEqual(ctx.exception.code, 2)
                self.assertIn("rush", err.getvalue())

    def test_custom_run_keeps_arenas_replaces_match_and_session_and_omits_paths_and_labels(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            p = _make_profiles(root)
            lib = _make_fake_lib_file(root)

            def run_cli(case_names: tuple[str, ...], *extra_args: str) -> tuple[str, dict]:
                out = StringIO()
                err = StringIO()
                case_flags = [item for name in case_names for item in ("--case", name)]
                with _mock_native_runtime(), redirect_stdout(out), redirect_stderr(err):
                    native_check.main([
                        str(lib),
                        *case_flags,
                        "--seed", "77", "--seconds", "1",
                        *extra_args,
                    ])
                self.assertIsNone(current())
                text = out.getvalue()
                return text, json.loads(text)

            all_control = ("choke", "fleet", "mixed", "duel")
            _, default_report = run_cli(all_control)
            _, combined_report = run_cli(("duel",), "--combined")
            custom_text, custom_report = run_cli(
                all_control, "--rules", str(p["rules_a"]), "--openings", str(p["openings_a"]),
            )
            same_label_text, same_label_report = run_cli(
                ("duel",), "--rules", str(p["rules_b"]), "--openings", str(p["openings_a"]),
            )

            # Default & --combined preserve exact old report fields without custom_profile.
            self.assertNotIn("custom_profile", default_report)
            self.assertFalse(default_report["combined"])
            self.assertNotIn("custom_profile", combined_report)
            self.assertTrue(combined_report["combined"])

            # Custom report has explicit marker and records actual paired digests.
            self.assertIs(custom_report["custom_profile"], True)
            self.assertIs(custom_report["combined"], False)
            expected_rules_a = Rules.load(p["rules_a"]).fingerprint
            expected_openings_a = digest(match.openings(p["openings_a"]))
            self.assertEqual(custom_report["match_rules"], expected_rules_a)
            self.assertEqual(custom_report["openings"], expected_openings_a)

            # Same label, different rule parameter -> different match_rules digest & different session/match.
            expected_rules_b = Rules.load(p["rules_b"]).fingerprint
            self.assertNotEqual(expected_rules_a, expected_rules_b)
            self.assertEqual(same_label_report["match_rules"], expected_rules_b)
            self.assertEqual(same_label_report["openings"], expected_openings_a)
            self.assertNotEqual(custom_report["session"]["checkpoint"], same_label_report["session"]["checkpoint"])
            self.assertNotEqual(same_label_report["cases"][0]["final"],
                                {r["case"]: r for r in custom_report["cases"]}["duel"]["final"])

            # All three Arena cases remain identical control runs across default and custom profiles.
            by_case_default = {r["case"]: r for r in default_report["cases"]}
            by_case_custom = {r["case"]: r for r in custom_report["cases"]}
            for arena_name in ("choke", "fleet", "mixed"):
                for field in ("ticks", "trace", "final", "summary", "settings"):
                    self.assertEqual(by_case_custom[arena_name][field], by_case_default[arena_name][field])

            # Match case and resume session reflect the custom rules and openings.
            self.assertNotEqual(by_case_custom["duel"]["final"], by_case_default["duel"]["final"])
            self.assertNotEqual(custom_report["session"]["checkpoint"], default_report["session"]["checkpoint"])

            # Custom report must not leak user paths, rule label, or raw rules/openings text.
            for text in (custom_text, same_label_text):
                _assert_no_private_leak(
                    self, text,
                    SECRET_LABEL, SECRET_DIR_TAG, SECRET_RULES_TAG, SECRET_OPENINGS_TAG,
                    lib.name, str(root), "custom_rules_same_label_alt",
                    "sim.rules.v1", "sim.openings.v1", "site_variation", "town_center", "villager", "extends",
                )

            # Writing via --output succeeds once and refuses to overwrite an existing file.
            out_file = root / "custom_out.json"
            err = StringIO()
            with _mock_native_runtime(), redirect_stderr(err):
                native_check.main([
                    str(lib), "--case", "duel", "--seed", "77", "--seconds", "1",
                    "--rules", str(p["rules_a"]), "--openings", str(p["openings_a"]),
                    "--output", str(out_file),
                ])
            saved = out_file.read_text(encoding="utf-8")
            self.assertIs(json.loads(saved)["custom_profile"], True)
            _assert_no_private_leak(
                self, saved,
                SECRET_LABEL, SECRET_DIR_TAG, SECRET_RULES_TAG, SECRET_OPENINGS_TAG, str(root),
            )
            err = StringIO()
            with patch.object(ctypes, "CDLL", side_effect=AssertionError("must never load CDLL")):
                with redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
                    native_check.main([
                        str(lib), "--case", "duel", "--seed", "77", "--seconds", "2",
                        "--rules", str(p["rules_a"]), "--openings", str(p["openings_a"]),
                        "--output", str(out_file),
                    ])
            self.assertEqual(ctx.exception.code, 2)
            self.assertEqual(out_file.read_text(encoding="utf-8"), saved)

    def test_custom_resume_session_roundtrip_and_parameter_sensitivity(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            p = _make_profiles(root)
            lib = _make_fake_lib_file(root)
            cfg_a = native_check.inputs(False, rules=p["rules_a"], openings=p["openings_a"])
            cfg_b = native_check.inputs(False, rules=p["rules_b"], openings=p["openings_a"])

            with _mock_native_runtime():
                res_default = native_check.resume(lib, 77, {})
                res_a = native_check.resume(lib, 77, cfg_a)
                res_b = native_check.resume(lib, 77, cfg_b)

            for res in (res_default, res_a, res_b):
                self.assertGreater(res["ticks"], 0)
                self.assertGreater(res["calls"]["visible"], 0)
                self.assertGreater(res["calls"]["advance"], 0)
            self.assertEqual(len({res_default["checkpoint"], res_a["checkpoint"], res_b["checkpoint"]}), 3)


class NativeJoinProfileTests(unittest.TestCase):
    def test_join_custom_shards_and_no_mirror_and_timing(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            p = _make_profiles(root)
            rules_fp = Rules.load(p["rules_a"]).fingerprint
            openings_fp = digest(match.openings(p["openings_a"]))

            shards = _split_shards(
                combined=False, rules_fp=rules_fp, openings_fp=openings_fp,
                custom_profile=True, mirror=True, repeats=2, seed=83,
            )
            with patch.object(ctypes, "CDLL", side_effect=AssertionError("must never load CDLL")):
                merged = native_join.join_reports(shards, rules=p["rules_a"], openings=p["openings_a"])
            self.assertIs(merged["custom_profile"], True)
            self.assertIs(merged["combined"], False)
            self.assertEqual(merged["match_rules"], rules_fp)
            self.assertEqual(merged["openings"], openings_fp)
            self.assertEqual(len(merged["cases"]), len(native_check.cases()) * 2)

            part_paths = [_write_json(root / f"cpart{i}.json", s) for i, s in enumerate(shards)]
            out_path = root / "merged_custom.json"
            with patch.object(ctypes, "CDLL", side_effect=AssertionError("must never load CDLL")):
                native_join.main([
                    *(str(x) for x in part_paths),
                    "--rules", str(p["rules_a"]),
                    "--openings", str(p["openings_a"]),
                    "--output", str(out_path),
                ])
            raw_text = out_path.read_text(encoding="utf-8")
            self.assertEqual(json.loads(raw_text), merged)
            _assert_no_private_leak(
                self, raw_text,
                SECRET_LABEL, SECRET_DIR_TAG, SECRET_RULES_TAG, SECRET_OPENINGS_TAG, str(root),
            )

            # Non-mirrored custom shards with --no-mirror.
            nm_shards = _split_shards(
                combined=False, rules_fp=rules_fp, openings_fp=openings_fp,
                custom_profile=True, mirror=False,
            )
            nm_merged = native_join.join_reports(
                nm_shards, mirror=False, rules=p["rules_a"], openings=p["openings_a"],
            )
            self.assertIs(nm_merged["custom_profile"], True)
            self.assertEqual(len(nm_merged["cases"]), len(native_check.cases()))

    def test_original_two_default_profiles_merge_and_reject_mixing(self):
        default_shards = _split_shards(combined=False, custom_profile=False)
        combined_shards = _split_shards(combined=True, custom_profile=False)
        with patch.object(ctypes, "CDLL", side_effect=AssertionError("must never load CDLL")):
            merged_default = native_join.join_reports(default_shards)
            merged_combined = native_join.join_reports(combined_shards)
            self.assertNotIn("custom_profile", merged_default)
            self.assertFalse(merged_default["combined"])
            self.assertNotIn("custom_profile", merged_combined)
            self.assertTrue(merged_combined["combined"])
            with self.assertRaisesRegex(ValueError, "combined differs"):
                native_join.join_reports([default_shards[0], combined_shards[1], combined_shards[2]])

    def test_join_rejects_missing_input_and_invalid_profile_files(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            p = _make_profiles(root)
            rules_fp = Rules.load(p["rules_a"]).fingerprint
            openings_fp = digest(match.openings(p["openings_a"]))
            shards = _split_shards(rules_fp=rules_fp, openings_fp=openings_fp, custom_profile=True)
            parts = [_write_json(root / f"p{i}.json", s) for i, s in enumerate(shards)]

            # Half-pair rejected in API and CLI.
            for kwargs in (dict(rules=p["rules_a"]), dict(openings=p["openings_a"])):
                with self.assertRaisesRegex(ValueError, "provided together"):
                    native_join.join_reports(shards, **kwargs)
                with self.assertRaisesRegex(ValueError, "provided together"):
                    native_join.join_files(parts, **kwargs)
            for flag, path in (("--rules", p["rules_a"]), ("--openings", p["openings_a"])):
                err = StringIO()
                with redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
                    native_join.main([*(str(x) for x in parts), flag, str(path)])
                self.assertEqual(ctx.exception.code, 2)

            # Missing/invalid profile file fails explicitly and never falls back.
            missing = root / "missing.json"
            for r_arg, o_arg in ((missing, p["openings_a"]), (p["rules_a"], missing), (p["openings_a"], p["rules_a"])):
                with self.assertRaises(ValueError):
                    native_join.join_reports(shards, rules=r_arg, openings=o_arg)

    def test_join_rejects_mixing_default_custom_and_impersonation(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            p = _make_profiles(root)
            rules_fp = Rules.load(p["rules_a"]).fingerprint
            openings_fp = digest(match.openings(p["openings_a"]))
            custom_shards = _split_shards(rules_fp=rules_fp, openings_fp=openings_fp, custom_profile=True)
            default_shards = _split_shards(combined=False, custom_profile=False)
            combined_shards = _split_shards(combined=True, custom_profile=False)

            # Default mode rejects custom shards and mixed default+custom shards.
            with self.assertRaisesRegex(ValueError, "custom profile"):
                native_join.join_reports(custom_shards)
            with self.assertRaisesRegex(ValueError, "custom profile"):
                native_join.join_reports([default_shards[0], custom_shards[1], default_shards[2]])

            # Custom shard built from bundled reference/openings still rejected in default mode.
            ref_rules_path = SIM_DIR / "reference.json"
            ref_openings_path = SIM_DIR / "openings.json"
            bundled_as_custom = _split_shards(
                rules_fp=Rules.load(ref_rules_path).fingerprint,
                openings_fp=digest(match.openings(ref_openings_path)),
                custom_profile=True,
            )
            with self.assertRaisesRegex(ValueError, "custom profile"):
                native_join.join_reports(bundled_as_custom)
            # And accepted when the exact same files are explicitly passed.
            merged_ref_custom = native_join.join_reports(
                bundled_as_custom, rules=ref_rules_path, openings=ref_openings_path,
            )
            self.assertIs(merged_ref_custom["custom_profile"], True)

            # Custom mode rejects built-in shards even if digests coincide (impersonating built-in).
            with self.assertRaisesRegex(ValueError, "not a custom profile"):
                native_join.join_reports(default_shards, rules=ref_rules_path, openings=ref_openings_path)
            with self.assertRaisesRegex(ValueError, "not a custom profile"):
                native_join.join_reports(
                    combined_shards,
                    rules=SIM_DIR / "standard.json",
                    openings=SIM_DIR / "combined.json",
                )
            with self.assertRaisesRegex(ValueError, "not a custom profile"):
                native_join.join_reports(
                    [custom_shards[0], default_shards[1], custom_shards[2]],
                    rules=p["rules_a"], openings=p["openings_a"],
                )

            # Tampered custom shard trying to impersonate combined=True or invalid custom_profile.
            bad_combined = deepcopy(custom_shards)
            bad_combined[0]["combined"] = True
            with self.assertRaisesRegex(ValueError, "combined must be false"):
                native_join.join_reports(bad_combined, rules=p["rules_a"], openings=p["openings_a"])

            for bad_flag in (False, 1, "custom", None):
                tampered = deepcopy(custom_shards)
                tampered[0]["custom_profile"] = bad_flag
                with self.subTest(bad_custom_profile=bad_flag):
                    with self.assertRaisesRegex(ValueError, "custom_profile must be true"):
                        native_join.join_reports(tampered, rules=p["rules_a"], openings=p["openings_a"])

            # Stripping custom_profile to impersonate built-in fails in both modes.
            stripped = deepcopy(custom_shards)
            for s in stripped:
                del s["custom_profile"]
            with self.assertRaisesRegex(ValueError, "match_rules does not match bundled"):
                native_join.join_reports(stripped)
            with self.assertRaisesRegex(ValueError, "not a custom profile"):
                native_join.join_reports(stripped, rules=p["rules_a"], openings=p["openings_a"])

    def test_join_rejects_different_rules_same_label_and_different_openings(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            p = _make_profiles(root)
            fp_ra = Rules.load(p["rules_a"]).fingerprint
            fp_rb = Rules.load(p["rules_b"]).fingerprint
            fp_oa = digest(match.openings(p["openings_a"]))
            fp_ob = digest(match.openings(p["openings_b"]))
            self.assertNotEqual(fp_ra, fp_rb)
            self.assertNotEqual(fp_oa, fp_ob)

            shards_a = _split_shards(rules_fp=fp_ra, openings_fp=fp_oa, custom_profile=True)
            shards_rb = _split_shards(rules_fp=fp_rb, openings_fp=fp_oa, custom_profile=True)
            shards_ob = _split_shards(rules_fp=fp_ra, openings_fp=fp_ob, custom_profile=True)

            # Same label, different rule parameter -> rejected.
            with self.assertRaisesRegex(ValueError, "match_rules does not match supplied"):
                native_join.join_reports(shards_a, rules=p["rules_b"], openings=p["openings_a"])
            with self.assertRaisesRegex(ValueError, "match_rules does not match supplied"):
                native_join.join_reports([shards_a[0], shards_rb[1], shards_a[2]],
                                         rules=p["rules_a"], openings=p["openings_a"])

            # Different openings -> rejected.
            with self.assertRaisesRegex(ValueError, "openings does not match supplied"):
                native_join.join_reports(shards_a, rules=p["rules_a"], openings=p["openings_b"])
            with self.assertRaisesRegex(ValueError, "openings does not match supplied"):
                native_join.join_reports([shards_a[0], shards_ob[1], shards_a[2]],
                                         rules=p["rules_a"], openings=p["openings_a"])

    def test_join_rejects_path_presence_and_single_shard_failures(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            p = _make_profiles(root)
            fp_ra = Rules.load(p["rules_a"]).fingerprint
            fp_oa = digest(match.openings(p["openings_a"]))
            shards = _split_shards(rules_fp=fp_ra, openings_fp=fp_oa, custom_profile=True)

            # Extra path/label metadata fields in report are rejected.
            for extra_key, extra_val in (
                ("rules_path", str(p["rules_a"])),
                ("openings_path", str(p["openings_a"])),
                ("rules_label", SECRET_LABEL),
                ("label", SECRET_LABEL),
            ):
                tampered = deepcopy(shards)
                tampered[0][extra_key] = extra_val
                with self.subTest(extra_key=extra_key):
                    with self.assertRaisesRegex(ValueError, "keys mismatch"):
                        native_join.join_reports(tampered, rules=p["rules_a"], openings=p["openings_a"])

            # Existing --output file is rejected without overwriting.
            parts = [_write_json(root / f"ok{i}.json", s) for i, s in enumerate(shards)]
            existing = root / "already_exists.json"
            existing.write_text("keep-original\n", encoding="utf-8")
            err = StringIO()
            with redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
                native_join.main([
                    *(str(x) for x in parts),
                    "--rules", str(p["rules_a"]),
                    "--openings", str(p["openings_a"]),
                    "--output", str(existing),
                ])
            self.assertEqual(ctx.exception.code, 2)
            self.assertEqual(existing.read_text(encoding="utf-8"), "keep-original\n")

            # Any single shard failure aborts merge and never creates --output.
            bad_shards = deepcopy(shards)
            bad_shards[1]["counts"]["visible"] += 1
            bad_parts = [_write_json(root / f"bad{i}.json", s) for i, s in enumerate(bad_shards)]
            out_new = root / "must_not_be_created.json"
            err = StringIO()
            with redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
                native_join.main([
                    *(str(x) for x in bad_parts),
                    "--rules", str(p["rules_a"]),
                    "--openings", str(p["openings_a"]),
                    "--output", str(out_new),
                ])
            self.assertEqual(ctx.exception.code, 2)
            self.assertFalse(out_new.exists())

            # Truncated single shard also rejected in custom mode.
            trunc = deepcopy(shards)
            trunc[2]["limit_s"] = 60
            with self.assertRaisesRegex(ValueError, "limit_s must be null"):
                native_join.join_reports(trunc, rules=p["rules_a"], openings=p["openings_a"])


if __name__ == "__main__":
    unittest.main()
