"""Multi-seat perspective export, fog-of-war invariance, integrity and CLI tests."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sim import Grid, Order, Slot, World
from sim.perspectives import (
    SCHEMA,
    expand,
    export_seat,
    export_seats,
    timeline,
    write_perspective,
    write_perspectives,
)
from sim.session import Limits, ReplayError, Session
from sim.session.codec import digest


ROOT = Path(__file__).resolve().parents[2]


def _three_seat_scenario(*, hidden_variant=False):
    """Three non-contiguous seats (3, 11, 29) exercising fog, resources and construction."""
    data = {
        "schema": "sim.scenario.v1",
        "map": {"width": 64, "height": 32},
        "seed": 311,
        "hz": 4,
        "limit_s": 60,
        "victory": "sandbox",
        "slots": [
            {"id": 3, "stock": [40, 200, 0, 0], "age": 2},
            {"id": 11, "stock": [100, 300, 100, 100], "age": 2},
            {"id": 29, "stock": [50, 250, 0, 0], "age": 2},
        ],
        "units": [
            # Seat 3: town center + villager near small wood node + scout near seat 11
            {"label": "tc3", "owner": 3, "kind": "town_center", "pos": [6.0, 10.0]},
            {"label": "v3", "owner": 3, "kind": "villager", "pos": [9.5, 10.0]},
            {"label": "s3", "owner": 3, "kind": "scout", "pos": [18.5, 10.0]},
            # Seat 11: visible builder + visible knight that will leave sight and be rediscovered
            {"label": "b11", "owner": 11, "kind": "villager", "pos": [22.5, 10.5]},
            {"label": "k11", "owner": 11, "kind": "knight", "pos": [22.0, 12.0]},
            # Seat 29: completely hidden in the far east corner
            {"label": "v29", "owner": 29, "kind": "villager", "pos": [56.5, 24.5]},
            {"label": "k29", "owner": 29, "kind": "knight", "pos": [54.5, 24.5]},
        ],
        "nodes": [
            {"label": "near_wood", "kind": "wood", "pos": [10.0, 10.0], "amount": 3},
            {"label": "far_gold", "kind": "gold", "pos": [52.0, 24.0], "amount": 500},
        ],
    }
    if hidden_variant:
        data["units"].insert(
            0, {"label": "hidden_b11", "owner": 11, "kind": "barracks", "pos": [50.5, 6.5]}
        )
        data["units"].append(
            {"label": "hidden_a29", "owner": 29, "kind": "archer", "pos": [58.5, 20.5]}
        )
        data["nodes"].insert(
            0, {"label": "hidden_stone", "kind": "stone", "pos": [48.0, 6.0], "amount": 400}
        )
    return data


def _run_three_seat_session(*, hidden_variant=False):
    game = Session.scenario(_three_seat_scenario(hidden_variant=hidden_variant))

    v3_obs = game.observe(3)
    tc3 = next(u for u in v3_obs.own if u.kind == "town_center")
    v3 = next(u for u in v3_obs.own if u.kind == "villager")
    s3 = next(u for u in v3_obs.own if u.kind == "scout")
    wood_handle = next(r[0] for r in v3_obs.resources if r[1] == "wood")

    v11_obs = game.observe(11)
    b11 = next(u for u in v11_obs.own if u.kind == "villager")
    k11 = next(u for u in v11_obs.own if u.kind == "knight")

    v29_obs = game.observe(29)
    v29 = next(u for u in v29_obs.own if u.kind == "villager")
    k29 = next(u for u in v29_obs.own if u.kind == "knight")

    # Turn 1:
    # - Seat 3: villager gathers wood, tc tries training villager (fails: 40 < 50 food),
    #   and scout receives conflicting orders (fails: conflict).
    # - Seat 11: builder starts wall in sight of seat 3; knight holds at (22, 12).
    # - Seat 29: hidden unit moves (and builds a hidden house in hidden_variant).
    orders_29_t1 = [Order(k29.id, "move", point=(52.5, 22.5))]
    if hidden_variant:
        orders_29_t1.append(Order(v29.id, "build", point=(58.0, 24.0), item="house"))

    game.step(
        {
            3: [
                Order(v3.id, "gather", wood_handle),
                Order(tc3.id, "train", item="villager"),
                Order(s3.id, "idle"),
                Order(s3.id, "guard"),
            ],
            11: [
                Order(b11.id, "build", point=(23.5, 10.5), item="wall"),
            ],
            29: orders_29_t1,
        },
        ticks=4,
    )

    # Turn 2: seat 3 sees building_workers and foundation, then scout retreats west so k11 and
    # the construction site enter fog-of-war memory (in_memory=True) while k11 starts moving east.
    game.step(
        {
            3: [Order(s3.id, "move", point=(12.0, 10.0))],
            11: [Order(k11.id, "move", point=(34.0, 12.0))],
            29: [],
        },
        ticks=20,
    )

    # Turn 3: wall finishes; scout returns east to (18.5, 10) -> rediscovers b11 & completed wall,
    # and observes k11's old memory tile (22, 12) empty -> memory_cleared while k11 is at (34, 12).
    # Meanwhile v3 finishes harvesting near_wood (amount 3 -> 0) and delivers to TC.
    game.step(
        {
            3: [Order(s3.id, "move", point=(18.5, 10.0))],
            11: [],
            29: [],
        },
        ticks=24,
    )

    # Turn 4: scout moves further east to (28, 12) and rediscovers k11 with the same local handle.
    game.step(
        {
            3: [Order(s3.id, "move", point=(28.0, 12.0))],
            11: [],
            29: [],
        },
        ticks=26,
    )
    return game


def _mutate_archive(raw_bytes, mutator):
    envelope = json.loads(raw_bytes)
    body = envelope["payload"]
    mutator(body)
    envelope["sha256"] = digest(body)
    return json.dumps(envelope).encode("utf8")


def _custom_factory(config, *, seed, rules, reverse):
    ids = config["ids"]
    world = World(Grid.plain(48, 24), [Slot(k) for k in ids], rules=rules, seed=seed, trace=True)
    for idx, seat_id in enumerate(ids, 1):
        x = idx * 8.0
        world.spawn(seat_id, config["unit"], (48.0 - x if reverse else x, 12.0))
    return world, {}


class PerspectiveExportTests(unittest.TestCase):
    def test_three_non_contiguous_seats_visibility_resources_construction_and_rejections(self):
        game = _run_three_seat_session(hidden_variant=False)
        with TemporaryDirectory() as tmp:
            archive = Path(tmp) / "match.json"
            signature = game.save(archive)

            full_docs = export_seats(archive, [29, 3, 11], mode="full", expected=signature)
            delta_docs = export_seats(archive, [3, 11, 29], mode="delta", expected=signature)

            self.assertEqual(list(full_docs), [3, 11, 29])
            self.assertEqual(list(delta_docs), [3, 11, 29])

            for seat in (3, 11, 29):
                full_doc = full_docs[seat]
                delta_doc = delta_docs[seat]
                self.assertEqual(full_doc["schema"], SCHEMA)
                self.assertEqual(full_doc["seat"], seat)
                self.assertEqual(full_doc["mode"], "full")
                self.assertEqual(delta_doc["mode"], "delta")
                self.assertEqual(expand(delta_doc), full_doc)

                full_bytes = json.dumps(full_doc, separators=(",", ":")).encode("utf8")
                delta_bytes = json.dumps(delta_doc, separators=(",", ":")).encode("utf8")
                self.assertLess(len(delta_bytes), len(full_bytes))

            s3 = full_docs[3]
            # Own orders and rejections recorded on turn 1
            turn1 = s3["frames"][1]
            self.assertEqual(len(turn1["orders"]), 4)
            self.assertEqual(
                [(r["accepted"], r["reason"]) for r in turn1["receipts"]],
                [(True, ""), (False, "resources"), (False, "conflict"), (False, "conflict")],
            )
            self.assertEqual(s3["summary"]["orders"], 7)
            self.assertEqual(s3["summary"]["accepted"], 4)
            self.assertEqual(s3["summary"]["rejected"], 3)
            self.assertEqual(s3["summary"]["rejected_reasons"], {"conflict": 2, "resources": 1})

            # Seat 11 and 29 do NOT see seat 3's rejected orders
            self.assertEqual(full_docs[11]["summary"]["rejected"], 0)
            self.assertEqual(full_docs[29]["summary"]["rejected"], 0)

            # Known resource changes (stock increase + node amount change + depletion)
            all_changes = [f["changes"] for f in s3["frames"]]
            self.assertTrue(any("resources_discovered" in c for c in all_changes))
            self.assertTrue(any("resources_changed" in c for c in all_changes))
            self.assertTrue(any("resources_depleted" in c for c in all_changes))
            self.assertTrue(any(c.get("stock_delta", [0, 0, 0, 0])[1] > 0 for c in all_changes))

            # Visible enemy discovery, disappearance, memory cleared / rediscovery
            self.assertTrue(any("enemies_visible" in c for c in all_changes))
            self.assertTrue(any("contacts_discovered" in c for c in all_changes))
            disappeared = [
                item for c in all_changes for item in c.get("contacts_disappeared", ())
            ]
            cleared = [
                item for c in all_changes for item in c.get("memory_cleared", ())
            ]
            rediscovered = [
                item for c in all_changes for item in c.get("contacts_rediscovered", ())
            ]
            self.assertTrue(any(item["kind"] == "knight" and item["enemy"] and item["in_memory"] for item in disappeared))
            self.assertTrue(any(item["kind"] == "knight" and item["enemy"] for item in cleared))
            self.assertTrue(any(item["kind"] == "knight" and item["enemy"] for item in rediscovered))
            self.assertGreaterEqual(s3["summary"]["lost_contacts"], 1)
            self.assertGreaterEqual(s3["summary"]["rediscovered_contacts"], 1)

            # Visible construction (building_workers, visible_foundations, completed_visible)
            constructions = [c["construction"] for c in all_changes if "construction" in c]
            self.assertTrue(any(c.get("building_workers") for c in constructions))
            self.assertTrue(any(c.get("visible_foundations") for c in constructions))
            self.assertTrue(any(c.get("completed_visible") for c in constructions))
            self.assertGreaterEqual(s3["summary"]["visible_construction_frames"], 1)

            # Strict privacy: seat 3 export has no archive hash, no seat 11/29 truth IDs,
            # no seat 29 coordinates, and no referee event labels.
            raw_s3 = json.dumps(s3)
            self.assertNotIn(signature, raw_s3)
            self.assertNotIn("referee", raw_s3)
            for other in (11, 29):
                for unit in game.observe(other).own:
                    self.assertNotIn(str(unit.id), raw_s3)
            self.assertNotIn("56.5", raw_s3)
            self.assertNotIn("52.0", raw_s3)
            self.assertNotIn("far_gold", raw_s3)

    def test_hidden_unit_and_resource_changes_do_not_alter_seat_timeline(self):
        game_a = _run_three_seat_session(hidden_variant=False)
        game_b = _run_three_seat_session(hidden_variant=True)

        self.assertNotEqual(game_a.checksum, game_b.checksum)
        self.assertNotEqual(game_a.referee_events(), game_b.referee_events())

        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            path_a = base / "a.json"
            path_b = base / "b.json"
            game_a.save(path_a)
            game_b.save(path_b)

            for mode in ("full", "delta"):
                out_a = write_perspectives(path_a, [3, 11, 29], base / f"out_a_{mode}", mode=mode)
                out_b = write_perspectives(path_b, [3, 11, 29], base / f"out_b_{mode}", mode=mode)

                # Seat 3's exported file is byte-for-byte identical despite hidden changes
                self.assertEqual(out_a[3].read_bytes(), out_b[3].read_bytes())
                # Seats 11 and 29 DID change because they own the hidden additions
                self.assertNotEqual(out_a[11].read_bytes(), out_b[11].read_bytes())
                self.assertNotEqual(out_a[29].read_bytes(), out_b[29].read_bytes())

    def test_defeated_seat_and_zero_step_roundtrip_and_blocked_rejection_masking(self):
        cfg = {
            "schema": "sim.scenario.v1",
            "map": {"width": 40, "height": 20},
            "seed": 19,
            "hz": 4,
            "limit_s": 20,
            "victory": "last_standing",
            "slots": [
                {"id": 4, "team": 1, "stock": [0, 200, 0, 0]},
                {"id": 9, "team": 2},
                {"id": 15, "team": 1},
            ],
            "units": [
                {"label": "v4", "owner": 4, "kind": "villager", "pos": [8.5, 8.5]},
                {"label": "k9", "owner": 9, "kind": "knight", "pos": [10.0, 8.5]},
            ],
        }
        game = Session.scenario(cfg)
        with TemporaryDirectory() as tmp:
            p0 = Path(tmp) / "step0.json"
            p1 = Path(tmp) / "step1.json"
            game.save(p0)

            # 0-step archive works in both full and delta
            d0_full = export_seat(p0, 4, mode="full")
            d0_delta = export_seat(p0, 4, mode="delta")
            self.assertEqual(d0_full["frame_count"], 1)
            self.assertEqual(expand(d0_delta), d0_full)

            # Seat 4 tries to build on occupied tile (10, 8) -> masked as "rejected"; seat 15 defeated
            v4 = game.observe(4).own[0]
            game.step({4: [Order(v4.id, "build", point=(10.0, 8.0), item="house")], 9: [], 15: []}, ticks=1)
            game.save(p1)

            docs_full = export_seats(p1, [4, 9, 15], mode="full")
            docs_delta = export_seats(p1, [4, 9, 15], mode="delta")
            for seat in (4, 9, 15):
                self.assertEqual(expand(docs_delta[seat]), docs_full[seat])
            self.assertEqual(docs_full[4]["frames"][1]["receipts"][0]["reason"], "rejected")
            self.assertFalse(docs_full[4]["frames"][1]["receipts"][0]["accepted"])
            self.assertTrue(docs_full[15]["frames"][0]["active"])
            self.assertFalse(docs_full[15]["frames"][1]["active"])
            self.assertFalse(docs_full[15]["summary"]["active"])

    def test_tampering_budgets_embedded_paths_and_atomic_failure_leave_no_artifacts(self):
        game = _run_three_seat_session()
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            good = base / "good.json"
            sig = game.save(good)
            raw = good.read_bytes()

            # 1. Wrong expected digest
            out_bad_hash = base / "bad_hash"
            with self.assertRaises(ReplayError):
                write_perspectives(good, [3, 11], out_bad_hash, expected="0" * 64)
            self.assertFalse(out_bad_hash.exists())

            # 2. Tampered file contents without updating sha256
            tampered_raw = base / "tampered_raw.json"
            tampered_raw.write_bytes(raw.replace(b'"ticks":20', b'"ticks":21', 1))
            out_tampered = base / "tampered_out"
            with self.assertRaises(ReplayError):
                write_perspectives(tampered_raw, [3, 11], out_tampered)
            self.assertFalse(out_tampered.exists())

            # 3. Logically tampered archive with recomputed sha256 & unknown plugin field
            for name, mutator in (
                ("extra_field", lambda b: b.update(plugin_secret={"leak": 1})),
                ("receipt_flip", lambda b: b["frames"][0]["receipts"][0].__setitem__(2, "fake")),
                ("bad_schema", lambda b: b.update(schema="sim.session.v99")),
                ("embedded_path", lambda b: b["start"].update(rules="secret_rules.json")),
            ):
                with self.subTest(case=name):
                    mutated = base / f"{name}.json"
                    mutated.write_bytes(_mutate_archive(raw, mutator))
                    out_dir = base / f"out_{name}"
                    with self.assertRaises(ReplayError):
                        write_perspectives(mutated, [3, 11], out_dir)
                    self.assertFalse(out_dir.exists())

            # 4. Tight budget fails before creating output directory
            for limits in (Limits(bytes=128), Limits(frames=2), Limits(ticks=5), Limits(orders=1)):
                with self.subTest(limits=limits):
                    out_budget = base / f"budget_{limits.bytes}_{limits.frames}_{limits.ticks}_{limits.orders}"
                    with self.assertRaises(ReplayError):
                        write_perspectives(good, [3, 11], out_budget, expected=sig, limits=limits)
                    self.assertFalse(out_budget.exists())

            # 5. Valid seat + invalid seat fails before writing ANY file
            out_invalid_seat = base / "invalid_seat"
            with self.assertRaises(ReplayError):
                write_perspectives(good, [3, 999], out_invalid_seat, expected=sig)
            self.assertFalse(out_invalid_seat.exists())

    def test_no_overwrite_symlink_rejection_and_mid_write_rollback(self):
        game = _run_three_seat_session()
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            archive = base / "match.json"
            sig = game.save(archive)

            out_dir = base / "exports"
            out_dir.mkdir()
            existing = out_dir / "seat-11.json"
            existing.write_text("KEEP-ME\n", encoding="utf8")

            # Existing seat-11.json blocks writing seat-3.json and seat-29.json too
            with self.assertRaises(FileExistsError):
                write_perspectives(archive, [3, 11, 29], out_dir, expected=sig)
            self.assertEqual(existing.read_text(encoding="utf8"), "KEEP-ME\n")
            self.assertFalse((out_dir / "seat-3.json").exists())
            self.assertFalse((out_dir / "seat-29.json").exists())

            # Single-file writer also refuses overwrite
            single = base / "one.json"
            write_perspective(archive, 3, single, expected=sig)
            before = single.read_bytes()
            with self.assertRaises(FileExistsError):
                write_perspective(archive, 3, single, expected=sig)
            self.assertEqual(single.read_bytes(), before)

            # Reject file as out_dir and symlink as out_dir
            with self.assertRaises(NotADirectoryError):
                write_perspectives(archive, [3], single, expected=sig)
            real_dir = base / "real_dir"
            real_dir.mkdir()
            link_dir = base / "link_dir"
            link_dir.symlink_to(real_dir)
            with self.assertRaises(ValueError):
                write_perspectives(archive, [3], link_dir, expected=sig)

            # Simulated I/O failure on second file cleans up first file AND newly created dir
            rollback_dir = base / "nested" / "rollback"
            real_open = Path.open
            calls = {"xb": 0}

            def failing_open(self, mode="r", *args, **kwargs):
                if mode == "xb":
                    calls["xb"] += 1
                    if calls["xb"] == 2:
                        raise OSError("disk full")
                return real_open(self, mode, *args, **kwargs)

            with patch.object(Path, "open", failing_open):
                with self.assertRaises(OSError):
                    write_perspectives(archive, [3, 11, 29], rollback_dir, expected=sig)
            self.assertFalse(rollback_dir.exists())
            self.assertFalse((base / "nested").exists())

    def test_custom_python_factory_save_restore_and_no_dynamic_loading(self):
        factories = {"custom-line-v1": _custom_factory}
        game = Session.create(
            "custom-line-v1",
            {"ids": [5, 13, 27], "unit": "scout"},
            seed=77,
            reverse=True,
            factories=factories,
        )
        game.step({5: [], 13: [], 27: []})

        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            archive = base / "custom.json"
            sig = game.save(archive)

            # Without explicit Python factories, fails with ReplayError and leaves no files
            out_fail = base / "no_factory"
            with self.assertRaisesRegex(ReplayError, "unknown game factory"):
                write_perspectives(archive, [5, 13, 27], out_fail, expected=sig)
            self.assertFalse(out_fail.exists())

            # With explicit Python factories, exports cleanly for all 3 non-contiguous seats
            out_ok = base / "with_factory"
            written = write_perspectives(
                archive, [5, 13, 27], out_ok, mode="delta", expected=sig, factories=factories
            )
            self.assertEqual(set(written), {5, 13, 27})
            for seat, path in written.items():
                doc = json.loads(path.read_text(encoding="utf8"))
                self.assertEqual(doc["seat"], seat)
                self.assertEqual(doc["frame_count"], 2)
                self.assertEqual(expand(doc)["frames"][0]["view"]["owner"], seat)

    def test_validation_guards_on_arguments_and_timeline(self):
        with self.assertRaises(ValueError):
            timeline([])
        with self.assertRaises(ValueError):
            export_seats("unused.json", [])
        with self.assertRaises(ValueError):
            export_seats("unused.json", [2, 2])
        with self.assertRaises(ValueError):
            export_seats("unused.json", [True])
        with self.assertRaises(TypeError):
            export_seats("unused.json", "2,3")
        with self.assertRaises(ValueError):
            export_seat("unused.json", 2, mode="omniscient")


class PerspectivesCliTests(unittest.TestCase):
    def invoke(self, *args, success=True):
        result = subprocess.run(
            [sys.executable, "-E", "-S", "-B", "-m", "sim.perspectives", *map(str, args)],
            cwd=ROOT,
            text=True,
            capture_output=True,
        )
        if success:
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("Traceback", result.stderr)
        return result.stderr

    def test_cli_single_and_multi_seat_exports_and_guardrails(self):
        game = Session.scenario(_three_seat_scenario())
        v3 = next(u for u in game.observe(3).own if u.kind == "villager")
        wood = next(r[0] for r in game.observe(3).resources if r[1] == "wood")
        game.step({3: [Order(v3.id, "gather", wood)], 11: [], 29: []}, ticks=2)
        game.step({3: [], 11: [], 29: []}, ticks=2)
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            archive = base / "session.json"
            sig = game.save(archive)

            # 1. Single seat to stdout (full and delta)
            stdout_full = self.invoke(archive, "--seat", "3", "--expected", sig)
            stdout_delta = self.invoke(archive, "--seat", "3", "--mode", "delta", "--expected", sig)
            self.assertEqual(stdout_full["seat"], 3)
            self.assertEqual(expand(stdout_delta), stdout_full)

            # 2. Single seat to --out (and refuse overwrite)
            single_out = base / "only-3.json"
            summary = self.invoke(archive, "--seat", "3", "--out", single_out, "--expected", sig)
            self.assertEqual(summary["written"][0]["seat"], 3)
            self.assertEqual(json.loads(single_out.read_text(encoding="utf8")), stdout_full)
            self.invoke(archive, "--seat", "3", "--out", single_out, success=False)

            # 3. Multi-seat export to explicit --out-dir (comma-separated and repeated flags)
            multi_full = base / "multi_full"
            multi_delta = base / "multi_delta"
            res_full = self.invoke(
                archive, "--seats", "29,3,11", "--out-dir", multi_full, "--expected", sig
            )
            res_delta = self.invoke(
                archive,
                "--seat", "3",
                "--seat", "11,29",
                "--mode", "delta",
                "--out-dir", multi_delta,
                "--expected", sig,
            )
            self.assertEqual([w["seat"] for w in res_full["written"]], [3, 11, 29])
            self.assertEqual([w["seat"] for w in res_delta["written"]], [3, 11, 29])

            for seat in (3, 11, 29):
                doc_full = json.loads((multi_full / f"seat-{seat}.json").read_text(encoding="utf8"))
                doc_delta = json.loads((multi_delta / f"seat-{seat}.json").read_text(encoding="utf8"))
                self.assertEqual(doc_full["seat"], seat)
                self.assertEqual(expand(doc_delta), doc_full)

            # Refuses to overwrite existing directory outputs
            self.invoke(archive, "--seats", "3,11", "--out-dir", multi_full, success=False)

            # 4. Multi-seat without --out-dir or with --out is rejected (no omniscient merge)
            self.invoke(archive, "--seats", "3,11", success=False)
            bad_merged = base / "merged.json"
            self.invoke(archive, "--seats", "3,11", "--out", bad_merged, success=False)
            self.assertFalse(bad_merged.exists())

            # 5. Invalid seat specifications rejected
            for bad_seats in ("0", "-3", "03", "3,3", "3,abc", "3,999"):
                out_bad = base / f"bad_{bad_seats.replace(',', '_')}"
                self.invoke(archive, "--seats", bad_seats, "--out-dir", out_bad, success=False)
                self.assertFalse(out_bad.exists())

            # 6. Budget & hash verification failures leave no output directory
            out_budget = base / "cli_budget"
            self.invoke(
                archive, "--seats", "3,11", "--out-dir", out_budget, "--max-frames", "1", success=False
            )
            self.assertFalse(out_budget.exists())
            out_hash = base / "cli_hash"
            self.invoke(
                archive, "--seats", "3,11", "--out-dir", out_hash, "--expected", "deadbeef", success=False
            )
            self.assertFalse(out_hash.exists())

            # 7. CLI forbids arbitrary/custom factory modules
            custom_game = Session.create(
                "os.system",
                {"ids": [5, 13, 27], "unit": "scout"},
                factories={"os.system": _custom_factory},
            )
            custom_path = base / "custom_cli.json"
            custom_game.save(custom_path)
            out_custom = base / "cli_custom"
            stderr = self.invoke(
                custom_path, "--seats", "5,13", "--out-dir", out_custom, success=False
            )
            self.assertIn("unknown game factory", stderr)
            self.assertFalse(out_custom.exists())


if __name__ == "__main__":
    unittest.main()
