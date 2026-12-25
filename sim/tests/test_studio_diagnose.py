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

from sim.match import Match
from sim.per.host_catalog import Catalog
from sim.per.host_controller import SHARES
from sim.per.host_match import Package, Schedule, ScriptMatch
from sim.per.language import ScriptError
from sim.per.sources import MappingSource
from sim.studio.battle import Battle
from sim.studio.diagnose import VERDICTS, diagnose, main, observe, verdict
from sim.studio.packages import LocalAI
from sim.studio.scenes import build
from sim.tests import studio_standin as standin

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

    def test_each_cause_from_its_evidence(self):
        base = dict(from_tick=0, to_tick=40, scans=20, workers=3, active_workers=0, stuck_workers=0,
                    idle_worker_ticks=120, delivered=[0.] * 4, gatherer_shares={}, accepted={}, rejected={},
                    blocked={}, defaults={})
        for expected, change in (
                ("paused", dict(to_tick=0, scans=0)), ("not_scanned", dict(scans=0)),
                ("no_workers", dict(workers=0)), ("working", dict(delivered=[0., 5., 0., 0.])),
                ("underway", dict(active_workers=1)), ("unreachable", dict(stuck_workers=2)),
                ("orders_rejected", dict(rejected={"gather/conflict": 3})),
                ("host_limited", dict(blocked={"up-build/no_managed_site": 2})),
                ("host_limited", dict(defaults={"private:unknown:7": 2})),
                ("script_quiet", {}), ("script_quiet", dict(blocked={"train/insufficient_resources": 9}))):
            with self.subTest(expected=expected, change=change):
                self.assertEqual(verdict({**base, **change}), expected)
                self.assertIn(expected, VERDICTS)
        self.assertEqual(verdict(base, error=True), "script_error")
        self.assertEqual(verdict({**base, "gatherer_shares": {"x": 60}}, executes_shares=False),
                         "shares_not_executed")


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
