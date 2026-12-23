"""Synthetic scripts only. Divergence is injected, never inferred from timings."""
from itertools import count
import json
from unittest import TestCase
from unittest.mock import patch

from sim.match import Match, openings
from sim.per import host_benchmark, host_restart
from sim.per.host_benchmark import measure
from sim.per.host_match import Package, Schedule, ScriptMatch
from sim.per.language import ScriptError
from sim.per.sources import MappingSource
from sim.session import Limits, ReplayError

FORK, LOADS = ScriptMatch.fork, host_restart.loads


def local(per, xs=""):
    data = {"private-name.per": (('(include "seat")\n' if xs else "")+per).encode()}
    if xs:
        data["seat.xs"] = xs.encode()
    return Package(MappingSource(data), "private-name.per")


def simple():
    return local("(defrule (true) => (train villager) (disable-self))")


def stateful():
    return local("""
(defrule (true) => (xs-script-call "Count") (generate-random-number 123))
(defrule (goal 51 3) => (train villager))
""", """
int value = 0;
void Count() { value = value+1; xsSetGoal(51, value); }
""")


def factory(packages=None, *, config=Match(), **options):
    packages = packages or {1: stateful(), 2: stateful()}
    return lambda: ScriptMatch(config, packages, **options)


def on_fork(number, change):
    """Fork 1 leaves the template, fork 2 leaves the original at the split."""
    calls = count(1)

    def fork(match):
        return change(match) if next(calls) == number else FORK(match)
    return patch.object(ScriptMatch, "fork", fork)


class BenchmarkTests(TestCase):
    def test_approximation_summary_order_cannot_change_a_report_digest(self):
        class Reverse(set):
            def __iter__(self):
                return iter(sorted(super().__iter__(), reverse=True))

        game = factory()()
        game.run(3)
        other = game.fork()
        tags = {"point:a", "point:b", "private:z", "action:1"}
        game._policy(1).ai.state.approximations = Reverse(tags)
        other._policy(1).ai.state.approximations = set(tags)
        values = game.report()["scripts"]["1"]["approximation_tags"]
        self.assertEqual(list(values.items()), [("action", 1), ("point", 2), ("private", 1)])
        self.assertEqual(host_benchmark._snapshot(game), host_benchmark._snapshot(other))
        other._policy(1).ai.state.approximations.add("point:c")
        self.assertNotEqual(host_benchmark._snapshot(game)["1/report"],
                            host_benchmark._snapshot(other)["1/report"])

    def diverged(self, result, branch, *parts):
        self.assertEqual((result["status"], result["consistent"]), ("diverged", False))
        for part in parts:
            self.assertIn(part, result["differences"][branch])
        json.dumps(result, allow_nan=False)

    def test_consistent_result_is_portable_and_has_no_source(self):
        make = factory(seed=5)
        r = measure(make, split_tick=3, end_tick=8)
        self.assertEqual((r["status"], r["reason"], r["consistent"]), ("consistent", None, True))
        self.assertFalse(any(r["differences"].values()) or any(r["errors"].values()))
        self.assertEqual(len({r["states"][k] for k in host_benchmark.BRANCHES}), 1)
        self.assertNotEqual(r["states"]["split"], r["states"]["continued"])
        self.assertEqual(r["final"], dict(tick=8, status="running", winners=[], natural_end=False))
        # Scans at 0, 2 | 4, 6. The restart repeats the prefix from the opening.
        self.assertEqual(r["scans"], {k: dict(prefix=2, continued=4, fork=4, restart=4) for k in "12"})
        self.assertEqual(set(r["timings_ns"]), {"build", "template_fork", "prefix", "fork", "serialize",
                                                "restore", *host_benchmark.BRANCHES})
        self.assertTrue(all(type(v) is int and v >= 0 for v in r["timings_ns"].values()))
        game = make()
        game.run(3)
        self.assertEqual(r["restart_bytes"], len(host_restart.dumps(game)))
        text = json.dumps(r, allow_nan=False)
        self.assertEqual(json.loads(text), r)
        for private in ("private-name", "seat.xs", "Count", "defrule", "villager"):
            self.assertNotIn(private, text)

    def test_any_number_of_seats_with_own_schedules(self):
        for teams, idle in (((None, None, None), ()), ((1, 1, 2, 2), (4,)), ((1, 2), (1,))):
            scripts = [k for k in range(1, len(teams)+1) if k not in idle]
            make = factory({k: simple() for k in scripts}, config=Match(teams=teams), idle=idle,
                           schedules={scripts[-1]: Schedule(every=3)})
            r = measure(make, split_tick=4, end_tick=7)
            self.assertTrue(r["consistent"])
            self.assertEqual(set(r["scans"]), set(map(str, scripts)))
            for seat, row in r["scans"].items():
                n = 3 if seat == str(scripts[-1]) else 4
                self.assertEqual(row, dict(prefix=2, continued=n, fork=n, restart=n))

    def test_clock_only_changes_timings(self):
        make, results = factory(), []
        for step in (1, 10**12):
            with patch.object(host_benchmark, "perf_counter_ns", count(7, step).__next__):
                results.append(measure(make, split_tick=2, end_tick=4))
            self.assertEqual(set(results[-1].pop("timings_ns").values()), {step})
        self.assertEqual(*results)

    def test_invalid_inputs(self):
        def unused():
            self.fail("the window must be checked before the factory runs")
        for split, end in ((0, 2), (-1, 2), (2, 2), (3, 2), (True, 2), (1.0, 2), (1, 2.0), (1, None)):
            with self.assertRaises(ValueError):
                measure(unused, split_tick=split, end_tick=end)
        with self.assertRaises(TypeError):
            measure(None, split_tick=1, end_tick=2)
        with self.assertRaises(TypeError):
            measure(object, split_tick=1, end_tick=2)
        with self.assertRaisesRegex(ValueError, "manual"):
            measure(factory({1: simple()}, humans=(2,)), split_tick=1, end_tick=2)
        with self.assertRaisesRegex(ValueError, "budget"):
            measure(factory(limits=Limits(ticks=3)), split_tick=1, end_tick=4)
        used = factory()()
        used.step()
        with self.assertRaisesRegex(ValueError, "fresh"):
            measure(lambda: used, split_tick=3, end_tick=4)

    def test_timeout_is_an_end_but_not_a_natural_end(self):
        make = factory({1: simple(), 2: simple()}, config=Match(limit_s=3))
        r = measure(make, split_tick=2, end_tick=50)
        self.assertTrue(r["consistent"])
        self.assertEqual(r["final"], dict(tick=6, status="timeout", winners=[], natural_end=False))
        for split in (6, 20):
            r = measure(make, split_tick=split, end_tick=50)
            self.assertEqual((r["status"], r["reason"], r["consistent"]),
                             ("inconclusive", "ended_by_split", False))
            self.assertEqual((r["split"]["tick"], r["window"]["split_tick"]), (6, split))
            self.assertEqual((r["split"]["status"], r["final"]["natural_end"]), ("timeout", False))
            self.assertFalse(any(r["differences"].values()))

    def test_resignation_is_a_natural_win_or_draw(self):
        book = openings()
        book["systems"] = {"endgame": {}}
        quits = local("(defrule (game-time >= 2) => (resign))")
        for other, status, winners in ((simple(), "win", [2]), (quits, "draw", [])):
            make = factory({1: quits, 2: other}, book=book)
            r = measure(make, split_tick=2, end_tick=50)
            self.assertTrue(r["consistent"])
            end = r["final"]["tick"]
            self.assertTrue(2 < end < 50)
            self.assertEqual(r["final"], dict(tick=end, status=status, winners=winners, natural_end=True))
            r = measure(make, split_tick=end, end_tick=50)
            self.assertEqual((r["status"], r["reason"], r["consistent"]),
                             ("inconclusive", "ended_by_split", False))
            self.assertEqual((r["split"]["status"], r["final"]["natural_end"]), (status, True))
            self.assertFalse(any(r["differences"].values()))

    def test_window_without_a_scan_is_not_a_pass(self):
        make = factory(schedule=Schedule(every=10))
        r = measure(make, split_tick=2, end_tick=10)
        self.assertEqual((r["reason"], r["consistent"]), ("no_scan_after_split", False))
        self.assertTrue(measure(make, split_tick=2, end_tick=11)["consistent"])

    def test_altered_fork_state_is_located(self):
        def goal(m):
            m._policy(2).ai.goals[9] = 1

        def stock(m):
            m._game._world.players[1].stock[0] += 1

        def receipt(m):
            row = m._game._log[0]
            row["receipts"] = (*row["receipts"], (1, 1, "fake"))

        def schedule(m):
            m._policy(1).schedule = Schedule(every=3)
        for change, part in ((goal, "split:2/machine"), (stock, "split:world"),
                             (receipt, "split:1/receipts"), (schedule, "end:1/report")):
            def fork(match):
                other = FORK(match)
                change(other)
                return other
            with self.subTest(part=part), on_fork(2, fork):
                r = measure(factory(), split_tick=2, end_tick=8)
                self.diverged(r, "fork", part)
                self.assertEqual((r["differences"]["continued"], r["differences"]["restart"]), ([], []))
                self.assertFalse(part.startswith("end:") and
                                 any(x.startswith("split:") for x in r["differences"]["fork"]))

    def test_shared_objects_never_compare_as_equal(self):
        with on_fork(2, lambda match: match):
            self.diverged(measure(factory(), split_tick=2, end_tick=6), "fork", "split:turn")
        with on_fork(1, lambda match: match):
            r = measure(factory(), split_tick=2, end_tick=6)
        self.diverged(r, "template", "isolation:turn")
        self.assertEqual(r["errors"]["restart"], "ValueError")

        def shared(match):
            other = FORK(match)
            other._policy(1).ai.state.goals = match._policy(1).ai.state.goals
            match._policy(1).ai.state.goals[9] = 1
            return other
        with on_fork(2, shared):
            self.diverged(measure(factory(), split_tick=2, end_tick=6), "continued", "split:1/machine")

    def test_restart_failure_and_divergence(self):
        def reject(template, raw):
            raise ReplayError("frame 0: private-name.per:1 #0")

        def stale(template, raw):
            return template.fork()

        with patch.object(host_restart, "loads", reject):
            r = measure(factory(), split_tick=2, end_tick=6)
        self.diverged(r, "restart", "restore:error")
        self.assertEqual(r["errors"]["restart"], "ReplayError")
        self.assertIsNone(r["states"]["restart"])
        self.assertIsNone(r["scans"]["1"]["restart"])
        self.assertNotIn("restart", r["timings_ns"])
        self.assertNotIn("private-name", json.dumps(r))
        # Reaching the same end by other steps is still a different match.
        with patch.object(host_restart, "loads", stale):
            self.diverged(measure(factory(), split_tick=2, end_tick=6), "restart", "split:turn")

        def altered(template, raw):
            match = LOADS(template, raw)
            match._policy(1).ai.state.random.random()
            return match
        with patch.object(host_restart, "loads", altered):
            self.diverged(measure(factory(), split_tick=2, end_tick=6), "restart",
                          "split:1/machine", "end:1/machine")

    def test_script_failures(self):
        late = local("(defrule (game-time >= 2) => (unsupported-now))")
        for split in (2, 6):
            with self.assertRaises(ScriptError):
                measure(factory({1: simple(), 2: late}), split_tick=split, end_tick=8)

        def fork(match):
            other = FORK(match)
            other._policy(1).ai.machine.budget = 1
            return other
        with on_fork(2, fork):
            r = measure(factory(), split_tick=2, end_tick=6)
        self.diverged(r, "fork", "run:error", "end:turn")
        self.assertEqual(r["errors"], dict(continued=None, fork="ScriptError", restart=None))
        self.assertNotIn("private-name", json.dumps(r))
