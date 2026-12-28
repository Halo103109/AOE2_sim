"""Offline regression tests with public, minimal referee records."""
import io
import json
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from sim.rules import digest
from tools.unit_activity import analyze, main


def event(tick, name, actor=1, **fields):
    return dict(tick=tick, event=name, actor=actor, **fields)


def spawn(actor, owner=1, kind="archer"):
    return event(0, "spawn", actor, owner=owner, kind_name=kind)


def order(tick, actor=1, verb="move", owner=1):
    return event(tick, "accepted", actor, owner=owner, verb=verb, reason="")


def summary(events, *, local=False):
    fingerprint = sha256()
    for row in events:
        fingerprint.update(bytes.fromhex(digest(row)))
    base = dict(tick=10, training_eligible=False, calibrated=False)
    ledger = dict(ok=True, state_ok=True)
    if local:
        return dict(base, events=len(events), order_hash=fingerprint.hexdigest(), ledger=ledger)
    return dict(base, schema="sim.research.worker_windows.v1", role="referee", status="timeout", from_tick=0,
                event_count=len(events), events=fingerprint.hexdigest(), reconciliation=ledger)


class TestUnitActivity(TestCase):
    def setUp(self):
        self.events = [spawn(1), spawn(2), spawn(3, 2), spawn(4, kind="villager"), spawn(5, 2, "tower"),
                       order(1), event(1, "stance", stance=3), order(1, verb="stance"),
                       event(2, "stance", stance=0), order(2), order(2, 2),
                       order(2, 3, "attack", 2), order(2, 4, "attack"), order(2, -1),
                       event(3, "fire", shots=3), event(3, "fire", 3), event(3, "fire", 5),
                       event(4, "death", 1), event(4, "damage", 1, damage=2),
                       event(4, "damage", 1, damage=0), event(4, "damage", 1, damage=3),
                       event(4, "damage", 4, damage=4), event(5, "damage", -8, damage=1),
                       event(6, "rejected", 2, verb="move", reason="conflict"),
                       event(7, "fire", 3), order(8, 3, owner=2), event(10, "ended", 0)]
        self.record = summary(self.events)

    def test_typed_actors_keep_settings_and_fires_distinct(self):
        report = analyze(iter(self.events), self.record)
        self.assertEqual(report, analyze(self.events, summary(self.events, local=True)))
        self.assertFalse(report["training_eligible"])
        self.assertFalse(report["calibrated"])
        self.assertEqual(report["role"], "referee")
        self.assertEqual(report["verified_events"], len(self.events))
        self.assertEqual(report["nonpositive_actors"], {"accepted": 1, "damage": 1})
        blue = report["by_spawn"]["1"]
        self.assertEqual(blue["archer"], dict(
            orders={"move": 3}, move_same_tick_stance={"3": 1, "0": 1, "unobserved": 1},
            movers=2, movers_also_firing=1, movers_firing_later=1, firing_units=1, fire_events=1,
            damaging_units=1, positive_damage_events=2, damage=5))
        self.assertEqual(blue["villager"]["damage"], 4)
        red = report["by_spawn"]["2"]
        self.assertEqual(red["archer"]["movers_also_firing"], 1)
        self.assertEqual(red["archer"]["movers_firing_later"], 0)
        self.assertEqual(red["archer"]["fire_events"], 2)
        self.assertEqual(red["archer"]["firing_units"], 1)
        self.assertEqual(red["tower"]["fire_events"], 1)
        self.assertEqual(red["tower"]["damage"], 0)

    def test_window_excludes_prior_intent_and_later_damage(self):
        r = analyze(self.events, self.record, from_tick=3, until_tick=4)
        a = r["by_spawn"]["1"]["archer"]
        self.assertEqual((a["movers"], a["movers_firing_later"], a["fire_events"], a["damage"]), (0, 0, 1, 0))
        self.assertEqual(r["verified_events"], len(self.events))
        self.assertEqual(r["nonpositive_actors"], {})
        self.assertNotIn("villager", r["by_spawn"]["1"])

    def test_validates_the_tail_and_order_even_outside_filter(self):
        e = self.events
        for rows in (e[:-1], [*e, e[-1]], [e[1], e[0], *e[2:]], [*e[:-1], dict(e[-1], tick=9)]):
            with self.subTest(n=len(rows)), self.assertRaises(ValueError):
                analyze(rows, self.record, from_tick=2, until_tick=5)

    def test_rejects_unreconciled_wrong_role_and_missing_identity(self):
        for change in (dict(schema="old"), dict(training_eligible=0), dict(role="policy"), dict(from_tick=2),
                       dict(tick=True), dict(events=None), dict(status="script_error"), dict(event_count=True),
                       dict(reconciliation=dict(ok=True, state_ok=False))):
            with self.subTest(change=change), self.assertRaises(ValueError):
                analyze(self.events, dict(self.record, **change))
        for start, stop in ((-1, 0), (False, 4), (1, 1), (2, 0), (0, 12)):
            with self.subTest(start=start, stop=stop), self.assertRaises(ValueError):
                analyze(self.events, self.record, from_tick=start, until_tick=stop)

    def test_unversioned_export_must_also_be_a_reconciled_diagnostic(self):
        ref = summary(self.events, local=True)
        for change in (dict(role="seat"), dict(calibrated=True), dict(from_tick=1), dict(ledger={}),
                       dict(events=False), dict(order_hash="f" * 64), dict(training_eligible=True)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                analyze(self.events, dict(ref, **change))

    def test_rejects_bad_actors_ambiguous_same_tick_settings_and_time_reversal(self):
        for rows in ([spawn(1), spawn(1)], [spawn(1), order(1, owner=2)], [spawn(1), order(1, 4)],
                     [spawn(1), order(1), order(1)], [spawn(1), order(3), order(2)],
                     [spawn(1), event(1, "stance", stance=3), event(1, "stance", stance=2)],
                     [spawn(1), event(1, "stance", stance=True)], [spawn(1), event(1, "stance", stance=5)],
                     [spawn(1), event(1, "damage", damage=-1)], [spawn(1), event(1, "damage", damage=True)],
                     [spawn(1), dict(order(2), reason="conflict")], [spawn(1), order(11)], [dict(spawn(1), tick=1)]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                analyze(rows, summary(rows))

    def test_cli_fails_without_printing_partial_results_or_paths(self):
        with TemporaryDirectory() as folder:
            a, b = Path(folder) / "events", Path(folder) / "reference"
            data = "\n".join(map(json.dumps, self.events))
            b.write_text(json.dumps(self.record), encoding="utf8")
            for content, expected in ((data, 0), (data + '\n{"event":1,"event":2}', 1), (data[:-1], 1)):
                a.write_text(content, encoding="utf8")
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    self.assertEqual(main([str(a), str(b), "--until-tick", "5"]), expected)
                if expected:
                    self.assertEqual(out.getvalue(), "")
                    self.assertNotIn(folder, err.getvalue())
                else:
                    self.assertEqual(json.loads(out.getvalue()), analyze(self.events, self.record, until_tick=5))
