"""Synthetic fixtures only. No game files, private scripts, network or GPU are required."""
from contextlib import contextmanager, nullcontext, redirect_stderr, redirect_stdout
from io import StringIO
from multiprocessing.connection import wait
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory, TemporaryFile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock
from zipfile import ZipFile

from sim import Order
from sim.match import openings
from sim.per.host_match import Package, ScriptMatch
from sim.per.language import ScriptError
from sim.per.sources import Directory, MappingSource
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


def dismiss(view):
    """Give up one villager. Nobody attacks anybody."""
    if view.tick != 60:
        return ()
    return (Order(next(u.id for u in view.own if u.kind == "villager"), "retire"),)


def march(view):
    """Send the scout to the middle of the board."""
    if view.tick:
        return ()
    return (Order(next(u.id for u in view.own if u.kind == "scout"), "move", point=(34, 34)),)


def refused_then_hangs(view):
    if view.tick >= 60:
        time.sleep(600)
    return refused(view)


def exits(view):
    raise SystemExit("PRIVATE exit text")


def interrupts(view):
    raise KeyboardInterrupt("PRIVATE interrupt text")


def lingers(view):
    if view.tick == 0:
        threading.Thread(target=time.sleep, args=(600,)).start()
    return ()


def orphans(view):
    """Die while a descendant still holds every inherited descriptor."""
    child = os.fork()
    if not child:
        time.sleep(600)
        os._exit(0)
    Path(os.environ["LW_TEST_PID"]).write_text(str(child))
    os._exit(7)


class BrokenSource:
    def resolve(self, key):
        return key

    def read(self, key):
        raise RuntimeError("PRIVATE source text")


IDLE = Contender("idle")
CIV_PER = """#load-if-defined briton-civ
(defrule (true) => (train villager) (disable-self))
#else
(defrule (true) => (resign))
#end-if
"""


def civ_rules():
    """Public synthetic rules: britons double villager HP and halve their food cost."""
    data = json.loads((lw.ROOT / "sim/reference.json").read_text(encoding="utf-8"))
    data["label"] = "synthetic-civilization"
    data["civilizations"] = {"britons": {"effects": [
        dict(targets=["villager"], multiply=dict(hp=2), cost=dict(food=.5))]}}
    return Rules.from_dict(data)


def supervised(a, b, plan):
    """One game in its own process, with everything it wrote to stderr."""
    job = lw._Job(17, "original", (a, b), plan, Rules.load().export(),
                  dict(openings(), systems={"endgame": {}}))
    with TemporaryFile() as log:
        saved = os.dup(2)
        os.dup2(log.fileno(), 2)
        try:
            row = lw.supervise(job)
        finally:
            os.dup2(saved, 2)
            os.close(saved)
        log.seek(0)
        return row, log.read().decode()


@contextmanager
def timed_stops():
    """Time the real cleanup from outside, and note whether the worker was really reaped."""
    stops, real = [], lw._stop

    def stop(worker):
        pid, close = worker.pid, worker.close
        signaled = False

        def check_then_close():
            nonlocal signaled
            # On Windows the sentinel is an OS process handle. It is invalid after close.
            try:
                signaled = bool(wait([worker.sentinel], timeout=0))
            finally:
                close()

        probe = mock.patch.object(worker, "close", check_then_close) if os.name == "nt" else nullcontext()
        with probe:
            begin = time.monotonic()
            code = real(worker)
            took = time.monotonic() - begin
        if os.name == "nt":
            # Never use os.kill(pid, 0) as a Windows existence check. It can terminate a process.
            gone = signaled
        else:
            try:
                os.kill(pid, 0)  # POSIX zombies still accept this.
                gone = False
            except OSError:
                gone = True
        stops.append(SimpleNamespace(code=code, seconds=took, gone=gone))
        return code

    with mock.patch.object(lw, "_stop", stop):
        yield stops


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

    def assertWall(self, row, stop, outside):
        """The reported cleanup matches the measured one, and the total covers everything."""
        wall = row["wall"]
        self.assertTrue(stop.gone)
        self.assertGreaterEqual(wall["cleanup_elapsed_s"], stop.seconds - .002)
        self.assertLess(wall["cleanup_elapsed_s"], stop.seconds + .5)
        self.assertGreaterEqual(wall["total_elapsed_s"],
                                wall["elapsed_s"] + wall["cleanup_elapsed_s"] - .002)
        self.assertLessEqual(wall["total_elapsed_s"], outside + .002)
        self.assertEqual(row["digest"], digest({k: v for k, v in row.items()
                                                if k not in ("digest", "wall")}))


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


class CivilizationTests(RowCase):
    def test_a_script_civilization_reaches_the_engine_in_both_seats(self):
        rules = civ_rules()
        a = Contender("a", civ="britons", package=Package(
            MappingSource({"ai.per": CIV_PER.encode()}), "ai.per"))
        report = lw.diagnose(a, IDLE, Plan(window_s=5), rules=rules)
        self.assertEqual([c["civ"] for c in report["config"]["contenders"]], ["britons", ""])
        self.assertEqual(report["config"]["match"]["civs"], ("britons", ""))
        book = dict(openings(), systems={"endgame": {}})
        for row, leg, seat in zip(report["games"], lw.LEGS, (1, 2), strict=True):
            with self.subTest(leg=leg):
                self.assertNoResult(row, "unresolved", "diagnostic_window")
                self.assertEqual(row["civs"], {str(seat): "britons", str(3-seat): ""})
                seats = (a, IDLE) if seat == 1 else (IDLE, a)
                game = lw._start(lw._Job(17, leg, seats, Plan(), rules.export(), book))
                world = lw._world(game)
                self.assertEqual(world.checksum(), row["fingerprints"]["initial"])
                for owner, hp in ((seat, 50), (3-seat, 25)):
                    self.assertEqual({u.hp for u in world.units.values()
                                      if u.owner == owner and u.kind == "villager"}, {hp})
                before = {k: list(p.stock) for k, p in world.players.items()}
                game.step()
                world = lw._world(game)
                paid = {k: [x - y for x, y in zip(before[k], p.stock)]
                        for k, p in world.players.items()}
                self.assertEqual(paid, {seat: [25, 0, 0, 0], 3-seat: [0, 0, 0, 0]})

    def test_two_civilizations_keep_their_own_hp_and_price_in_both_seats(self):
        data = civ_rules().export()
        data["civilizations"]["franks"] = {"effects": [
            dict(targets=["villager"], multiply=dict(hp=1.6), cost=dict(food=.6))]}
        rules = Rules.from_dict(data)
        # Each script trains only under its own symbol, so a mix-up would resign instead.
        a, b = (Contender(name, civ=civ, package=Package(MappingSource(
                    {"ai.per": CIV_PER.replace("briton-civ", symbol).encode()}), "ai.per"))
                for name, civ, symbol in (("a", "britons", "briton-civ"), ("b", "franks", "frankish-civ")))
        report = lw.diagnose(a, b, Plan(window_s=5), rules=rules)
        self.assertTrue(report["summary"]["pairs"][0]["same_map"])
        book = dict(openings(), systems={"endgame": {}})
        for row, leg, seats in zip(report["games"], lw.LEGS, ((a, b), (b, a)), strict=True):
            with self.subTest(leg=leg):
                self.assertNoResult(row, "unresolved", "diagnostic_window")
                self.assertEqual(row["civs"], {str(i): c.civ for i, c in enumerate(seats, 1)})
                game = lw._start(lw._Job(17, leg, seats, Plan(), rules.export(), book))
                world = lw._world(game)
                self.assertEqual(world.checksum(), row["fingerprints"]["initial"])
                hp = {i: {u.hp for u in world.units.values() if u.owner == i and u.kind == "villager"}
                      for i in (1, 2)}
                before = {k: list(p.stock) for k, p in world.players.items()}
                game.step()
                paid = {k: [x - y for x, y in zip(before[k], p.stock)]
                        for k, p in lw._world(game).players.items()}
                own = {i: dict(a=(50, 25), b=(40, 30))[c.name] for i, c in enumerate(seats, 1)}
                self.assertEqual(hp, {i: {v} for i, (v, _) in own.items()})
                self.assertEqual(paid, {i: [food, 0, 0, 0] for i, (_, food) in own.items()})

    def test_package_and_contender_share_one_civilization(self):
        source = MappingSource({"ai.per": CIV_PER.encode()})
        bound = Contender("a", package=Package(source, "ai.per", civ="britons"))
        self.assertEqual((bound.civ, bound.package.civ), ("britons", "britons"))
        # The PER label of the same civilization gives way to the engine's name.
        bound = Contender("a", package=Package(source, "ai.per", civ="briton"), civ="britons")
        self.assertEqual((bound.civ, bound.package.civ), ("britons", "britons"))
        with self.assertRaisesRegex(ValueError, "different civilizations"):
            Contender("a", package=Package(source, "ai.per", civ="franks"), civ="britons")
        with self.assertRaisesRegex(ValueError, "defining its symbol"):
            Contender("a", package=Package(source, "ai.per", defines=("Briton-civ",)))
        with mock.patch.object(lw, "supervise") as run:
            for a, rules in ((bound, None), (Contender("n", strategy="rush", civ="x"), civ_rules())):
                with self.assertRaisesRegex(ValueError, "not defined by the rules"):
                    lw.diagnose(a, IDLE, rules=rules)
            run.assert_not_called()

    def test_the_general_host_still_accepts_a_script_only_label(self):
        config = lw._Job(17, "original", (IDLE, IDLE), Plan(), {}, openings()).config
        game = ScriptMatch(config, {1: Package(MappingSource({"ai.per": CIV_PER.encode()}),
                                               "ai.per", civ="britons")}, idle=(2,))
        self.assertEqual(game.report()["inputs"]["scripts"]["1"]["civ"], "britons")
        self.assertEqual(lw._world(game).players[1].slot.civ, "")


class ProgressCauseTests(RowCase):
    def test_dismissing_a_unit_does_not_hide_a_stall(self):
        for leg in lw.LEGS:
            with self.subTest(leg=leg):
                row = play(Contender("a", policy=dismiss), IDLE, Plan(window_s=60, stall_s=35), leg=leg)
                self.assertNoResult(row, "unresolved", "diagnostic_window")
                self.assertEqual(row["progress"]["state"], "stalled")
                self.assertEqual(row["progress"]["channels"]["combat"]["count"], 0)
                self.assertEqual(row["first_block"]["detected_tick"], 70)
                self.assertIsNone(row["first_block"]["resumed_tick"])

    def test_clearing_a_resigned_seat_is_settlement_not_combat(self):
        row = play(Contender("a", policy=resign_late), IDLE, Plan(window_s=60, stall_s=20),
                   systems={"endgame": {"resign": {"mode": "kill"}}})
        self.assertEqual((row["status"], row["cause"], row["result"]["winner"]),
                         ("finished", "resign", "idle"))
        channels = row["progress"]["channels"]
        self.assertEqual((channels["combat"]["count"], channels["settlement"]["count"]), (0, 2))
        self.assertEqual(row["first_block"]["resumed_tick"], row["tick"])

    def test_only_losses_with_an_attacker_are_combat(self):
        def death(reason, source):
            return lw._progress(dict(event="death", reason=reason, source=source))

        self.assertEqual(death("combat", 9), "combat")
        self.assertEqual(death("carrier_lost", 9), "combat")
        for reason in ("carrier_lost", "retired", "resigned"):
            self.assertIsNone(death(reason, 0))
        self.assertEqual(lw._progress(dict(event="damage")), "combat")

    def test_real_battle_deaths_are_still_counted(self):
        seen = []
        real = lw._settlement
        with mock.patch.object(lw, "_settlement", lambda w: (seen.extend(w.events), real(w))[1]):
            row = play(Contender("rush", strategy="rush"), IDLE, Plan(window_s=1800))
        self.assertEqual((row["status"], row["cause"]), ("finished", "conquest"))
        deaths = [e for e in seen if e["event"] == "death"]
        self.assertTrue(deaths and all(e["reason"] == "combat" for e in deaths))
        self.assertEqual(row["progress"]["channels"]["combat"]["count"],
                         len(deaths) + sum(e["event"] == "damage" for e in seen))

    def test_wonder_and_captured_site_settle_for_the_contender_in_both_seats(self):
        wonder = {"endgame": {"wonder": {"kinds": ["house"], "hold_s": 20}}}
        site = {"endgame": {}, "objectives": {
            "sites": [dict(id=1, pos=[34, 34], radius=3, capture_s=1)],
            "site_rules": dict(required=1, hold_s=5)}}
        for cause, systems, a in (("wonder", wonder, Contender("a", strategy="balanced")),
                                  ("objective", site, Contender("a", policy=march))):
            for leg, seat in zip(lw.LEGS, (1, 2)):
                with self.subTest(cause=cause, leg=leg):
                    row = play(a, IDLE, leg=leg, systems=systems)
                    self.assertEqual((row["status"], row["cause"]), ("finished", cause))
                    self.assertEqual(row["result"], dict(outcome="win", winner="a", winner_seats=[seat]))
                    self.assertGreater(row["progress"]["channels"]["settlement"]["count"], 0)


class SupervisionTests(RowCase):
    @unittest.skipUnless(os.name == "nt", "Windows process handles")
    def test_exit_probe_does_not_signal_a_running_windows_worker(self):
        ctx = lw.get_context("spawn")
        release = ctx.Event()
        worker = ctx.Process(target=release.wait, args=(30,))
        worker.start()
        closed = False
        try:
            with mock.patch.object(os, "kill", side_effect=AssertionError("unexpected PID signal")):
                # A cleanup that returns without closing a live child must fail the observation.
                with mock.patch.object(lw, "_stop", return_value=None), timed_stops() as live:
                    lw._stop(worker)
                self.assertFalse(live[0].gone)
                self.assertTrue(worker.is_alive())
                release.set()
                worker.join(20)
                self.assertEqual(worker.exitcode, 0)
                with timed_stops() as exited:
                    code = lw._stop(worker)
                closed = True
                self.assertEqual(code, 0)
                self.assertTrue(exited[0].gone)
                with self.assertRaises(ValueError):
                    _ = worker.sentinel
        finally:
            release.set()
            if not closed:
                lw._stop(worker)

    def test_a_timeout_keeps_the_evidence_received_so_far(self):
        begin = time.monotonic()
        with timed_stops() as stops:
            row, _ = supervised(Contender("a", policy=refused_then_hangs), IDLE,
                                Plan(window_s=300, wall_s=6, sample_s=10, stall_s=20))
        self.assertWall(row, stops[0], time.monotonic() - begin)
        self.assertGreaterEqual(row["wall"]["elapsed_s"], 6)
        self.assertLess(stops[0].seconds, lw.JOIN_S)  # killed first, so no grace period
        self.assertNoResult(row, "engine_timeout", "wall_clock")
        self.assertEqual((row["first_rejection"]["tick"], row["first_rejection"]["item"]), (0, "knight"))
        self.assertEqual((row["first_block"]["detected_tick"], row["first_block"]["resumed_tick"]),
                         (40, None))
        self.assertEqual([s["tick"] for s in row["progress"]["samples"]], [0, 24, 48])
        self.assertEqual((row["progress"]["state"], row["wall"]["phase"], row["wall"]["worker_killed"]),
                         ("unknown", "play", True))

    def test_startup_expiry_has_its_own_cause(self):
        def late(pipe, inbox):
            with pipe:
                inbox.put(("ready", None, time.monotonic() + 1000))

        plan = Plan(window_s=30)
        begin = time.monotonic()
        with mock.patch.object(lw, "STARTUP_S", .01), timed_stops() as stops:
            rows = [supervised(IDLE, Contender("a", policy=resign_late), plan)[0]]
        self.assertWall(rows[0], stops[0], time.monotonic() - begin)
        with mock.patch.object(lw, "_receive", late):
            rows.append(supervised(IDLE, Contender("a", policy=resign_late), plan)[0])
        for row in rows:
            self.assertNoResult(row, "engine_error", "startup_timeout")
            self.assertEqual((row["error"]["code"], row["error"]["phase"], row["error"]["exit_code"]),
                             ("startup_timeout", "startup", None))
            self.assertEqual(row["wall"]["phase"], "startup")

    def test_a_worker_that_will_not_exit_cannot_hold_up_its_result(self):
        rows = []
        for grace in (.75, .1):
            with self.subTest(grace=grace):
                begin = time.monotonic()
                with mock.patch.object(lw, "JOIN_S", grace), timed_stops() as stops:
                    row, _ = supervised(Contender("a", policy=lingers), IDLE, Plan(window_s=5))
                outside = time.monotonic() - begin
                self.assertLess(outside, 60)
                self.assertNoResult(row, "unresolved", "diagnostic_window")
                self.assertTrue(row["reproducible"] and row["wall"]["worker_killed"])
                self.assertIsNone(stops[0].code)
                self.assertGreaterEqual(stops[0].seconds, grace)
                self.assertGreaterEqual(row["wall"]["cleanup_elapsed_s"], grace)
                self.assertWall(row, stops[0], outside)
                rows.append(row)
        self.assertNotEqual(rows[0]["wall"], rows[1]["wall"])
        self.assertEqual(rows[0]["digest"], rows[1]["digest"])

    def test_an_orderly_exit_is_timed_without_a_kill(self):
        begin = time.monotonic()
        with timed_stops() as stops:
            row, _ = supervised(Contender("a", policy=resign_late), IDLE, Plan(window_s=60))
        self.assertEqual((row["status"], row["cause"]), ("finished", "resign"))
        self.assertEqual((stops[0].code, row["wall"]["worker_killed"]), (0, False))
        self.assertLess(stops[0].seconds, lw.JOIN_S)
        self.assertGreater(row["wall"]["cleanup_elapsed_s"], 0)
        self.assertWall(row, stops[0], time.monotonic() - begin)

    def test_a_lost_worker_keeps_its_exit_code_and_its_cleanup_time(self):
        begin = time.monotonic()
        with timed_stops() as stops:
            row, _ = supervised(Contender("a", policy=vanish), IDLE, Plan(window_s=5))
        self.assertNoResult(row, "engine_error", "worker_lost")
        self.assertEqual((stops[0].code, row["error"]["exit_code"], row["wall"]["worker_killed"]),
                         (7, 7, False))
        self.assertWall(row, stops[0], time.monotonic() - begin)

    def test_a_worker_keeps_its_own_exit_code_and_its_text_to_itself(self):
        row, log = supervised(Contender("a", policy=interrupts), IDLE, Plan(window_s=5))
        self.assertNoResult(row, "engine_error", "worker_lost")
        self.assertEqual((row["error"]["exit_code"], row["wall"]["worker_killed"], log), (1, False, ""))
        row, log = supervised(IDLE, Contender("a", policy=exits), Plan(window_s=5))
        self.assertNoResult(row, "script_error", "scan")
        self.assertEqual((row["error"]["kind"], row["error"]["seat"], log), ("PolicyError", 2, ""))

    @unittest.skipUnless(hasattr(os, "fork") and Path("/proc/self/stat").exists(), "needs fork and /proc")
    def test_descendants_of_a_lost_worker_are_stopped(self):
        with TemporaryDirectory() as temp:
            note = Path(temp) / "pid"
            with mock.patch.dict(os.environ, LW_TEST_PID=str(note)), mock.patch.object(lw, "JOIN_S", 1):
                row, _ = supervised(Contender("a", policy=orphans), IDLE, Plan(window_s=5, wall_s=60))
            self.assertNoResult(row, "engine_error", "worker_lost")
            self.assertEqual(row["error"]["exit_code"], 7)
            stat = Path("/proc") / note.read_text() / "stat"
            for _ in range(100):
                try:
                    if stat.read_text().rpartition(")")[2].split()[0] == "Z":
                        break  # killed, only waiting for init to collect it
                except OSError:
                    break
                time.sleep(.05)
            else:
                self.fail("a descendant is still running")


class PinnedInputTests(RowCase):
    def test_editing_a_dependency_between_the_legs_changes_nothing(self):
        real = lw.supervise
        with TemporaryDirectory(prefix="PRIVATE_DIR") as temp:
            root = Path(temp)
            (root / "PRIVATE_entry.per").write_text('(load "PRIVATE_part")')
            part = root / "PRIVATE_part.per"

            def run(text, edit=None):
                part.write_text(text)

                def leg(job):
                    row = real(job)
                    if edit is not None:
                        part.write_text(edit)
                    return row
                with mock.patch.object(lw, "supervise", leg):
                    return lw.diagnose(Contender("a", package=Package(
                        Directory(root), "PRIVATE_entry.per")), IDLE, Plan(window_s=2))

            resign, wait = "(defrule (true) => (resign))", "(defrule (true) => (disable-self))"
            edited, steady, other = run(resign, wait), run(resign), run(wait)
        self.assertEqual([r["status"] for r in edited["games"]], ["finished"] * 2)
        self.assertEqual(edited["digest"], steady["digest"])
        self.assertEqual(edited["config_digest"], steady["config_digest"])
        self.assertEqual([r["status"] for r in other["games"]], ["unresolved"] * 2)
        self.assertNotEqual(other["config_digest"], steady["config_digest"])
        self.assertNotIn("PRIVATE", json.dumps([edited, steady, other]))

    def test_scripts_that_fail_to_load_remain_distinguishable(self):
        reports = [lw.diagnose(script("a", text), IDLE, Plan(window_s=2))
                   for text in ("(defrule (true) => ", "(defrule (false) => ")]
        for report in reports:
            for row in report["games"]:
                self.assertNoResult(row, "script_error", "load")
        self.assertNotEqual(*(r["config_digest"] for r in reports))

    def test_a_source_that_raises_is_a_load_error_of_its_seat(self):
        report = lw.diagnose(Contender("a", package=Package(BrokenSource(), "ai.per")), IDLE,
                             Plan(window_s=2))
        for row, seat in zip(report["games"], (1, 2), strict=True):
            self.assertNoResult(row, "script_error", "load")
            self.assertEqual((row["error"]["seat"], row["error"]["code"]), (seat, "package_read_failed"))
        self.assertNotIn("PRIVATE", json.dumps(report))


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

    def test_script_shares_are_carried_out_only_on_request(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "shares.per"
            path.write_text("(defrule (true) => (set-strategic-number sn-food-gatherer-percentage 100)"
                            " (disable-self))")

            def run(*args):
                out = StringIO()
                with redirect_stdout(out), redirect_stderr(StringIO()):
                    code = lw.main(["--a", f"script:{path}", "--b", "idle", "--window-s", "40", "--sample-s", "10",
                                    "--allow-approximate", "--stdout-only", *args])
                self.assertEqual(code, 0)
                report = json.loads(out.getvalue())
                schedule = report["config"]["plan"]["schedule"]
                return schedule["auto_gather"], sum(
                    row["progress"]["samples"][-1]["seats"][seat]["delivered"]
                    for row, seat in zip(report["games"], "12"))
            self.assertEqual(run(), (False, 0))
            mode, delivered = run("--script-shares")
            self.assertEqual(mode, "shares")
            self.assertGreater(delivered, 0)
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                lw.main(["--a", f"script:{path}", "--script-shares", "--stdout-only"])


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

    def test_rejected_arguments_quote_no_input(self):
        def reject(*args):
            out, err = StringIO(), StringIO()
            with redirect_stdout(out), redirect_stderr(err), self.assertRaises(SystemExit) as stop:
                lw.main(["--window-s", "3", *args])
            self.assertEqual((stop.exception.code, out.getvalue()), (2, ""))
            self.assertNotIn("PRIVATE", err.getvalue())
            return err.getvalue()

        with TemporaryDirectory(prefix="PRIVATE_DIR") as temp, \
                mock.patch.object(lw, "supervise") as run:
            path = Path(temp) / "PRIVATE.json"
            path.write_text(json.dumps(dict(openings(), base="PRIVATE_BUILDING")))
            self.assertIn("output file already exists", reject("--output", str(path)))
            self.assertIn("openings or match settings", reject("--openings", str(path)))
            self.assertIn("the rules", reject("--rules", str(path)))
            self.assertIn("not defined by the rules", reject("--civ-a", "PRIVATE_CIV"))
            self.assertIn("invalid use of --wall-s", reject("--wall-s", "PRIVATE"))
            self.assertIn("integer seeds", reject("--seeds", "PRIVATE"))
            reject(str(path))
            path.write_text("PRIVATE")
            self.assertIn("readable JSON", reject("--rules", str(path)))
            run.assert_not_called()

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
