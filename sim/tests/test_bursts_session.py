"""Save, fork, replay and restore matches in the middle of a burst, also in new processes."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from sim import Order
from sim.accounting import summarize
from sim.burst_report import main, report
from sim.bursts import SCHEMA
from sim.match import Match, openings
from sim.per import host_snapshot
from sim.per.host_match import Package, Schedule, ScriptMatch
from sim.per.sources import MappingSource
from sim.session import Limits, ReplayError, Session
from sim.session.codec import digest
from sim.tests.test_host_snapshot import evidence, follow
from sim.trajectory_report import report as trajectories

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "sim" / "examples" / "bursts.json"
BOW = dict(source="synthetic test", interrupt="commit", segments=[
    dict(at=0, shots=2, attack=5), dict(at=.5, shots=1, attack="rule"), dict(at=1.25, shots=3, attack=4)])
SPLIT, END = 7, 40


def settings(**weapons):
    return dict(bursts=dict(schema=SCHEMA, weapons=weapons or dict(archer=BOW)))


def scenario(systems=None):
    """Three seats; the archers miss often, so every branch must keep its random stream."""
    wide = {"default": {"mode": "line", "spread": 2.5}}
    return dict(schema="sim.scenario.v1", map=dict(width=36, height=24), seed=7, hz=10, limit_s=60,
                slots=[dict(id=2, team=1), dict(id=5, team=1), dict(id=9, team=2)],
                units=[dict(label="a", kind="archer", owner=2, pos=[10, 8]),
                       dict(label="b", kind="archer", owner=5, pos=[10, 12]),
                       dict(label="t", kind="town_center", owner=9, pos=[15, 10])],
                orders=[dict(owner=2, actor="a", verb="attack", target="t"),
                        dict(owner=5, actor="b", verb="attack", target="t")],
                systems=systems or {**settings(), "timing": {}, "projectiles": wide})


def hold(game, ticks=1):
    game.step({k: [] for k in game.required}, ticks=ticks)


def facts(game):
    return dict(checksum=game.checksum, report=game.referee_report(), events=digest(game.referee_events()),
                state=game._world.systems.bursts.state(), ledger=digest(report(game.referee_events())))


def continue_session(path, signature):
    """Entry point of a new interpreter."""
    game = Session.load(path, expected=signature)
    before = facts(game)
    hold(game, 40)
    print(json.dumps([before, facts(game)]))


def scripted():
    package = Package(MappingSource({"self.per": b"(defrule (true) => (train villager))"}), "self.per")
    book = openings()
    book["start"] = [*book["start"], ["archer", 10, 0], ["archer", 10, 2]]
    book["systems"] = {**settings(), "timing": {}, "projectiles": {}, "posture": {}, "endgame": {}}
    return ScriptMatch(Match(spacing=25, limit_s=600), {1: package, 2: package}, book=book, seed=3,
                       schedule=Schedule(auto_gather=True, allow_approximate=True))


def continue_snapshot(path, signature):
    print(json.dumps(follow(host_snapshot.load(scripted(), path, expected=signature), END)))


def child(function, *args, seed):
    code = f"import sys; from sim.tests.test_bursts_session import {function}; {function}(*sys.argv[1:])"
    env = {k: os.environ[k] for k in ("SYSTEMROOT",) if k in os.environ}
    run = subprocess.run([sys.executable, "-B", "-S", "-c", code, *map(str, args)], cwd=ROOT, text=True,
                         capture_output=True, timeout=120, env=env | {"PYTHONHASHSEED": seed})
    if run.returncode:
        raise AssertionError(run.stderr)
    return json.loads(run.stdout)


class BurstSessionTests(unittest.TestCase):
    def setUp(self):
        self.game = Session.scenario(scenario())
        hold(self.game, 7)          # released at tick 5, next segments due at 10 and 18
        active = self.game._world.systems.bursts.state()["active"]
        self.assertEqual([row[4:6] for row in active], [[5, 1], [5, 1]])
        self.assertTrue(self.game._world.shots, "a sent segment is still in flight")

    def test_load_fork_and_new_processes_continue_identically(self):
        raw, signature = self.game.dumps(), self.game.checksum
        loaded, fork = Session.loads(raw, expected=signature), self.game.fork()
        before = json.loads(json.dumps(facts(self.game)))
        with TemporaryDirectory() as folder:
            path = Path(folder) / "burst.json"
            self.game.save(path)
            seeds = [s for s in ("1", "2", "3") if s != os.environ.get("PYTHONHASHSEED")][:2]
            remote = [child("continue_session", path, signature, seed=s) for s in seeds]
        for game in (self.game, loaded, fork):
            hold(game, 40)
        after = json.loads(json.dumps(facts(self.game)))
        self.assertEqual((loaded.dumps(), fork.dumps()), (self.game.dumps(),)*2)
        self.assertEqual(loaded.referee_events(), self.game.referee_events())
        self.assertEqual(remote, [[before, after]]*2)
        ledger = report(self.game.referee_events())
        self.assertEqual(ledger["issues"], [])
        self.assertTrue(ledger["totals"]["hit"] and ledger["totals"]["missed"])

    def test_every_turn_replays_and_one_run_equals_many_steps(self):
        whole = Session.scenario(scenario())
        hold(whole, 45)
        for _ in range(38):
            hold(self.game)
        self.assertEqual(whole.referee_events(), self.game.referee_events())
        self.assertEqual(whole._world.checksum(), self.game._world.checksum())
        raw = self.game.dumps()
        for at in (0, 1, 3, 4, 12, 39):
            rewound = Session.loads(raw, at=at)
            for index in range(at, 39):
                hold(rewound, 1 if index else 7)
            self.assertEqual(rewound.dumps(), raw, at)

    def test_interruption_replays_with_its_reason(self):
        cancel = Session.scenario(scenario({**settings(archer=dict(BOW, interrupt="cancel")), "projectiles": {}}))
        hold(cancel, 7)
        archer = cancel.observe(2).own[0].id
        cancel.step({2: [Order(archer, "idle")], 5: [], 9: []}, ticks=30)
        ends = [(e["actor"] == archer, e["reason"], e["cancelled"]) for e in cancel.referee_events()
                if e["event"] == "burst_end"]
        self.assertEqual(ends[:2], [(True, "order", 2), (False, "complete", 0)])
        self.assertEqual(Session.loads(cancel.dumps()).referee_events(), cancel.referee_events())

    def test_altered_or_unknown_settings_are_refused(self):
        def edited(change):
            envelope = json.loads(self.game.dumps())
            change(envelope["payload"]["start"]["config"]["systems"]["bursts"])
            envelope["sha256"] = digest(envelope["payload"])
            return json.dumps(envelope)

        for change, reason in ((lambda c: c.update(schema="sim.bursts.v2"), "schema"),
                               (lambda c: c["weapons"]["archer"].pop("source"), "source"),
                               (lambda c: c["weapons"]["archer"]["segments"][1].update(at=.6), "mismatch"),
                               (lambda c: c["weapons"].clear(), "mismatch")):
            with self.subTest(reason=reason), self.assertRaisesRegex(ReplayError, reason):
                Session.loads(edited(change))

    def test_the_shot_budget_covers_a_whole_burst(self):
        salvo = dict(BOW, segments=[dict(at=x, shots=50, attack=1) for x in (0, .5)])
        config = scenario(settings(archer=salvo))
        self.assertTrue(Session.scenario(config, limits=Limits(shots=100)))
        with self.assertRaisesRegex(ValueError, "burst shot count"):
            Session.scenario(config, limits=Limits(shots=99))
        flood = dict(source="x", interrupt="cancel", stream=dict(every=1e-9, count=10**12, shots=1, attack=1))
        with self.assertRaisesRegex(ValueError, "burst shot count"):
            Session.scenario(scenario(settings(archer=flood)))

    def test_existing_reports_agree_with_the_ledger(self):
        hold(self.game, 200)
        world, events = self.game._world, self.game.referee_events()
        ledger, flights = report(events), trajectories(events)["global"]
        total = ledger["totals"]
        self.assertGreater(total["actual"], 0)
        self.assertEqual(flights["launched"], total["shots"])
        self.assertEqual(flights["outcomes"]["unresolved"], total["in_flight"])
        self.assertEqual(flights["outcomes"]["primary_hit"], total["hit"])
        books = summarize(world, partial=True)
        dealt = sum(books["players"][k]["combat"]["damage_dealt"]["total"]["actual"] for k in ("2", "5"))
        self.assertAlmostEqual(dealt, total["actual"])
        target = next(u for u in world.units.values() if u.owner == 9)
        self.assertAlmostEqual(world.spec(target).hp-target.hp, total["actual"])

    def test_snapshot_restores_a_running_burst_without_history(self):
        root = scripted()
        match = root.fork()
        match.run(SPLIT)
        world = match._game._world
        self.assertTrue(world.systems.bursts.active and world.shots)
        self.assertTrue(any(b.next < 3 for b in world.systems.bursts.active.values()))
        raw = host_snapshot.dumps(match)
        copy = host_snapshot.loads(root, raw)
        self.assertEqual(host_snapshot.dumps(copy), raw)
        with TemporaryDirectory() as folder:
            path = Path(folder) / "burst-snapshot.json"
            signature = host_snapshot.save(match, path)
            remote = child("continue_snapshot", path, signature, seed="4")
        expected = follow(match, END)
        self.assertEqual(follow(copy, END), expected)
        self.assertEqual(remote, json.loads(json.dumps(expected)))
        self.assertEqual(evidence(copy), evidence(match))
        self.assertEqual(report(match._game._world.events)["issues"], [])

    def test_public_example_reconciles_at_every_rate(self):
        import contextlib
        import io
        damage = []
        for hz in ("4", "10", "20"):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(main([str(EXAMPLE), "--hz", hz]), 0)
            result = json.loads(out.getvalue())
            damage.append((result["totals"], [u["hp"] for u in result["units"]]))
            self.assertEqual({b["weapon"] for b in result["bursts"]}, {"tower", "archer", "militia"})
        self.assertEqual(damage, damage[:1]*3)


if __name__ == "__main__":
    unittest.main()
