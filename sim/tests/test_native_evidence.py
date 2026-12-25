"""Remembered positions, exact distances, and proof of what the native library ran.

The tests in RealLibraryTests need your own release build. Name it explicitly:

    SIM_NATIVE_TEST_LIBRARY=/abs/path/libaoes_native.so python3 -m unittest sim.tests.test_native_evidence

They are skipped without it. A stand-in never replaces the library there.
"""
from __future__ import annotations

from contextlib import nullcontext, redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from math import hypot, nextafter
import os
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sim import Grid, Order, Slot, World
from sim import batch, native_check, native_join
from sim.native import current, evidence, use_native

LIBRARY = os.environ.get("SIM_NATIVE_TEST_LIBRARY") or os.environ.get("SIM_NATIVE_LIBRARY")
CRITICAL = 1.7262688087322935


class ReferenceSight:
    """Exact visible() in Python, for bridge tests that do not need the library."""

    def visible(self, watches, points, seats):
        count = len(points) // 2
        out = bytearray(seats * count)
        for i in range(0, len(watches), 4):
            seat, x, y, radius = watches[i:i + 4]
            for p in range(count):
                dx, dy = points[2 * p] - x, points[2 * p + 1] - y
                if dx * dx + dy * dy <= radius * radius:
                    out[int(seat) * count + p] = 1
        return out


def herd_world(shared):
    """Seat 2 leads an animal out of sight of seat 1, or of its partner seat 3."""
    slots = [Slot(1, team=1), Slot(2, team=2)]
    systems = {"harvest": {}, "livestock": dict(capture_radius=3, speed=1)}
    if shared:
        slots.append(Slot(3, team=1))
        systems["relations"] = dict(locked_teams=True, shared_vision=True)
    w = World(Grid.plain(32, 16), slots, hz=2, systems=systems)
    sight = w.rules.types["villager"].sight
    w.spawn(3 if shared else 1, "villager", (11.75 - sight, 7.5))
    if shared:
        w.spawn(1, "villager", (2.5, 14.5))
    w.spawn(2, "villager", (10.5, 7.5))
    w.resource("food", (9.5, 7.5), 100, source="herd")
    return w


def herd_play(w, until=9):
    """Yield (tick, checksum, every seat's view) along the natural trajectory."""
    while True:
        views = {p: w.observe(p) for p in w.players}
        yield w.tick, w.checksum(), views
        if w.tick == until:
            return
        if w.tick == 1:
            order = Order(-1, "move", point=(20., 7.5))
            assert w.issue({2: [order]}) == ((2, -1, ""),)
        w.step()


def sight_state(w):
    """Everything a refresh may write, by value and in order."""
    return deepcopy([
        [(k, sorted(p.visible), list(p.memory.items()), list(p.handles.items()),
          list(p.identities.items()), list(p.resources.items())) for k, p in w.players.items()],
        [(k, g.solid, g.forest, g.walkable, g.revision) for k, g in w.routes.items()],
        w._mapped, w.passage.grants, list(w.passage.physical), w._dirty])


class RememberedSightTests(unittest.TestCase):
    def native(self):
        return patch("sim.world.accelerator", return_value=ReferenceSight())

    def test_animal_leaving_sight_matches_python_every_tick(self):
        for shared in (False, True):
            with self.subTest(shared=shared):
                expected = list(herd_play(herd_world(shared)))
                with self.native():
                    actual = list(herd_play(herd_world(shared)))
                self.assertEqual(actual, expected)
                # The old spot is in sight and empty on tick 6, the animal is not.
                for seat in (1, 3) if shared else (1,):
                    history = [views[seat].resources[0] for _, _, views in actual]
                    self.assertEqual(history[5][1:], ("food", (11.5, 7.5), 100, "land", 5))
                    self.assertEqual(history[6][1:], ("food", (11.5, 7.5), 0, "land", 5))
                    self.assertEqual(history[9], history[6])
                    for _, _, views in actual[6:]:
                        self.assertNotIn((12., 7.5), [r[2] for r in views[seat].resources])

    def test_second_refresh_in_one_tick_matches_python(self):
        def play():
            w = herd_world(True)
            rows = [row for row in herd_play(w, until=6)]
            # A new unit makes the same tick dirty again and sees the animal itself.
            w.spawn(3, "villager", (13.5, 7.5))
            rows.append((w.tick, w.checksum(), {p: w.observe(p) for p in w.players}))
            return rows

        expected = play()
        with self.native():
            self.assertEqual(play(), expected)
        for seat in (1, 3):
            self.assertEqual(expected[-1][2][seat].resources[0][1:], ("food", (12., 7.5), 100, "land", 6))

    def test_bridge_asks_only_about_unspent_animal_memories(self):
        asked = []

        class Recorder(ReferenceSight):
            def visible(self, watches, points, seats):
                asked.append(list(zip(points[::2], points[1::2])))
                return super().visible(watches, points, seats)

        with patch("sim.world.accelerator", return_value=Recorder()):
            for tick, _, _ in herd_play(herd_world(False)):
                if tick == 6:
                    self.assertIn((11.5, 7.5), asked[-1])
        self.assertNotIn((11.5, 7.5), asked[-1])
        for points in asked:
            self.assertEqual(len(points), len(set(points)))

    def test_failed_refresh_keeps_the_previous_view(self):
        def ready():
            w = herd_world(True)
            for _ in herd_play(w, until=5):
                pass
            w.step()
            # A discovery and a building also touch handles and the planning layer.
            w.spawn(2, "barracks", (7.5, 11.5))
            return w

        w = ready()
        before = sight_state(w)
        containers = [id(p.memory) for p in w.players.values()]
        real = w._visibility
        fail_at = 0
        while True:
            fail_at += 1
            calls = 0

            def flaky():
                seen = real()

                def query(owner, point):
                    nonlocal calls
                    calls += 1
                    if calls == fail_at:
                        raise RuntimeError("lost sight")
                    return seen(owner, point)
                return query

            w._visibility = flaky
            try:
                w._refresh()
            except RuntimeError:
                self.assertEqual(sight_state(w), before, f"query {fail_at}")
            else:
                break
        self.assertGreater(fail_at, 10)
        self.assertEqual([id(p.memory) for p in w.players.values()], containers)
        self.assertNotEqual(sight_state(w), before)
        self.assertEqual(sight_state(w)[:-1], sight_state(self.refreshed(ready()))[:-1])

    @staticmethod
    def refreshed(w):
        w._refresh()
        return w


def stats(visible=1, straight=1, route=1, advance=1, **other):
    result = evidence.zero()
    result["calls"].update(visible=visible, straight=straight, route=route, advance=advance)
    result["completed"].update(result["calls"])
    for group, row in other.items():
        result[group].update(row)
    return result


SOURCE = "0123456789abcdef"
INFO = dict(abi=1, sha256="a" * 64, crate="0.1.1", profile="release", target="x86_64-linux",
            source=SOURCE, expected_source=SOURCE, compiler="1.85.0", problems=[])


class CountingAPI:
    def __init__(self):
        self.now = evidence.zero()

    def use(self, **kernels):
        evidence.add(self.now, stats(**{k: kernels.get(k, 0) for k in evidence.KERNELS}))

    def stats(self):
        return deepcopy(self.now)


class CoverageTests(unittest.TestCase):
    def cover(self, *rows, required=None):
        coverage, api = native_check.Coverage(required), CountingAPI()
        for case, reverse, phase, kernels in rows:
            with coverage.scope(phase, api, case=case, reverse=reverse):
                api.use(**kernels)
        return coverage

    def verdict(self, coverage, info=INFO):
        return evidence.verdict(coverage.scopes, info, coverage.required)

    def test_each_direction_and_phase_needs_its_own_calls(self):
        full = dict(visible=3, straight=1, route=2, advance=1)
        coverage = self.cover(("team", False, "trace", full), ("team", True, "trace", full),
                              (None, None, "original", full))
        self.assertEqual(self.verdict(coverage), ("pass", []))
        # The totals still cover everything here. The reversed run does not.
        coverage = self.cover(("team", False, "trace", full),
                              ("team", True, "trace", dict(full, straight=0)),
                              (None, None, "original", dict(visible=42, advance=1)))
        status, problems = self.verdict(coverage)
        self.assertEqual(status, "incomplete")
        self.assertEqual(problems, ["team reversed/trace: straight never completed in the library",
                                    "session/original: straight never completed in the library",
                                    "session/original: route never completed in the library"])

    def test_open_field_exemption_needs_a_peer_and_ends_with_require(self):
        full, open_field = dict.fromkeys(evidence.KERNELS, 1), dict(visible=1, straight=1, advance=1)
        fleet = ("fleet", False, "trace", open_field)
        self.assertEqual(self.verdict(self.cover(fleet, ("choke", False, "trace", full)))[0], "pass")
        for rows in ((fleet,), (fleet, ("choke", True, "trace", full)),
                     (fleet, (None, None, "original", full))):
            self.assertEqual(self.verdict(self.cover(*rows))[0], "incomplete")
        coverage = self.cover(fleet, ("choke", False, "trace", full), required=evidence.KERNELS)
        self.assertEqual(self.verdict(coverage)[0], "incomplete")
        self.assertEqual(self.verdict(self.cover(fleet, required=["visible"])), ("partial", []))

    def test_errors_failed_calls_and_unknown_libraries_never_pass(self):
        full = dict.fromkeys(evidence.KERNELS, 1)
        coverage, api = native_check.Coverage(), CountingAPI()
        with self.assertRaises(KeyError), coverage.scope("trace", api, case="team", reverse=False):
            api.use(**full)
            raise KeyError((11.5, 7.5))
        self.assertEqual(self.verdict(coverage), ("fail", ["team forward/trace: KeyError"]))
        coverage = self.cover(("team", False, "trace", full))
        coverage.scopes[0]["failed"]["route"] = 1
        self.assertEqual(self.verdict(coverage)[0], "incomplete")
        coverage = self.cover(("team", False, "trace", full))
        self.assertEqual(self.verdict(coverage, dict(INFO, problems=["stand-in"]))[0], "incomplete")

    def test_repeated_runs_keep_a_gap_of_any_run(self):
        coverage = native_check.Coverage()
        for route in (1, 0, 1):
            api = CountingAPI()
            api.use(visible=1, straight=1, route=route, advance=1)
            coverage.again("timing", api, case="team", reverse=False)
        row, = coverage.scopes
        self.assertEqual((row["runs"], row["completed"]["route"], row["uncovered"]), (3, 2, ["route"]))

    def test_stand_in_reports_nothing_as_completed(self):
        class Old:
            calls = dict.fromkeys(evidence.KERNELS, 9)

        self.assertEqual(evidence.uncovered(evidence.measure(Old())), list(evidence.KERNELS))
        info = evidence.library("/missing/library.so", Old())
        self.assertIsNone(info["sha256"])
        self.assertEqual(len(info["problems"]), 2)
        self.assertRegex(evidence.source_id(), "^[0-9a-f]{16}$")

    def test_batch_judges_each_worker(self):
        full, idle = stats(), stats(route=0)
        used = [("a", "ok", 10, dict(stats=full, library=INFO)),
                ("b", "ok", 11, dict(stats=idle, library=INFO))]
        jobs = [dict(id="a"), dict(id="b")]
        result = batch._native_summary(jobs, 2, used)
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["problems"], ["worker 2: route never completed in the library"])
        self.assertEqual([w["jobs"] for w in result["workers"]], [["a"], ["b"]])
        used[1] = ("b", "ok", 11, dict(stats=full, library=INFO))
        self.assertEqual(batch._native_summary(jobs, 2, used)["status"], "pass")
        used[1] = ("b", "ok", 10, dict(stats=full, library=INFO))
        self.assertEqual(batch._native_summary(jobs, 2, used)["problems"],
                         ["only 1 of 2 workers received a job"])
        used[1] = ("b", "ok", 11, dict(stats=full, library=dict(INFO, sha256="b" * 64)))
        self.assertEqual(batch._native_summary(jobs, 2, used)["status"], "incomplete")


class JoinEvidenceTests(unittest.TestCase):
    def shard(self, names):
        """A report as native_check writes it, with synthetic counts."""
        coverage, api, rows = native_check.Coverage(), CountingAPI(), []
        for name in names:
            for reverse in (False, True):
                calls = dict(visible=5, straight=2, route=0 if name in native_check.NO_ROUTE else 1,
                             advance=3)
                with coverage.scope("trace", api, case=name, reverse=reverse):
                    api.use(**calls)
                rows.append(dict(case=name, reverse=reverse, ticks=9, trace="1" * 64, final="2" * 64,
                                 summary="3" * 64, calls=calls, settings=json.loads(json.dumps(
                                     native_check.asdict(native_check.cases()[name])))))
        for phase in native_join._SESSION_PHASES:
            with coverage.scope(phase, api, backend="python" if phase == "reload" else "native") as row:
                if phase in ("load", "original", "branch"):
                    api.use(visible=2, straight=1, route=1, advance=1)
                elif phase != "reload":
                    row["required"] = []
        rules, book = native_join._profile_digests(False)
        status, problems = evidence.verdict(coverage.scopes, INFO)
        return json.loads(json.dumps(dict(
            schema="sim.native-check.v1", platform="Linux", machine="x86_64", python="3.12.3",
            library_sha256=INFO["sha256"], seed=77, limit_s=None, repeats=0, combined=False,
            match_rules=rules, openings=book, cases=rows,
            counts={k: sum(r["calls"][k] for r in rows) for k in evidence.KERNELS},
            session=dict(ticks=9, checkpoint="4" * 64,
                         calls=dict(visible=6, straight=3, route=3, advance=3)),
            engine="5" * 64, library=INFO, required=list(evidence.KERNELS),
            coverage=coverage.scopes, status=status, problems=problems)))

    def shards(self):
        names = list(native_check.cases())
        return [self.shard(["fleet", "mixed"]), self.shard([n for n in names
                                                            if n not in ("fleet", "mixed")])]

    def test_merge_recomputes_the_verdict(self):
        shards = self.shards()
        self.assertEqual([s["status"] for s in shards], ["incomplete", "pass"])
        merged = native_join.join_reports(shards)
        self.assertEqual((merged["status"], merged["problems"]), ("pass", []))
        self.assertEqual(len(merged["coverage"]), 2 * len(native_check.cases()) + 6)
        # Move the calls of one phase to another. The session total stays the same.
        shards = self.shards()
        for shard in shards:
            for phase, by in (("original", -1), ("load", 1)):
                scope = next(s for s in shard["coverage"] if s["phase"] == phase)
                scope["calls"]["route"] += by
                scope["completed"]["route"] += by
                scope["uncovered"] = evidence.uncovered(scope, scope["required"])
        merged = native_join.join_reports(shards)
        self.assertEqual(merged["status"], "incomplete")
        self.assertEqual(merged["problems"], ["session/original: route never completed in the library"])

    def test_reject_missing_forged_or_mixed_evidence(self):
        def scope(shard, i=0):
            return shard["coverage"][i]

        edits = {
            "a dropped phase": lambda s: s["coverage"].pop(),
            "a dropped case": lambda s: s["coverage"].pop(0),
            "calls that differ from the case": lambda s: (
                scope(s)["calls"].update(visible=6), scope(s)["completed"].update(visible=6)),
            "calls without an outcome": lambda s: scope(s)["completed"].update(visible=4),
            "a hidden gap": lambda s: scope(s).update(uncovered=["advance"]),
            "a waived kernel": lambda s: scope(s).update(required=["visible"]),
            "an invented exemption": lambda s: scope(s).update(exempt=["straight"]),
            "native calls in Python": lambda s: scope(s, -1)["calls"].update(visible=1),
            "an error": lambda s: scope(s).update(error="KeyError"),
            "a failed run": lambda s: s.update(status="fail"),
            "another build": lambda s: s["library"].update(source="f" * 16),
            "an unidentified library": lambda s: s["library"].update(problems=["stand-in"]),
            "missing keys": lambda s: s.pop("library"),
            "only one shard with evidence": lambda s: [s.pop(k) for k in native_join._EVIDENCE_KEYS],
        }
        for label, edit in edits.items():
            with self.subTest(label):
                shards = self.shards()
                edit(shards[1])
                with self.assertRaises(ValueError):
                    native_join.join_reports(shards)


@unittest.skipUnless(LIBRARY, "set SIM_NATIVE_TEST_LIBRARY to your own release build")
class RealLibraryTests(unittest.TestCase):
    def test_library_was_built_from_these_sources(self):
        with use_native(LIBRARY) as api:
            info = evidence.library(LIBRARY, api)
        self.assertEqual(info["problems"], [])
        self.assertEqual(info["source"], evidence.source_id())

    def test_remembered_animals(self):
        for shared in (False, True):
            with self.subTest(shared=shared):
                expected = list(herd_play(herd_world(shared)))
                with use_native(LIBRARY) as api:
                    self.assertEqual(list(herd_play(herd_world(shared))), expected)
                    self.assertGreaterEqual(api.stats()["completed"]["visible"], 9)

    def test_fork_and_engine_change_just_before_the_animal_is_lost(self):
        def tail(w, library):
            with use_native(library) if library else nullcontext():
                return list(herd_play(w))[1:]

        for shared in (False, True):
            for first, second in ((LIBRARY, None), (None, LIBRARY), (LIBRARY, LIBRARY)):
                w = herd_world(shared)
                with use_native(first) if first else nullcontext():
                    for _ in herd_play(w, until=5):
                        pass
                    branch = w.fork()
                expected = list(herd_play(herd_world(shared)))[6:]
                self.assertEqual(tail(branch, second), expected)
                self.assertEqual(tail(w, second), expected)

    def both(self, grid, *args):
        expected = grid.route(*args)
        with use_native(LIBRARY) as api:
            actual = grid.route(*args)
            self.assertEqual(api.stats()["completed"]["route"], 1)
        self.assertEqual(actual, expected, args)
        return actual

    def test_critical_radius(self):
        for radius, last in ((nextafter(CRITICAL, 0), (32.5, 31.5)), (CRITICAL, (31.999999, 31.999999)),
                             (nextafter(CRITICAL, 9), (31.999999, 31.999999))):
            path = self.both(Grid.plain(60, 60), (.5, .5), (33.7, 32.3), "land", radius, 1)
            self.assertEqual(path[-1], last)

    def test_random_critical_routes_on_land_and_water(self):
        """Put the radius exactly on the distance that decides the last tile.

        A platform hypot differs from Python in about one of a hundred such
        distances, so a few hundred of them expose an engine that uses it.
        """
        rng = Random(71)
        checked = dict(land=0, water=0)
        with use_native(LIBRARY) as api:
            for i in range(900):
                medium = "water" if i % 3 == 2 else "land"
                weights = (3, 12, 3, 1) if medium == "water" else (12, 3, 3, 1)
                grid = Grid(["".join(rng.choices(".~=#", weights, k=24)) for _ in range(20)]
                            if i % 3 else ["." * 24] * 20)
                start = rng.randrange(24) + .5, rng.randrange(20) + .5
                end = round(rng.uniform(0, 24), 1), round(rng.uniform(0, 20), 1)
                facing = rng.choice((1, -1))
                with patch("sim.map.accelerator", return_value=None):
                    probe = grid.route(start, end, medium, rng.uniform(.5, 5), facing)
                if not probe:
                    continue
                x, y = map(int, probe[-1])
                near = [min(c + .999999, max(c + .000001, e)) for c, e in zip((x, y), end)]
                exact = hypot(end[0] - near[0], end[1] - near[1])
                for radius in (nextafter(exact, 0), exact, nextafter(exact, 99)):
                    args = (start, end, medium, radius, facing)
                    actual = grid.route(*args)
                    with patch("sim.map.accelerator", return_value=None):
                        expected = grid.route(*args)
                    self.assertEqual(actual, expected, (i, args))
                    checked[medium] += bool(actual)
            self.assertEqual(sum(api.stats()["failed"].values()), 0)
        self.assertGreater(min(checked.values()), 200)

    def test_truncated_team_case_is_not_a_pass(self):
        out = StringIO()
        with redirect_stdout(out), redirect_stderr(StringIO()):
            code = native_check.main([LIBRARY, "--case", "team", "--seed", "77", "--seconds", "1"])
        report = json.loads(out.getvalue())
        self.assertEqual((code, report["status"]), (native_check.INCOMPLETE, "incomplete"))
        self.assertEqual(report["counts"], dict(visible=4, straight=0, route=6, advance=2))
        self.assertEqual(report["problems"], ["team forward/trace: straight never completed in the library"])
        phases = {s["phase"]: s for s in report["coverage"] if s["case"] is None}
        for phase in ("load", "original", "branch"):
            self.assertEqual(phases[phase]["uncovered"], [])
        self.assertEqual(phases["original"]["completed"], phases["branch"]["completed"])
        self.assertIsNone(current())


if __name__ == "__main__":
    unittest.main()
