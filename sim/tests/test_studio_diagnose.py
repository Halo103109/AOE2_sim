"""Villagers that stand still: the fix for ignored gatherer shares, and what the diagnosis says.

Every script here is a short public stand-in on stand-in rules. Nothing in this file is
evidence about a third-party AI or about Build 188329.
"""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from dataclasses import asdict
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.match import Match
from sim.native import unified
from sim.per.host_catalog import Catalog
from sim.per.host_controller import HostController, SHARES
from sim.per.host_match import Package, Schedule, ScriptMatch
from sim.per.language import ScriptError
from sim.per.sources import MappingSource
from sim.studio.battle import Battle
from sim.studio.diagnose import VERDICTS, diagnose, main, observe, verdict
from sim.studio.packages import LocalAI
from sim.studio.scenes import Scenario, build
from sim.tests import studio_standin as standin
from sim.tests.test_gather_access import LIBRARY, NEAR, RULES as REF_RULES, Scene, W, H, mirrored
from sim.tests.test_host_vm import script as per_script
from sim.per import Seat

SET_SHARES = """
(defrule (true) =>
  (set-strategic-number sn-food-gatherer-percentage 60)
  (set-strategic-number sn-wood-gatherer-percentage 40)
  (set-strategic-number sn-gold-gatherer-percentage 0)
  (set-strategic-number sn-stone-gatherer-percentage 0)
  (enable-timer 1 10)
  (disable-self))
"""
CLOCK = """
(defrule (timer-triggered 1) => (disable-timer 1) (enable-timer 1 10) (up-modify-goal 5 c:+ 1))
"""
GROW = """
(defrule (can-train villager) => (train villager))
(defrule (housing-headroom < 3) (can-build house) => (build house))
"""
ECONOMY = SET_SHARES + CLOCK + GROW
DIRECT = """
(defrule (true) =>
  (up-full-reset-search) (up-find-local c: villager c: 10)
  (up-filter-status c: status-resource c: list-active) (up-find-resource c: food c: 1)
  (up-target-objects 0 action-default -1 -1)
  (disable-self))
"""
WOOD = "(defrule (true) => (set-strategic-number sn-wood-gatherer-percentage 100) (disable-self))"


def package(text, *, approximate=True, gather=False):
    return LocalAI("Probe", MappingSource({"p": text.encode()}), "p", approximate=approximate, gather=gather)


class Case(unittest.TestCase):
    def setUp(self):
        self.enterContext(standin.pinned())
        self.profile = standin.profiles()["match"]

    def config(self, **changes):
        return dict(dict(mode="match", limit_s=600, seed=41, seats=[dict(ai="p"), dict(ai="p")]), **changes)

    def run_script(self, text, *, seconds=60, window_s=20, verify=False, **options):
        return diagnose(self.config(), self.profile, {"p": package(text, **options)},
                        seconds=seconds, window_s=window_s, verify=verify)


class Repair(Case):
    def test_both_seats_scan_move_gather_and_store_on_every_path(self):
        r = self.run_script(ECONOMY, seconds=120, window_s=30, verify=True)
        self.assertTrue(r["ok"], r["verified"])
        self.assertTrue(r["verified"]["identical"])
        # Uninterrupted, paused and resumed, restored into a new Battle, and without Studio.
        for path in ("paused", "restored", "headless"):
            self.assertEqual(r["verified"][path], r["state"], path)
        for row in r["seats"].values():
            self.assertEqual((row["scans"], row["scan_gaps"]), (120, {"2": 119}))
            self.assertEqual([w["scans"] for w in row["windows"]], [30] * 4)
            self.assertGreaterEqual(row["delivering_windows"], 3)
            for w in row["windows"][1:]:
                self.assertEqual(w["verdict"], "working")
                self.assertTrue(w["distance"] > 0 and w["collected"][0] > 0 and w["delivered"][0] > 0)
                self.assertEqual(w["active_workers"], w["workers"])
            # The script itself trains and builds. Only the choice of site is the host's.
            self.assertGreater(row["accepted_by"]["script"], 0)
            self.assertGreater(row["accepted_by"]["helper"], 0)
            self.assertGreater(row["windows"][-1]["workers"], 3)

    def test_nothing_is_assigned_without_positive_shares(self):
        """Not a built-in AI: a quiet script stays quiet, unlike with the full helper."""
        zero = SET_SHARES.replace("percentage 60", "percentage 0").replace("percentage 40", "percentage 0")
        for text in (zero + CLOCK, "(defrule (true) => (enable-timer 1 10) (disable-self))" + CLOCK):
            row = self.run_script(text)["seats"]["1"]
            self.assertEqual((row["verdict"], row["accepted_by"]), ("script_quiet", {}))
            self.assertEqual(row["scans"], 60)
            self.assertEqual(row["windows"][-1]["distance"], 0)
        helped = self.run_script(CLOCK, gather=True)["seats"]["1"]
        self.assertGreater(helped["accepted_by"]["helper"], 0)

    def test_direct_orders_of_the_script_are_kept(self):
        battle = Battle(build(self.config(), self.profile, scripts={"p": package(DIRECT + WOOD)}))
        battle.advance(1)
        w = battle.world
        first = {u.id: u.order for u in w.units.values() if u.kind == "villager"}
        self.assertTrue(any(o.verb == "gather" and w.nodes[o.target].kind == "food" for o in first.values()))
        battle.advance(40)
        self.assertFalse(battle.error)
        for key, order in first.items():
            if order.verb == "gather" and w.nodes[order.target].kind == "food":
                self.assertEqual(w.units[key].order, order)

    def test_strict_package_is_unchanged_and_named(self):
        r = self.run_script(ECONOMY, approximate=False)
        self.assertEqual(r["scripts"]["1"]["labor"], False)
        row = r["seats"]["1"]
        self.assertEqual((r["ok"], row["verdict"]), (False, "shares_not_executed"))
        self.assertNotIn("helper", row["accepted_by"])
        self.assertIn("允许实验近似", row["meaning"])

    def test_headless_option_and_old_inputs(self):
        self.assertEqual(asdict(Schedule()), dict(every=2, budget=3_000_000, allow_approximate=False,
                                                  auto_gather=False, between_scans=False, batch_misses=True))
        for bad in ("share", 1, None):
            with self.assertRaises(ValueError):
                Schedule(auto_gather=bad)
        pack = Package(MappingSource({"p": ECONOMY.encode()}), "p")

        def play(**options):
            game = ScriptMatch(Match(limit_s=60), {1: pack, 2: pack}, schedule=Schedule(**options))
            game.run(40)
            return game.report()["scripts"]["2"]
        report = play(auto_gather=SHARES, allow_approximate=True)
        self.assertGreater(report["accepted"]["helper/gather"], 0)
        self.assertEqual(report["approximation_tags"], {"labor": 1})
        self.assertNotIn("helper/gather", play()["accepted"])
        # Choosing the site is an approximation, so a strict run refuses it by name.
        with self.assertRaisesRegex(ScriptError, "labor:gatherer-shares"):
            play(auto_gather=SHARES)


class Causes(Case):
    def test_script_error_stops_with_its_rule(self):
        broken = ECONOMY + "(defrule (game-time > 9) => (up-made-up-action 1))"
        r = self.run_script(broken)
        row = r["seats"]["1"]
        self.assertTrue(r["stopped"] and not r["ok"])
        self.assertEqual(row["verdict"], "script_error")
        self.assertEqual({k: row["first_failure"][k] for k in ("kind", "tick", "rule", "operation")},
                         dict(kind="missing-handler", tick=20, rule=4, operation="up-made-up-action"))
        self.assertEqual(row["last_scan_tick"], 18)

    def test_waiting_rule_names_its_condition(self):
        r = self.run_script("(defrule (true) (game-time > 900) (can-train villager) => (train villager))")
        row = r["seats"]["1"]
        self.assertEqual(row["verdict"], "script_quiet")
        self.assertEqual(row["waiting_for"], dict(order_rules=dict(waiting=1), first_unmet={"game-time": 1}))

    def test_walled_in_worker_is_not_reported_as_work(self):
        battle = Battle(build(self.config(), self.profile, scripts={"p": package(DIRECT)}))
        w = battle.world
        # Water around every worker of seat 1, before anything has moved.
        workers = [u for u in w.units.values() if u.owner == 1 and u.kind == "villager"]
        inside = {(int(u.x), int(u.y)) for u in workers}
        for x, y in inside:
            for cell in ((x + i, y + j) for i in (-1, 0, 1) for j in (-1, 0, 1)):
                if cell not in inside:
                    w.grid.solid.setdefault(cell, -1)
        seats, _ = observe(battle, 60, window_s=20)
        self.assertFalse(battle.error)
        last = seats[1].rows[-1]
        self.assertEqual((last["verdict"], last["distance"], last["collected"]), ("unreachable", 0, [0.] * 4), last)
        self.assertNotEqual(seats[2].rows[-1]["verdict"], "unreachable")

    def _cliff_battle(self, seat, text, *, period=2, auto_gather=False):
        """Public cliff ring around NEAR wood (400); worker stands within sight at tick 0."""
        # Worker at (15.5, 8.5) is outside cliff ring (x=16..22, y=4..10) and within sight 5 of NEAR (19.5, 7.5).
        s = Scene("cliff", seat=seat, policy=False, crew=[(15.5, 8.5)],
                  nodes={"near": ("wood", NEAR, 400)})
        s.w.tick = 0
        s.w.events.clear()
        s.w.counts.clear()
        s.w._dirty = True
        s.w._refresh()
        ai = HostController(
            per_script(text),
            Seat(seat, s.rows, {seat: s.home, s.foe: s.at(W - 3, H - 2)}, facing=s.facing),
            rules=REF_RULES, auto_gather=auto_gather, allow_approximate=True,
        )
        controllers = {seat: ai, s.foe: lambda view: ()}
        periods = {seat: period, s.foe: 2}
        scripts = {seat: dict(label="Probe", civ="", digest=ai.script.digest, defines=[],
                              rules=len(ai.script.rules), approximate=True, gather=bool(auto_gather),
                              labor=auto_gather)}
        scenario = Scenario(dict(mode="match"), "match", [dict(ai="p"), dict(ai="builtin")], 0, False,
                            s.w, controllers, periods, scripts, Match(limit_s=2000))
        return Battle(scenario), s

    @mirrored
    def test_cliff_ring_single_and_two_windows_report_unreachable_from_window_zero(self, seat):
        """Issue #100 C: single 20s window and first of two 20s windows must both report unreachable."""
        gather_wood = """
        (defrule (true) =>
          (up-full-reset-search) (up-find-local c: villager c: 1)
          (up-filter-status c: status-ready c: list-active)
          (up-find-resource c: wood c: 1)
          (up-target-objects 0 action-default -1 -1)
          (disable-self))
        """
        for total_s, expected_windows in ((20, 1), (40, 2)):
            with self.subTest(total_s=total_s):
                battle, s = self._cliff_battle(seat, gather_wood)
                seats, _ = observe(battle, total_s, window_s=20)
                self.assertFalse(battle.error)
                rows = seats[seat].rows
                self.assertEqual(len(rows), expected_windows)
                first = rows[0]
                self.assertEqual(first["accepted"], {"gather": 1})
                self.assertEqual(first["worker_accepted"], {"gather": 1})
                self.assertEqual((first["stuck_workers"], first["verdict"]), (1, "unreachable"), first)
                self.assertEqual((first["distance"], first["collected"], first["delivered"]),
                                 (0.0, [0.] * 4, [0.] * 4))
                self.assertEqual(s.left("near"), 400)
                self.assertEqual(s.w.units[s.crew[0]].blocked, total_s * s.w.hz)
                if expected_windows == 2:
                    self.assertEqual((rows[1]["stuck_workers"], rows[1]["verdict"]), (1, "unreachable"))

    @mirrored
    def test_mid_window_blocked_gather_is_still_reported_unreachable(self, seat):
        delayed_gather = """
        (defrule (game-time >= 2) =>
          (up-full-reset-search) (up-find-local c: villager c: 1)
          (up-filter-status c: status-ready c: list-active)
          (up-find-resource c: wood c: 1)
          (up-target-objects 0 action-default -1 -1)
          (disable-self))
        """
        battle, s = self._cliff_battle(seat, delayed_gather)
        seats, _ = observe(battle, 20, window_s=20)
        row = seats[seat].rows[0]
        self.assertEqual(row["accepted"], {"gather": 1})
        self.assertEqual((row["stuck_workers"], row["verdict"], row["distance"]), (1, "unreachable", 0.0), row)

    def test_distinct_causes_quiet_vs_no_progress_vs_unreachable_vs_not_scanned(self):
        # 1) orders_no_progress: accepted move to worker's exact position with auto_gather=False -> 0 displacement.
        noop_move = """
        (defrule (true) =>
          (set-strategic-number 292 6)
          (up-full-reset-search) (up-find-local c: villager c: 10)
          (up-set-target-object search-local c: 0)
          (up-get-object-data 38 50)
          (up-get-object-data 39 51)
          (up-target-point 50 action-move -1 -1))
        """
        battle_np, _ = self._cliff_battle(1, noop_move, auto_gather=False)
        seats_np, _ = observe(battle_np, 10, window_s=10)
        row_np = seats_np[1].rows[0]
        self.assertGreater(row_np["worker_accepted"].get("move", 0), 0)
        self.assertEqual((row_np["distance"], row_np["stuck_workers"], row_np["verdict"]),
                         (0.0, 0, "orders_no_progress"), row_np)

        # 2) script_quiet: scanning normally with no worker orders accepted.
        battle_q, _ = self._cliff_battle(1, "(defrule (true) => (do-nothing))")
        seats_q, _ = observe(battle_q, 10, window_s=10)
        self.assertEqual(seats_q[1].rows[0]["verdict"], "script_quiet")

        # 3) not_scanned: period exceeds window so window 1 has scans == 0 while time advances.
        battle_ns, _ = self._cliff_battle(1, "(defrule (true) => (do-nothing))", period=40)
        seats_ns, _ = observe(battle_ns, 20, window_s=10)
        self.assertEqual(seats_ns[1].rows[0]["scans"], 1)
        self.assertEqual((seats_ns[1].rows[1]["scans"], seats_ns[1].rows[1]["verdict"]), (0, "not_scanned"))

    def test_first_tick_baseline_captures_tick0_to_tick1_displacement(self):
        """Without the pre-loop baseline, a 1-second (2-tick) window missed half the movement."""
        r = self.run_script(DIRECT, seconds=1, window_s=1)
        row = r["seats"]["1"]["windows"][0]
        self.assertEqual((row["from_tick"], row["to_tick"]), (0, 2))
        self.assertGreater(row["distance"], 0.5)
        self.assertEqual(row["verdict"], "underway")

    def test_repeated_near_point_move_with_shares_works_on_every_studio_path(self):
        """Public stand-in reproducing repeated exact-spot moves alongside positive shares."""
        noop_with_shares = ECONOMY + """
        (defrule (true) =>
          (set-strategic-number 292 6)
          (up-full-reset-search) (up-find-local c: villager c: 10)
          (up-remove-objects search-local object-data-action != -1)
          (up-set-target-object search-local c: 0)
          (up-get-object-data 38 50)
          (up-get-object-data 39 51)
          (up-target-point 50 action-move -1 -1))
        """
        for gather in (False, True):
            with self.subTest(gather=gather):
                r = self.run_script(noop_with_shares, seconds=120, window_s=30, verify=True,
                                    approximate=True, gather=gather)
                self.assertTrue(r["ok"], r)
                self.assertTrue(r["verified"]["identical"])
                for row in r["seats"].values():
                    self.assertGreater(row["accepted_by"]["helper"], 0)
                    self.assertGreaterEqual(row["delivering_windows"], 2)

    def test_wildlife_scene_verifies_identically_across_studio_and_headless_paths(self):
        r = diagnose(self.config(wildlife=True), self.profile, {"p": package(ECONOMY, approximate=True)},
                     seconds=120, window_s=30, verify=True)
        self.assertTrue(r["ok"], r)
        self.assertTrue(r["verified"]["identical"], r["verified"])
        for path in ("paused", "restored", "headless"):
            self.assertEqual(r["verified"][path], r["state"], path)

    def test_each_cause_from_its_evidence(self):
        base = dict(from_tick=0, to_tick=40, scans=20, workers=3, active_workers=0, stuck_workers=0,
                    idle_worker_ticks=120, delivered=[0.] * 4, gatherer_shares={}, accepted={}, rejected={},
                    blocked={}, defaults={})
        for expected, change in (
                ("paused", dict(to_tick=0, scans=0)), ("not_scanned", dict(scans=0)),
                ("no_workers", dict(workers=0)), ("working", dict(delivered=[0., 5., 0., 0.])),
                ("underway", dict(active_workers=1)), ("unreachable", dict(stuck_workers=2)),
                ("orders_rejected", dict(rejected={"gather/conflict": 3})),
                ("orders_no_progress", dict(accepted={"move": 4})),
                ("orders_no_progress", dict(accepted={"gather": 1})),
                ("host_limited", dict(blocked={"up-build/no_managed_site": 2})),
                ("host_limited", dict(defaults={"private:unknown:7": 2})),
                ("script_quiet", {}), ("script_quiet", dict(accepted={"train": 1})),
                ("script_quiet", dict(blocked={"train/insufficient_resources": 9}))):
            with self.subTest(expected=expected, change=change):
                self.assertEqual(verdict({**base, **change}), expected)
                self.assertIn(expected, VERDICTS)
        self.assertEqual(verdict(base, error=True), "script_error")
        self.assertEqual(verdict({**base, "gatherer_shares": {"x": 60}}, executes_shares=False),
                         "shares_not_executed")


@unittest.skipUnless(LIBRARY, "set SIM_NATIVE_LIBRARY to a library built from sim/native")
class NativeDiagnoseTests(unittest.TestCase):
    @mirrored
    def test_rust_and_python_agree_on_cliff_ring_first_window(self, seat):
        self.assertEqual(unified.provenance(LIBRARY)["library"]["problems"], [])
        gather_wood = """
        (defrule (true) =>
          (up-full-reset-search) (up-find-local c: villager c: 1)
          (up-filter-status c: status-ready c: list-active)
          (up-find-resource c: wood c: 1)
          (up-target-objects 0 action-default -1 -1)
          (disable-self))
        """

        def play():
            battle, s = Causes._cliff_battle(None, seat, gather_wood)
            seats, _ = observe(battle, 20, window_s=20)
            return seats[seat].rows, s.w.checksum()

        expected = play()
        with unified.use_modules(LIBRARY) as kit:
            self.assertEqual(play(), expected)
        report = kit.report()
        self.assertEqual({row["backend"] for name, row in report.items() if name in ("core", "command")},
                         {"rust"}, report)


class Command(Case):
    def test_registered_script_is_read_and_nothing_is_written(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            standin.write(folder)
            (folder / "secret-name.per").write_text(ECONOMY, encoding="utf8")
            (folder / "ai.json").write_text(json.dumps({"p": dict(
                root=".", entry="secret-name.per", label="替身", approximate=True)}), encoding="utf8")
            before = {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()}
            common = ["--profiles", tmp, "--data-dir", tmp, "--ai-config", str(folder / "ai.json")]

            def call(*args):
                out, err = StringIO(), StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    code = main([*common, *args])
                return code, out.getvalue(), err.getvalue()
            self.assertEqual(call("--list"), (0, "p\t替身\t近似\t派工=shares\n", ""))
            code, out, err = call("--ai", "p", "--seconds", "60", "--window", "30")
            self.assertEqual(code, 0, err)
            self.assertTrue(json.loads(out)["ok"])
            self.assertIn("席位 2：", err)
            for private in ("secret-name", tmp, "替身", "defrule"):
                self.assertNotIn(private, out)
            self.assertEqual(call("--ai", "missing")[0], 2)
            self.assertEqual({p: p.read_bytes() for p in folder.rglob("*") if p.is_file()}, before)


if __name__ == "__main__":
    unittest.main()
