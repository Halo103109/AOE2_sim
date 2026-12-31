"""Public inputs only. No official source files, data or host approvals."""
from contextlib import redirect_stdout
from copy import deepcopy
from dataclasses import replace
from io import StringIO
import json
import os
from unittest import TestCase
from unittest.mock import patch

from sim import converted
from sim.per.sources import MappingSource
from sim.rules import digest
from sim.studio.packages import LocalAI
from sim.tests import studio_standin as standin
from tools import standard_probe as probe
from tools.behavior_profile import build_research

SOURCE = b"""
(include "example.xs")
#load-if-defined DIFFICULTY-EASY
(defrule (difficulty == easy) =>
  (xs-script-call "Stamp") (set-strategic-number sn-food-gatherer-percentage 100)
  (set-difficulty-parameter 1 100) (set-difficulty-parameter 0 100)
  (disable-self))
#end-if
#load-if-defined DIFFICULTY-MODERATE
(defrule (difficulty == moderate) => (xs-script-call "Stamp") (disable-self))
#end-if
(defrule (can-train villager) => (train villager) (disable-self))
(defrule (can-build house) => (build house) (disable-self))
"""


class StandardProbe(TestCase):
    def setUp(self):
        self.enterContext(standin.pinned())
        book = deepcopy(standin.BOOK)
        del book["economy"]["gather_access"]
        book["systems"].pop("navigation", None)
        book["systems"]["projectiles"] = {}
        self.enterContext(patch.object(converted, "BOOK", digest(book)))
        self.pair = replace(standin.profiles()["match"], options=book)

    def build(self, *, control=False, reactions=False, diagnostic=True, source=SOURCE, age=1, **options):
        package = MappingSource({"entry.per": source, "example.xs": b"void Stamp(){ xsSetGoal(9, 41); }"})
        ai = LocalAI("Example", package, "entry.per", approximate=diagnostic)
        seat = dict(ai="p", age=age, difficulty="moderate" if control else "standard")
        cfg = dict(mode="match", seed=771, limit_s=5400, seats=[seat.copy(), seat.copy()])
        return build_research(cfg, self.pair, scripts={"p": ai}, variant="baseline", trace=True,
                              posture=reactions, reactions=reactions, **options)

    def test_identity_binds_level_seat_package_labor_and_combat(self):
        def claim(**kwargs):
            return probe.identity(self.build(**kwargs), self.build(control=True, **kwargs), "1"*64)

        record = claim()
        registered = digest(record)
        self.assertEqual((record["difficulty"], record["symbol"], record["value"]),
                         ("standard", "difficulty-easy", 3))
        self.assertNotEqual(record["seats"][0]["program"], record["seats"][1]["program"])
        self.assertFalse(record["training_eligible"])
        self.assertFalse(record["calibrated"])
        for other in (dict(record, difficulty="extreme"), dict(record, package="2"*64),
                      dict(record, seats=record["seats"][::-1]), claim(diagnostic=False), claim(reactions=True)):
            with self.assertRaises(probe.CheckFailed):
                probe.pin(registered, digest(other), "identity")
        with self.assertRaisesRegex(probe.CheckFailed, "expansion"):
            probe.identity(self.build(control=True), self.build(), "1"*64)
        with self.assertRaisesRegex(probe.CheckFailed, "expansion"):
            probe.identity(self.build(), self.build(), "1"*64)

    def test_strict_failure_of_one_seat_never_advances_either(self):
        game = self.build(diagnostic=False)
        self.assertEqual(probe.refusals(game), [
            dict(seat=k, tick=0, pc=0, operation="set-difficulty-parameter",
                 approximate=True, rollback=True) for k in (1, 2)])
        self.assertEqual(game.world.tick, 0)
        self.assertFalse(game.orders)
        self.assertTrue(all(c.last_view is None for c in game.s.controllers.values()))

    def test_real_strict_boundaries_and_no_partial_settings(self):
        text = b"""
(defconst outside 7300)
(defrule (true) => (set-difficulty-parameter 0 100) (set-difficulty-parameter 1 100))
(defrule (true) => (up-set-defense-priority c: -398 c: 100)
  (up-set-defense-priority c: house c: 240) (up-set-offense-priority c: house c: 4))
(defrule (true) => (set-strategic-number outside 99))
"""
        settings = dict(script_groups=True, script_priority_defaults=True, script_gaia_counts=True)
        for expected, opts in enumerate(({}, dict(reactions=True), dict(reactions=True, **settings))):
            game = self.build(diagnostic=False, source=text, **opts)
            before = game.world.checksum()
            refused = probe.refusals(game)
            self.assertEqual([r["pc"] for r in refused], [expected, expected])
            self.assertTrue(all(r["rollback"] for r in refused))
            if expected == 2:
                for r in refused:
                    self.assertEqual(r["out_of_range_sn"], 7300)
                    self.assertEqual(r["before_rollback"],
                                     dict(difficulty={0: 100, 1: 100}, priority_sizes=[1, 1]))
            self.assertEqual(game.world.checksum(), before)
            for c in game.s.controllers.values():
                self.assertIsNone(c.last_view)
                self.assertFalse(c.state.memory)
        valid = self.build(source=text.split(b"(defrule (true) => (set-strategic-number")[0],
                           diagnostic=False, reactions=True, **settings)
        valid.advance(1)
        self.assertFalse(valid.error)
        for c in valid.s.controllers.values():
            self.assertEqual(c.state.memory["priorities"], {0: {70: 4}, 1: {70: 240}})
            self.assertEqual(c.state.memory["difficulty"], {0: 100, 1: 100})
            self.assertFalse(c.approximation_counts)
        valid.s.controllers[1].state.memory["priorities"][1][70] = 999
        self.assertEqual(valid.s.controllers[2].state.memory["priorities"][1][70], 240)

    def test_generated_gaia_predicates_can_drive_strict_commands_and_resume(self):
        from tools.behavior_profile import freeze_research, restore_research

        source = b"""
(defrule (cc-players-unit-type-count gaia 915 < 15000)
         (cc-players-unit-type-count 0 905 == 0)
         (can-train villager) => (train villager) (disable-self))
"""
        def fresh(enabled=True):
            return self.build(source=source, diagnostic=False, script_gaia_counts=enabled)

        rejected = fresh(False)
        self.assertEqual([r["pc"] for r in probe.refusals(rejected)], [0, 0])
        active = fresh()
        active.advance(1)
        self.assertFalse(active.error)
        for k, c in active.s.controllers.items():
            self.assertEqual(c.state.counters["gaia/upper-bound"], 1)
            self.assertEqual(c.state.counters["gaia/exact"], 1)
            self.assertFalse(c.approximation_counts)
            self.assertEqual(tuple(active.world.players[k].totals["spent"]), (50, 0, 0, 0))
        point = freeze_research(active)
        with self.assertRaisesRegex(ValueError, "do not agree"):
            restore_research(point, rejected)
        self.assertEqual(rejected.world.tick, 0)
        resumed = restore_research(point, fresh())
        for game in (active, resumed):
            game.advance(49)
            self.assertFalse(game.error)
            self.assertEqual(sum(e["event"] == "trained" for e in game.world.events), 2)
        self.assertEqual(freeze_research(active), freeze_research(resumed))

    def test_queries_payments_completions_and_restore(self):
        result = probe.short_run(self.build(), self.build(control=True), self.build)
        self.assertEqual((result["checkpoint"], result["restored_ticks"]), (294, 12))
        self.assertTrue(result["moderate_restore_refused"])
        for field in ("commands", "observations", "events", "machines"):
            self.assertRegex(result[field], "^[0-9a-f]{64}$")
        for row in result["queries"]:
            self.assertEqual([row[k]["value"] for k in ("standard", "moderate")], [3, 2])
            self.assertEqual([row[k]["xs"] for k in ("standard", "moderate")], [1, 1])
        for row in result["players"]:
            self.assertEqual(row["spent"], [50, 25, 0, 0])
            self.assertEqual(row["first"]["villager"], dict(paid=0, price=(50, 0, 0, 0), completed=50))
            self.assertEqual(row["counts"]["constructed"], 1)
            self.assertGreater(row["counts"]["delivery"], 0)
            self.assertGreater(row["assisted"], 0)
            self.assertEqual(row["rejected"], 0)

    def test_a_charge_must_match_the_accepted_command_and_ledger(self):
        for field in ("item", "cost", "spent"):
            with self.subTest(field=field):
                game = self.build()
                w = game.world
                recorder = probe.Purchases(w)
                before = {k: dict(spent=(0,)*4, refund=(0,)*4) for k in probe.SEATS}
                game.advance(1)
                if field == "spent":
                    w.players[1].totals["spent"][0] += 1
                elif field == "cost":
                    next(e for e in w.events if e["event"] == "queued")["cost"] = (0,)*4
                else:
                    next(e for e in w.events if e["event"] == "accepted" and e["verb"] == "train")["item"] = ""
                with self.assertRaises(probe.CheckFailed):
                    recorder.settle(w, before)

    def test_unresolved_call_on_first_observation_is_not_a_restore(self):
        # An original example that records its initial pass in a goal.
        source = b"""
(defrule (not (goal 102 1)) (game-time >= 6) => (xs-script-call "Absent"))
(defrule (true) => (set-goal 102 1))
""" + SOURCE

        def fresh():
            return self.build(source=source, age=2)

        result = probe.late_entry(fresh(), fresh)
        self.assertEqual([r["cold_refused"] for r in result["late_scans"]], [False, False, True, True])
        self.assertTrue(all(r["missing_xs"] and r["rollback"] for r in result["late_scans"][2:]))
        for row in result["late_scans"][2:]:
            self.assertEqual(row["site"], dict(position="action", includes=1, functions=1, case_variants=0))
        self.assertNotIn("Absent", json.dumps(result))
        self.assertTrue(result["complete_state_equal"])

    def test_missing_fact_or_case_variant_cannot_be_reported_as_an_absent_action(self):
        b = self.build(source=b'(defrule (xs-script-call "STAMP") => (set-goal 1 55))\n'+SOURCE)
        c = b.s.controllers[1]
        self.assertEqual(probe._missing_site(c, 0),
                         dict(position="fact", includes=1, functions=1, case_variants=1))
        with self.assertRaisesRegex(probe.CheckFailed, "ambiguous"):
            probe._missing_site(c, 1)

    def test_missing_or_mismatched_approval_never_starts_a_scan_or_prints_sources(self):
        control = self.build(control=True)
        target = self.build()
        with (patch.object(probe, "inputs", return_value=(None, None, "1"*64)),
              patch.object(probe, "opening", side_effect=[target, control]),
              patch.dict(os.environ, EXPECTED_STANDARD_ID="0"*64),
              patch.object(probe, "short_run") as run, redirect_stdout(StringIO()) as capture):
            self.assertEqual(probe.main(["--diagnostic"]), 2)
            run.assert_not_called()
            self.assertNotIn("entry.per", capture.getvalue())
            self.assertFalse(json.loads(capture.getvalue())["training_eligible"])
        with (patch.object(probe, "inputs", side_effect=ValueError("sensitive-source-text")),
              redirect_stdout(StringIO()) as capture):
            self.assertEqual(probe.main(["--strict"]), 2)
            self.assertNotIn("sensitive-source", capture.getvalue())
