"""Recording integrity, supplied factories and independent-process CLI checks."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sim import Grid, Order, Rules, Slot, World
from sim.session import Limits, ReplayError, Session
from sim.session.codec import digest


ROOT = Path(__file__).resolve().parents[2]


def recording():
    game = Session.arena(dict(left="knight:2", right="pikeman:2", distance=6, limit_s=45),
                         manual=[1], seed=43)
    for step in (1, 3, 5):
        game.step({1: [Order(game.observe(1).own[0].id, "guard")]}, ticks=step)
    return game


def mutate(game, change):
    wrapper = json.loads(game.dumps())
    body = wrapper["payload"]
    change(body)
    # This simulates an intact transport digest on a logically inconsistent record.
    wrapper["sha256"] = digest(body)
    return json.dumps(wrapper)


def guard(view):
    return [Order(u.id, "guard") for u in view.own]


def custom(config, *, seed, rules, reverse):
    ids = config["ids"]
    w = World(Grid.plain(40, 20), [Slot(k) for k in ids], rules=rules, seed=seed, trace=True)
    for i, slot in enumerate(ids):
        x = (i+1) * 5
        w.spawn(slot, config["kind"], (40-x if reverse else x, 10))
    return w, {ids[-1]: guard}


class Recording(unittest.TestCase):
    def test_custom_factory_must_be_supplied_locally(self):
        config = dict(ids=[3, 5, 11, 98], kind="militia")
        registered = {"line-v1": custom}
        game = Session.create("line-v1", config, seed=51, reverse=True, factories=registered)
        config["ids"].clear()
        self.assertEqual(game.required, (3, 5, 11))
        self.assertEqual(game.observe(3).own[0].pos, (35, 10))
        game.step({3: [], 5: [], 11: []})
        self.assertEqual(game.receipts(98)[0].verb, "guard")
        with self.assertRaisesRegex(ReplayError, "unknown game factory"):
            Session.loads(game.dumps())
        restored = Session.loads(game.dumps(), factories=registered)
        self.assertEqual(restored.dumps(), game.dumps())
        self.assertEqual(restored.required, (3, 5, 11))

    def test_every_checkpoint_column_and_decision_is_verified(self):
        game = recording()
        for name in ("events", "state", "observations", "tick"):
            for target in ("initial", "last"):
                with self.subTest(name=name, target=target):
                    def change(body):
                        field = body["initial"] if target == "initial" else body["frames"][-1]["checkpoint"]
                        field[name] = 0 if name == "tick" else "different"
                        if name == "tick":
                            field[name] = -1
                    with self.assertRaisesRegex(ReplayError, name):
                        Session.loads(mutate(game, change), at=0)

        def final(body):
            return body["frames"][-1]

        for change in (
            lambda b: final(b)["receipts"][0].__setitem__(2, "wrong"),
            lambda b: final(b)["orders"]["1"][0].update(verb="idle"),
            lambda b: b["frames"][0]["orders"]["2"].clear(),
            lambda b: b["frames"][0].update(ticks=True),
            lambda b: b["frames"].reverse(),
            lambda b: final(b).update(external=[1, 1]),
            lambda b: final(b).update(external=[True]),
            lambda b: final(b).update(orders={}),
            lambda b: b["start"]["rules"].update(label="changed"),
            lambda b: b["start"].update(seed=9712),
            lambda b: b.update(schema="future.version"),
            lambda b: b.update(extra={}),
        ):
            with self.subTest(change=change), self.assertRaises(ReplayError):
                Session.loads(mutate(game, change))

    def test_rejects_stale_digest_duplicates_invalid_numbers_and_embedded_paths(self):
        game = recording()
        with self.assertRaises(ReplayError):
            Session.loads(game.dumps(), expected="wrong")
        with self.assertRaises(ReplayError):
            Session.loads(game.dumps().replace(b'"ticks":5', b'"ticks":6'))
        for raw in (b"\x80\x04garbage", b'{"x":NaN}', b'{"x":1e999}',
                    b'{"x":1,"x":1}', b'{}', b'[]', b'null', b'{"x":"\\ud800"}'):
            with self.assertRaises(ReplayError):
                Session.loads(raw)
        for name in ("config", "rules", "book"):
            blob = mutate(game, lambda b: b["start"].update({name: "untrusted.json"}))
            with patch.object(Path, "open", side_effect=AssertionError("unexpected file access")):
                with self.assertRaises(ReplayError):
                    Session.loads(blob)
        blob = mutate(game, lambda b: b["start"].update(mode="module.function"))
        with self.assertRaisesRegex(ReplayError, "unknown game factory"):
            Session.loads(blob)

    def test_safety_budgets_are_checked_before_replay(self):
        game = recording()
        for limits in (Limits(bytes=300), Limits(orders=1), Limits(frames=2), Limits(ticks=5),
                       Limits(entities=2), Limits(cells=64)):
            with self.subTest(limits=limits), self.assertRaises(ReplayError):
                Session.loads(game.dumps(), limits=limits)
        huge = mutate(game, lambda b: b["start"]["config"].update(distance=10**12))
        with patch("sim.arena.setup", side_effect=AssertionError("allocated oversized map")):
            with self.assertRaisesRegex(ReplayError, "cell budget"):
                Session.loads(huge)
            for name in ("sight", "shots"):
                giant = dict(targets=["knight"], add={name: 10**10})
                raw = mutate(game, lambda b: b["start"]["rules"].update(
                    civilizations={"giant": dict(effects=[giant])}))
                with self.assertRaisesRegex(ReplayError, "budget"):
                    Session.loads(raw)
        with self.assertRaises(ReplayError):
            Session.match(dict(teams=[1, 2], terrain="coast", spacing=10**12))
        with self.assertRaises(ReplayError):
            Session.scenario(dict(schema="sim.scenario.v1", slots=[dict(id=3)],
                                  map=dict(width=10**10, height=70)))

    def test_static_rules_and_arena_fighter_restore_without_default_files(self):
        game = recording()
        with patch.object(Rules, "load", side_effect=AssertionError("read external profile")):
            restored = Session.loads(game.dumps())
        self.assertEqual(game.dumps(), restored.dumps())
        with self.assertRaises(ReplayError):
            Session.loads(game.dumps(), at=game.turn.index + 1)
        with self.assertRaises(ReplayError):
            Session.loads(game.dumps(), policies={2: guard})

    def test_atomic_error_and_controller_takeover_at_an_earlier_position(self):
        game = recording()
        before = game.dumps()
        branch = game.fork(manual=[2])
        branch.step({2: []})
        self.assertEqual(game.dumps(), before)
        restored = Session.loads(branch.dumps(), at=game.turn.index)
        self.assertEqual(restored.manual, (2,))
        restored.step({2: []})
        self.assertEqual(branch.dumps(), restored.dumps())
        other = Session.loads(branch.dumps(), at=1)
        self.assertEqual(other.manual, (1,))
        with self.assertRaises(ValueError):
            other.step({2: []})

    def test_cannot_masquerade_as_a_builtin_controller_after_tampering(self):
        original = recording()
        # Explicit manual guard actions cannot be reproduced by the charge policy.
        changed = mutate(original, lambda b: b["frames"][0].update(external=[]))
        with self.assertRaisesRegex(ReplayError, "orders"):
            Session.loads(changed)

    def test_integrity_pin_distinguishes_individually_valid_prefixes(self):
        full = recording()
        prefix = Session.loads(full.dumps(), at=1)
        self.assertNotEqual(prefix.checksum, full.checksum)
        with self.assertRaises(ReplayError):
            Session.loads(prefix.dumps(), expected=full.checksum)
        self.assertEqual(Session.loads(prefix.dumps()).turn.index, 1)


class Commands(unittest.TestCase):
    def invoke(self, *args, data=None, success=True):
        result = subprocess.run([sys.executable, "-E", "-B", "-S", "-m", "sim.session", *args],
                                cwd=ROOT, input=data, text=True, capture_output=True)
        if success:
            self.assertEqual(result.returncode, 0, result.stderr)
            return [json.loads(s) for s in result.stdout.splitlines()]
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("Traceback", result.stderr)
        return result.stderr

    def test_independent_processes_resume_verify_rewind_and_export_one_seat(self):
        with TemporaryDirectory() as folder:
            p = Path(folder)
            start, middle, end = (p / f"{i}.json" for i in range(3))
            game = recording()
            anchor = game.save(start)
            checked, = self.invoke("verify", start, "--expected", anchor)
            self.assertEqual(checked["sha256"], anchor)
            row, = self.invoke("show", start, "--seat", "1")
            self.assertEqual(set(row), {"step", "view", "orders", "receipts", "active"})
            self.assertEqual(row["view"]["owner"], 1)
            self.invoke("step", start, middle, "--orders", "-", data='[{"1":[]},{"1":[]}]')
            game.step({1: []})
            game.step({1: []})
            self.assertEqual(game.dumps(), middle.read_bytes())
            history = self.invoke("replay", middle, "--seat", "1")
            self.assertEqual(len(history), 6)
            self.assertEqual(history[0]["orders"], [])
            self.assertTrue(all(r["view"]["owner"] == 1 for r in history))
            self.invoke("step", middle, end, "--at", "3", "--hold", "--steps", "2")
            self.assertEqual(middle.read_bytes(), end.read_bytes())
            self.invoke("step", start, middle, "--hold", success=False)
            self.assertEqual(game.dumps(), middle.read_bytes())
            self.invoke("verify", start, "--expected", "invalid", success=False)

    def test_embedded_per_seat_civilization_and_age_across_processes(self):
        data = Rules.load().export()
        data["civilizations"] = {
            "north": dict(label="北地", disabled=["pikeman"], rates={"wood": 1.1}, housing=5,
                          effects=[dict(targets=["knight", "villager"], multiply={"hp": 1.2})]),
        }
        game = Session.match(dict(teams=[2, 5, 2], civs=["north", "", "north"],
                                  ages=[3, 2, 3], cap=83), rules=data, manual=[1, 3])
        self.assertEqual(game.observe(1).pop_cap, 83)
        self.assertEqual(game.observe(2).age, 2)
        self.assertEqual(game.observe(2).civ, "")
        self.assertEqual(game.observe(2).disabled, ())
        arena = Session.arena(dict(left=dict(roster="knight", age=3, civ="north"),
                                   right="spearman"), rules=data)
        scenario = Session.scenario(dict(
            schema="sim.scenario.v1", map=dict(width=45, height=25),
            slots=[dict(id=2, civ="north", age=3), dict(id=8)],
            units=[dict(label="a", owner=2, kind="villager", pos=[8.5, 8.5])],
        ), rules=data)
        data.clear()
        for session, kind, hp in ((game, "villager", 30), (arena, "knight", 120),
                                  (scenario, "villager", 30)):
            with self.subTest(kind=kind, seats=session.seats), TemporaryDirectory() as folder:
                first = session.seats[0]
                view = session.observe(first)
                self.assertEqual((view.civ, view.disabled, view.age), ("north", ("pikeman",), 3))
                self.assertEqual(view.active_players, session.seats)
                self.assertEqual(next(u.hp for u in view.own if u.kind == kind), hp)
                path, output = Path(folder)/"in", Path(folder)/"out"
                batch = {k: [] for k in session.required}
                session.step(batch)
                session.save(path)
                self.invoke("step", path, output, "--hold")
                session.step(batch)
                self.assertEqual(output.read_bytes(), session.dumps())

    def test_cli_new_and_non_contiguous_seats(self):
        with TemporaryDirectory() as folder:
            p = Path(folder)
            book = ROOT / "sim/examples/shore.json"
            row, = self.invoke("new", "scenario", p/"shore", "--config", book)
            self.assertEqual(row["manual"], [2, 7])
            self.invoke("step", p/"shore", p/"bad", "--orders", "-", data='{"2":[]}', success=False)
            self.assertFalse((p/"bad").exists())
            self.invoke("step", p/"shore", p/"ok", "--orders", "-",
                        data='{"2":[],"7":[]}', success=True)
            match, = self.invoke("new", "match", p/"match", "--manual", "1", "--seed", "78")
            self.assertEqual(match["manual"], [1])
            arena, = self.invoke("new", "arena", p/"arena", "--left", "knight:3",
                                 "--right", "spearman:5", "--manual", "all")
            self.assertEqual(arena["required"], [1, 2])
            self.invoke("step", p/"arena", p/"next", "--manual", "none", "--steps", "2")


if __name__ == "__main__":
    unittest.main()
