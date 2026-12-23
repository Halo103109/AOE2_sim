"""Synthetic scripts only. No assertion depends on the speed of the machine."""
from itertools import count
import json
from unittest import TestCase
from unittest.mock import patch

from sim.match import Match, openings
from sim.per import host_cost
from sim.per.host_benchmark import _snapshot
from sim.per.host_cost import measure
from sim.per.host_match import Package, Schedule, ScriptMatch
from sim.per.language import ScriptError
from sim.per.sources import MappingSource
from sim.session import Limits

HELPED = Schedule(every=3, auto_gather=True, between_scans=True)


def local(per, xs=""):
    data = {"private-name.per": (('(include "seat")\n' if xs else "")+per).encode()}
    if xs:
        data["seat.xs"] = xs.encode()
    return Package(MappingSource(data), "private-name.per")


def simple():
    return local("(defrule (true) => (train villager) (disable-self))")


def stateful():
    return local("""
(defrule (true) => (set-strategic-number sn-food-gatherer-percentage 100) (disable-self))
(defrule (true) => (xs-script-call "Count") (generate-random-number 123))
(defrule (goal 51 3) => (train villager))
""", """
int value = 0;
void Count() { value = value+1; xsSetGoal(51, value+xsGetRandomNumberMax(2)); }
""")


def quits():
    return local("(defrule (game-time >= 2) => (resign))")


def endgame():
    book = openings()
    book["systems"] = {"endgame": {}}
    return book


def factory(packages=None, *, config=Match(), **options):
    packages = packages or {1: stateful(), 2: stateful()}
    return lambda: ScriptMatch(config, packages, **options)


class CostTests(TestCase):
    def same_as_unobserved(self, make, result):
        plain = make()
        try:
            plain.run(result["end_tick"])
        except ScriptError:
            self.assertEqual(result["status"], "failed")
        report = plain.report()
        self.assertEqual(result["session_digest"], report["session_digest"])
        self.assertEqual(result["input_digest"], report["input_digest"])
        self.assertEqual((result["done"], result["final"]["tick"], result["final"]["status"],
                          tuple(result["final"]["winners"])),
                         (plain.done, plain.turn.tick, plain.turn.status, plain.turn.winners))
        self.assertEqual(set(result["seats"]), set(report["scripts"]))
        for seat, row in report["scripts"].items():
            for key in ("scans", "manager_passes", "steps", "xs_calls", "machine_digest"):
                self.assertEqual(result["seats"][seat][key], row[key], key)

    def test_mixed_schedules_match_an_unobserved_run(self):
        make = factory(schedules={2: HELPED}, seed=5)
        r = measure(make, end_tick=13)
        self.assertEqual((r["status"], r["error"], r["done"]), ("completed", None, False))
        self.assertIs(r["training_eligible"], False)
        self.same_as_unobserved(make, r)
        one, two = r["seats"]["1"], r["seats"]["2"]
        # Scans at 0, 2, ..., 12 and at 0, 3, ..., 12. The helper runs on the other 8 ticks.
        self.assertEqual((one["scans"], one["manager_passes"]), (7, 0))
        self.assertEqual((two["scans"], two["manager_passes"]), (5, 8))
        self.assertEqual((one["manager_ns"], one["manager_max_ns"]), (0, 0))
        for row in (one, two):
            self.assertTrue(row["steps"] > 0 and row["xs_calls"] == row["scans"])
            self.assertTrue(0 < row["scan_max_ns"] <= row["scan_ns"])
        self.assertLessEqual(sum(x["scan_ns"]+x["manager_ns"] for x in (one, two)), r["wall_ns"])

    def test_full_state_and_copies_are_unaffected(self):
        make = factory(schedules={2: HELPED})
        root, plain = make(), make()
        before = _snapshot(root)
        live, recorders = host_cost._observe(root)
        self.assertEqual(_snapshot(live), before)
        for tick in (5, 14):
            live.run(tick)
            plain.run(tick)
            self.assertEqual(_snapshot(live), _snapshot(plain))
            self.assertEqual(live.report(), plain.report())
            for k in (1, 2):
                # Session replaced the policy at every step, never the recorder.
                self.assertIs(live._policy(k).recorder, recorders[k])
                self.assertEqual(recorders[k].times["scan"][0], plain._policy(k).scans)
        self.assertEqual(_snapshot(root), before)

    def test_exact_sums_with_a_synthetic_clock(self):
        make, results = factory(schedules={2: HELPED}), []
        for step in (1, 10**12):
            with patch.object(host_cost, "perf_counter_ns", count(7, step).__next__):
                r = measure(make, end_tick=9)
            calls = 0
            for row in r["seats"].values():
                for kind, number in (("scan", row["scans"]), ("manager", row["manager_passes"])):
                    self.assertEqual(row.pop(kind+"_ns"), number*step)
                    self.assertEqual(row.pop(kind+"_max_ns"), step if number else 0)
                    calls += number
            self.assertEqual(r.pop("wall_ns"), (2*calls+1)*step)
            results.append(r)
        self.assertEqual(*results)
        recorder = host_cost._Recorder()
        for value in (5, 9, 2):
            recorder.add("scan", value)
        self.assertEqual(recorder.times, {"scan": [3, 16, 9], "manager": [0, 0, 0]})

    def test_seats_need_not_be_contiguous(self):
        make = factory({2: simple(), 5: stateful()}, config=Match(teams=(1, 1, 2, 3, 2)), idle=(1, 3, 4),
                       schedules={5: Schedule(every=4)})
        r = measure(make, end_tick=8)
        self.assertEqual({k: v["scans"] for k, v in r["seats"].items()}, {"2": 4, "5": 2})
        self.same_as_unobserved(make, r)

    def test_scans_stop_after_a_seat_retires(self):
        make = factory({1: simple(), 2: quits(), 3: simple()}, config=Match(teams=(1, 2, 3)), book=endgame(),
                       schedules={2: HELPED})
        short, long = (measure(make, end_tick=t) for t in (10, 30))
        for r in (short, long):
            self.assertFalse(r["done"])
            self.assertEqual({k: v["defeated"] for k, v in r["seats"].items()},
                             {"1": False, "2": True, "3": False})
            self.same_as_unobserved(make, r)
        for key in ("scans", "manager_passes", "steps", "machine_digest"):
            self.assertEqual(short["seats"]["2"][key], long["seats"]["2"][key])
        self.assertEqual((short["seats"]["1"]["scans"], long["seats"]["1"]["scans"]), (5, 15))
        self.assertLess(long["seats"]["2"]["scans"], 5)

    def test_early_ends(self):
        make = factory({1: quits(), 2: simple()}, book=endgame())
        r = measure(make, end_tick=50)
        self.assertEqual((r["status"], r["done"], r["final"]["status"], r["final"]["winners"]),
                         ("completed", True, "win", [2]))
        self.assertLess(r["final"]["tick"], 50)
        self.same_as_unobserved(make, r)
        make = factory(config=Match(limit_s=3))
        r = measure(make, end_tick=50)
        self.assertEqual((r["done"], r["final"]), (True, dict(tick=6, status="timeout", winners=[])))
        self.same_as_unobserved(make, r)

    def test_failed_step_is_separate_and_silent(self):
        late = local("(defrule (game-time >= 2) => (unsupported-now))")
        make = factory({1: simple(), 2: late})
        r = measure(make, end_tick=20)
        self.assertEqual((r["status"], r["error"], r["done"]), ("failed", "ScriptError", False))
        self.assertEqual(r["final"], dict(tick=4, status="running", winners=[]))
        for row in r["seats"].values():
            self.assertEqual((row["scans"], row["discarded_scans"], row["discarded_manager_passes"]), (2, 1, 0))
        self.same_as_unobserved(make, r)
        self.assertNotIn("unsupported", json.dumps(r))
        r = measure(factory(limits=Limits(frames=1)), end_tick=9)
        self.assertEqual((r["error"], r["final"]["tick"]), ("ReplayError", 2))

    def test_summary_is_json_safe_and_has_no_source(self):
        r = measure(factory(schedules={2: HELPED}), end_tick=6)
        text = json.dumps(r, allow_nan=False)
        self.assertEqual(json.loads(text), r)
        for private in ("private-name", "seat.xs", "Count", "defrule", "villager", "gather"):
            self.assertNotIn(private, text)

    def test_invalid_inputs(self):
        def unused():
            self.fail("the window must be checked before the factory runs")
        for end in (0, -1, True, 2.0, "2", None):
            with self.assertRaises(ValueError):
                measure(unused, end_tick=end)
        for bad in (None, factory()(), object, lambda seat: None):
            with self.assertRaises(TypeError):
                measure(bad, end_tick=2)
        with self.assertRaises(TypeError):
            measure(factory(), 2)
        with self.assertRaisesRegex(ValueError, "manual"):
            measure(factory({1: simple()}, humans=(2,)), end_tick=2)
        with self.assertRaisesRegex(ValueError, "budget"):
            measure(factory(limits=Limits(ticks=3)), end_tick=4)
        used = factory()()
        used.step()
        with self.assertRaisesRegex(ValueError, "fresh"):
            measure(lambda: used, end_tick=4)

        def broken():
            raise LookupError("factory")
        with self.assertRaises(LookupError):
            measure(broken, end_tick=2)

    def test_unaccounted_callbacks_are_refused(self):
        with patch.object(host_cost._Recorder, "add", lambda *args: None):
            with self.assertRaisesRegex(RuntimeError, "schedule"):
                measure(factory(), end_tick=4)
