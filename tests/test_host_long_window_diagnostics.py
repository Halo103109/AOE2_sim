"""Synthetic fixtures only. No game files, private scripts, network or GPU are required."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest import mock
from zipfile import ZipFile

from sim import Order
from sim.match import openings
from sim.per.host_match import Package
from sim.per.language import ScriptError
from sim.per.sources import MappingSource
from sim.rules import Rules, digest
from sim.session import Session
from tools import host_long_window_diagnostics as lw
from tools.host_long_window_diagnostics import Contender, Plan


def resign_late(view):
    return (Order(view.own[0].id, "resign"),) if view.tick >= 60 else ()


def train_late(view):
    if view.tick != 300:
        return ()
    return (Order(next(u.id for u in view.own if u.kind == "town_center"), "train", item="villager"),)


def refused(view):
    """Legal in shape, but the engine must reject it: the base cannot train this."""
    return (Order(next(u.id for u in view.own if u.kind == "town_center"), "train", item="knight"),)


def broken(view):
    if view.tick >= 60:
        raise KeyError("synthetic failure")
    return ()


def malformed(view):
    return (Order(987654321, "idle"),)


def hang(view):
    if view.tick >= 120:
        time.sleep(600)
    return ()


def vanish(view):
    os._exit(7)


IDLE = Contender("idle")


def script(name, per):
    return Contender(name, package=Package(MappingSource({"ai.per": per.encode()}), "ai.per"))


def play(a, b, plan=Plan(window_s=300), *, leg="original", systems=None, seed=17):
    """One game in this process. Process isolation has its own tests."""
    book = openings()
    book["systems"] = {"endgame": {}} if systems is None else systems
    seats = (a, b) if leg == "original" else (b, a)
    return lw._play(lw._Job(seed, leg, seats, plan, Rules.load().export(), book))


class RowCase(unittest.TestCase):
    def assertNoResult(self, row, status, cause):
        self.assertEqual((row["status"], row["cause"]), (status, cause))
        self.assertIsNone(row["result"])
        self.assertIsNone(row["training_label"])
        self.assertNotIn("winner", json.dumps(row))


class SettlementTests(RowCase):
    def test_a_swapped_resignation_follows_the_contender_and_replays_exactly(self):
        quitter = Contender("quitter", policy=resign_late)
        report = lw.diagnose(quitter, IDLE, Plan(seeds=(17, 18), window_s=120))
        again = lw.diagnose(quitter, IDLE, Plan(seeds=(17, 18), window_s=120))
        self.assertEqual(report["digest"], again["digest"])
        self.assertEqual(report["config_digest"], again["config_digest"])
        for row, seat in zip(report["games"], (1, 2, 1, 2)):
            self.assertEqual((row["status"], row["cause"]), ("finished", "resign"))
            self.assertEqual(row["seats"][str(seat)], "quitter")
            self.assertEqual(row["result"], dict(outcome="win", winner="idle", winner_seats=[3-seat]))
            self.assertEqual(row["terminal"]["defeats"],
                             [dict(tick=row["tick"], seat=seat, cause="resigned")])
            self.assertIsNone(row["training_label"])
            self.assertEqual(row["digest"], digest({k: v for k, v in row.items()
                                                    if k not in ("digest", "wall")}))
        pairs = report["summary"]["pairs"]
        self.assertTrue(all(p["same_map"] and p["settled"] for p in pairs))
        maps = [r["fingerprints"]["map"] for r in report["games"]]
        self.assertNotEqual(maps[0], maps[2])
        self.assertEqual(report["summary"]["settled"],
                         dict(games=4, draws=0, wins=dict(quitter=0, idle=4)))
        self.assertFalse(report["training_eligible"])
        self.assertNotIn("rate", report["summary"])

    def test_simultaneous_resignation_is_a_draw_without_a_winner(self):
        row = play(Contender("a", policy=resign_late), Contender("b", policy=resign_late))
        self.assertEqual((row["status"], row["cause"]), ("finished", "resign"))
        self.assertEqual(row["result"], dict(outcome="draw", winner=None, winner_seats=[]))

    def test_a_per_script_can_resign(self):
        row = play(script("per", "(defrule (true) => (resign))"), IDLE, leg="swapped")
        self.assertEqual((row["status"], row["cause"], row["result"]["winner"]),
                         ("finished", "resign", "idle"))
        self.assertEqual(set(row["scripts"]), {"2"})

    def test_conquest_is_settled_by_elimination(self):
        row = play(Contender("rush", strategy="rush"), IDLE, Plan(window_s=1800), leg="swapped")
        self.assertEqual((row["status"], row["cause"]), ("finished", "conquest"))
        self.assertEqual(row["result"], dict(outcome="win", winner="rush", winner_seats=[2]))
        self.assertEqual(row["terminal"]["defeats"],
                         [dict(tick=row["tick"], seat=1, cause="eliminated")])
        self.assertGreater(row["progress"]["channels"]["combat"]["count"], 0)

    def test_an_outcome_without_matching_defeats_is_refused(self):
        def world(*events):
            return SimpleNamespace(outcome=dict(status="win", winners=[1]), systems=None,
                                   victory="conquest", players={1: None, 2: None}, events=events)

        defeat = dict(event="defeated", tick=9, owner=2)
        self.assertEqual(lw._settlement(world(defeat)),
                         ("win", "conquest", [dict(tick=9, seat=2, cause="eliminated")]))
        for events in ((), (dict(defeat, owner=1),)):
            with self.subTest(events=events), self.assertRaisesRegex(RuntimeError, "recorded defeats"):
                lw._settlement(world(*events))


class CutoffTests(RowCase):
    def test_a_progressing_window_stays_unresolved(self):
        row = play(Contender("a", strategy="balanced"), Contender("b", strategy="boom"))
        self.assertNoResult(row, "unresolved", "diagnostic_window")
        self.assertEqual((row["tick"], row["progress"]["state"]), (600, "progressing"))
        self.assertIsNone(row["first_block"])
        self.assertIsNone(row["terminal"])
        self.assertGreater(row["progress"]["channels"]["economy"]["count"], 0)
        ticks = [s["tick"] for s in row["progress"]["samples"]]
        self.assertEqual(ticks, sorted(set(ticks)))
        self.assertGreater(len(ticks), 3)

    def test_the_game_clock_is_not_a_settlement(self):
        plan = Plan(window_s=120, match_limit_s=120)
        for tiebreak in ("timeout", "score", "draw"):
            with self.subTest(tiebreak=tiebreak):
                row = play(Contender("a", strategy="boom"), IDLE, plan,
                           systems={"endgame": {"time": {"tiebreak": tiebreak}}})
                self.assertNoResult(row, "unresolved", "game_clock")
                self.assertEqual(row["terminal"]["outcome"], "clock_expired")
                self.assertEqual(row["terminal"]["reason"], "time" if tiebreak == "draw" else tiebreak)

    def test_the_first_stall_keeps_its_evidence(self):
        row = play(Contender("a", policy=refused), IDLE, Plan(window_s=200, stall_s=60))
        self.assertNoResult(row, "unresolved", "diagnostic_window")
        self.assertEqual(row["progress"]["state"], "stalled")
        block = row["first_block"]
        self.assertEqual((block["since_tick"], block["detected_tick"], block["resumed_tick"]),
                         (0, 120, None))
        self.assertEqual(block["seats"]["1"]["signals"], ["all_units_idle", "orders_rejected"])
        self.assertEqual(block["seats"]["2"]["signals"], ["all_units_idle"])
        self.assertEqual((row["first_rejection"]["tick"], row["first_rejection"]["item"]), (0, "knight"))

    def test_a_recovered_stall_is_not_reported_as_current(self):
        row = play(Contender("a", policy=train_late), IDLE, Plan(window_s=200, stall_s=60))
        self.assertNoResult(row, "unresolved", "diagnostic_window")
        trained = row["progress"]["channels"]["production"]["first_tick"]
        self.assertGreater(trained, 300)
        self.assertEqual(row["first_block"]["resumed_tick"], trained)
        self.assertEqual(row["progress"]["state"], "progressing")
        self.assertEqual(row["progress"]["longest_quiet_ticks"], trained)


class ErrorTests(RowCase):
    def test_script_failures_keep_the_last_committed_state(self):
        row = play(IDLE, Contender("bad", policy=broken))
        self.assertNoResult(row, "script_error", "scan")
        self.assertEqual((row["tick"], row["error"]["seat"], row["error"]["kind"]),
                         (60, 2, "PolicyError"))
        self.assertEqual((row["error"]["code"], row["error"]["tick"], row["error"]["rule"]),
                         ("callback_failed", 60, None))
        self.assertNotIn("synthetic failure", json.dumps(row))
        row = play(Contender("bad", policy=malformed), IDLE)
        self.assertNoResult(row, "script_error", "scan")
        self.assertEqual((row["tick"], row["error"]["seat"]), (0, 1))

    def test_per_load_and_scan_errors_name_the_seat(self):
        row = play(script("bad", "(defrule (true) => "), IDLE)
        self.assertNoResult(row, "script_error", "load")
        self.assertEqual(row["error"]["seat"], 1)
        self.assertIsNone(row["fingerprints"])
        row = play(IDLE, script("bad", '(defrule (true) => (xs-script-call "Missing"))'))
        self.assertNoResult(row, "script_error", "scan")
        self.assertEqual(row["error"]["seat"], 2)

    def test_an_engine_failure_is_not_blamed_on_a_script(self):
        private_error = type("PRIVATE_EXCEPTION_TYPE", (ValueError,), {})
        exc = private_error("seat 2, tick 912: /private/rule.per #87")
        with mock.patch.object(Session, "step", side_effect=exc):
            row = play(Contender("a", policy=resign_late), IDLE)
        self.assertNoResult(row, "engine_error", "step")
        self.assertEqual(row["error"], dict(kind="EngineError", code="engine_step_failed",
                                            phase="step", seat=None, tick=None, rule=None))
        for secret in ("PRIVATE_EXCEPTION_TYPE", "912", "/private/rule.per", "#87"):
            self.assertNotIn(secret, json.dumps(row["error"]))

    def test_a_lost_worker_is_an_engine_error_and_later_games_still_run(self):
        report = lw.diagnose(Contender("gone", policy=vanish), IDLE, Plan(window_s=30))
        self.assertEqual(report["summary"]["statuses"]["engine_error"], 2)
        for row in report["games"]:
            self.assertNoResult(row, "engine_error", "worker_lost")
            self.assertEqual((row["error"]["code"], row["error"]["exit_code"]), ("worker_lost", 7))
            self.assertFalse(row["reproducible"])
        self.assertIsNone(report["summary"]["pairs"][0]["same_map"])

    def test_a_hung_engine_is_stopped_at_the_wall_clock(self):
        plan = Plan(window_s=300, wall_s=4, sample_s=15)
        job = lw._Job(17, "original", (Contender("slow", policy=hang), IDLE), plan,
                      Rules.load().export(), dict(openings(), systems={"endgame": {}}))
        begin = time.monotonic()
        row = lw.supervise(job)
        self.assertLess(time.monotonic() - begin, 60)
        self.assertNoResult(row, "engine_timeout", "wall_clock")
        self.assertFalse(row["reproducible"])
        self.assertGreaterEqual(row["wall"]["elapsed_s"], 4)
        self.assertLessEqual(row["tick"], 120)
        self.assertEqual(row["progress"]["state"], "unknown")


class ReportTests(unittest.TestCase):
    def test_statuses_are_exclusive_and_only_settlements_are_counted(self):
        rows = []
        for i, status in enumerate(lw.STATUSES):
            for leg in lw.LEGS:
                rows.append(dict(seed=i, leg=leg, status=status, cause="x", fingerprints=dict(map="m"),
                                 result=dict(winner="a") if status == "finished" else None))
        summary = lw._summary(rows, ("a", "b"))
        self.assertEqual(sum(summary["statuses"].values()), len(rows))
        self.assertEqual(set(summary["statuses"].values()), {2})
        self.assertEqual(summary["settled"], dict(games=2, draws=0, wins=dict(a=2, b=0)))
        self.assertEqual([p["settled"] for p in summary["pairs"]], [True] + [False] * 4)

    def test_invalid_plans_fail_before_any_process_starts(self):
        for options in (dict(seeds=()), dict(seeds=(1, 1)), dict(window_s=0), dict(wall_s=0),
                        dict(window_s=200, match_limit_s=100), dict(seeds=range(17))):
            with self.subTest(options=options), self.assertRaises(ValueError):
                Plan(**options)
        with mock.patch.object(lw, "supervise") as run:
            for a, b in ((IDLE, IDLE), (Contender("n", strategy="rush"), script("s", "")),
                         (Contender("n", strategy="unknown"), IDLE)):
                with self.assertRaises(ValueError):
                    lw.diagnose(a, b)
            run.assert_not_called()

    def test_cli_reports_missing_inputs_and_errors_with_distinct_codes(self):
        def run(*args):
            out = StringIO()
            with redirect_stdout(out), redirect_stderr(StringIO()):
                code = lw.main([*args, "--window-s", "30", "--stdout-only"])
            return code, json.loads(out.getvalue()), out.getvalue()

        with TemporaryDirectory() as temp:
            root = Path(temp)
            with mock.patch.object(lw, "supervise") as supervise:
                code, report, text = run("--a", f"script:{root / 'absent.per'}",
                                         "--rules", str(root / "absent.json"))
                supervise.assert_not_called()
            self.assertEqual((code, report["status"], report["games"]), (3, "blocked", []))
            self.assertEqual(report["missing"], ["rules", "script for a"])
            self.assertNotIn(temp, text)
            (root / "good.per").write_text("(defrule (true) => (train villager) (disable-self))")
            (root / "bad.per").write_text("(defrule (true) => ")
            code, report, text = run("--a", f"script:{root / 'good.per'}", "--b", "idle")
            self.assertEqual((code, report["summary"]["statuses"]["unresolved"]), (0, 2))
            self.assertNotIn(temp, text)
            code, report, text = run("--a", f"script:{root / 'bad.per'}", "--b", "idle")
            self.assertEqual((code, report["summary"]["statuses"]["script_error"]), (1, 2))


class InputCliTests(RowCase):
    def cli(self, a, b, *options, code):
        run = subprocess.run([sys.executable, "-E", "-S", "-B", "-m",
                              "tools.host_long_window_diagnostics", "--stdout-only",
                              "--a", a, "--b", b, "--window-s", "3", "--sample-s", "1", *options],
                             cwd=lw.ROOT, capture_output=True, text=True, timeout=60)
        self.assertEqual(run.stderr, "")
        self.assertEqual(run.returncode, code, run.stdout)
        return json.loads(run.stdout)

    def assertLoadError(self, report, name, seats):
        self.assertEqual(report["status"], "complete")
        self.assertEqual(report["summary"]["statuses"]["script_error"], 2)
        self.assertFalse(report["training_eligible"])
        self.assertEqual([row["leg"] for row in report["games"]], ["original", "swapped"])
        for row, seat in zip(report["games"], seats):
            self.assertNoResult(row, "script_error", "load")
            self.assertEqual((row["tick"], row["error"]["phase"], row["error"]["seat"],
                              row["seats"][str(seat)]), (0, "load", seat, name))
            self.assertIsNone(row["fingerprints"])

    def test_quoted_per_errors_are_redacted_in_stdout_and_saved_reports(self):
        # The numbers and "seat" in the quoted token are data, not provenance.
        marker = "PRIVATE LABEL seat 77 #91823"
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source_dir = root / "NEVER_PUBLISH_SOURCE_DIR"
            source_dir.mkdir()
            script = source_dir / "NEVER_PUBLISH_NAME.per"
            cases = (("load", f'("{marker}" 7)', None, None),
                     ("scan", f'(defrule (false) => (disable-self))\n'
                              f'(defrule (true) => ("{marker}"))', 0,
                      1 if hasattr(ScriptError(), "rule") else None))
            for phase, per, tick, rule in cases:
                with self.subTest(phase=phase):
                    script.write_text(per, encoding="utf-8")
                    # Exercise both default destinations in a single real run.
                    out = root / phase
                    run = subprocess.run([sys.executable, "-E", "-S", "-B", "-m",
                                          "tools.host_long_window_diagnostics", "--a", "idle",
                                          "--b", f"script:{script}", "--window-s", "3",
                                          "--data-dir", str(out)], cwd=lw.ROOT,
                                         capture_output=True, text=True, timeout=60)
                    self.assertEqual(run.returncode, 1, run.stderr)
                    files = list(out.rglob("*.json"))
                    self.assertEqual(len(files), 1)
                    saved = files[0].read_text(encoding="utf-8")
                    for text in (saved, run.stdout, run.stderr):
                        for forbidden in (marker, str(script), str(source_dir), script.name):
                            self.assertNotIn(forbidden.casefold(), text.casefold())
                    report = json.loads(run.stdout)
                    self.assertEqual(json.loads(saved), report)
                    self.assertEqual([r["leg"] for r in report["games"]], ["original", "swapped"])
                    for row, seat in zip(report["games"], (2, 1), strict=True):
                        self.assertNoResult(row, "script_error", phase)
                        self.assertEqual(row["seats"][str(seat)], "b")
                        self.assertEqual(row["error"], dict(kind="ScriptError",
                                         code=f"script_{phase}_failed", phase=phase,
                                         seat=seat, tick=tick, rule=rule))

    def test_existing_zip_missing_entry_follows_the_contender(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "two_seats.zip"
            with ZipFile(path, "w") as z:
                z.writestr("ai.per", "(defrule (true) => (resign))")
            good = f"script:{path}!ai.per"
            report = self.cli(good, f"script:{path}!missing.per", code=1)
            self.assertLoadError(report, "b", (2, 1))
            for row in report["games"]:
                self.assertEqual(row["error"]["code"], "package_entry_missing")
                self.assertNotIn("missing.per", json.dumps(row))

    def test_broken_archive_has_json_but_an_absent_outer_file_still_blocks(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "broken.zip"
            path.write_bytes(b"not a ZIP")
            bad = f"script:{path}!ai.per"
            self.assertLoadError(self.cli(bad, "idle", code=1), "a", (1, 2))
            report = self.cli(bad, f"script:{path.parent / 'absent.zip'}!ai.per", code=3)
            self.assertEqual((report["status"], report["games"], report["missing"]),
                             ("blocked", [], ["script for b"]))

    def test_zip_with_damaged_member_is_a_seat_load_error(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "damaged_member.zip"
            payload = b"(defrule (true) => (resign))"
            with ZipFile(path, "w") as z:
                z.writestr("ai.per", payload)
            data = path.read_bytes()
            self.assertEqual(data.count(payload), 1)
            path.write_bytes(data.replace(payload, payload.upper()))
            self.assertLoadError(self.cli("idle", f"script:{path}!ai.per", code=1), "b", (2, 1))

    def test_zero_events_before_and_at_stall_threshold_never_settle(self):
        for threshold, state in ((120, "no_progress_observed"), (3, "stalled")):
            with self.subTest(threshold=threshold):
                report = self.cli("idle", "idle", "--stall-s", str(threshold), code=0)
                for row in report["games"]:
                    self.assertNoResult(row, "unresolved", "diagnostic_window")
                    progress = row["progress"]
                    self.assertEqual((progress["state"], progress["quiet_ticks"]), (state, 6))
                    self.assertEqual(set(progress["channels"]), set(lw.CHANNELS))
                    self.assertTrue(all(c["count"] == 0 for c in progress["channels"].values()))
                    self.assertTrue(all(s["last_progress_tick"] is None for s in progress["samples"]))
                    if state == "stalled":
                        self.assertEqual(row["first_block"]["detected_tick"], 6)
                    else:
                        self.assertIsNone(row["first_block"])


if __name__ == "__main__":
    unittest.main()
