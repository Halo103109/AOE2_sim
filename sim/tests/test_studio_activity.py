"""Displayed activity must be what the engine executed, and must change nothing. Public data."""
from __future__ import annotations

from contextlib import nullcontext
import json
from math import pi, sin, cos
import unittest
from unittest.mock import patch

from sim.studio import activity
from sim.studio.activity import ACTS, WORK, heading
from sim.studio.battle import Battle
from sim.studio.branch import freeze, restore
from sim.studio.scenes import build
from sim.tests import studio_standin as standin
from sim.tests.studio_activity import scene
from sim.tests.test_studio_branch import ARENA, MATCH
from sim.tests.test_studio_inspection import frozen

KEYS = {"act", "face", "on", "struck", "aimIn"}
E, SE, S, SW, W, NW, N, NE = range(8)


def bare(config, ticks):
    """The same battle without a witness."""
    with patch("sim.studio.battle.witness", lambda world, tracks: nullcontext()):
        battle = Battle(build(config, standin.profiles()[config["mode"]], scripts={}))
        battle.advance(ticks)
    return battle


class Case(unittest.TestCase):
    def setUp(self):
        self.enterContext(standin.pinned())


class Scene(Case):
    @classmethod
    def setUpClass(cls):
        with standin.pinned():
            form, cls.ids = scene(standin.profiles()["match"])
            battle = Battle(form)
            cls.world, cls.names = form.world, {v: k for k, v in cls.ids.items()}
            cls.rows, cls.seats, cls.truth = [], [], []
            for _ in range(200):
                before = {u.id: (u.pos, u.cargo, u.work) for u in form.world.units.values()}
                battle.advance(1)
                assert not battle.error, battle.error
                cls.rows.append(cls.index(battle.snapshot()))
                cls.seats.append({k: battle.snapshot(k) for k in (1, 2)})
                cls.truth.append((before, {u.id: (u.pos, u.cargo, u.work, u.order.verb, u.returning)
                                           for u in form.world.units.values()}))
            cls.events = list(form.world.events)

    @classmethod
    def index(cls, frame):
        return {cls.names[int(u["id"][1:])]: u for u in frame["units"] if int(u["id"][1:]) in cls.names}

    def acts(self, role):
        """Consecutive distinct deeds with the headings and the orders held during them."""
        out = []
        for row in self.rows:
            u = row.get(role)
            if u and (not out or out[-1][0] != u["act"]):
                out.append((u["act"], {u.get("face")}, {u["order"]}))
            elif u:
                out[-1][1].add(u.get("face"))
                out[-1][2].add(u["order"])
        return out

    def test_one_gather_order_is_walking_cutting_and_carrying(self):
        acts = self.acts("cutter")
        self.assertEqual([a for a, *_ in acts][:5], ["walk", "chop", "return", "unload", "walk"])
        self.assertEqual([(f, o) for _, f, o in acts][:3],
                         [({SE}, {"gather"}), ({SE}, {"gather"}), ({NW}, {"gather"})])
        self.assertEqual([a for a, *_ in self.acts("miner")][:3], ["walk", "mine", "return"])
        self.assertEqual({(r["idler"]["act"], r["idler"].get("face")) for r in self.rows}, {("idle", None)})

    def test_work_is_reported_exactly_when_the_engine_worked(self):
        chopped = 0
        for row, (before, after) in zip(self.rows, self.truth):
            for role in ("cutter", "woodman"):
                uid = self.ids[role]
                (_, cargo, work), (_, now, done, *_) = before[uid], after[uid]
                self.assertEqual(row[role]["act"] == "chop", now > cargo or done > work)
                chopped += row[role]["act"] == "chop"
        self.assertGreater(chopped, 50)

    def test_builder_beside_the_site_and_builder_on_the_way(self):
        early = self.rows[1]
        self.assertEqual((early["near"]["act"], early["near"]["on"], early["near"]["order"]), ("build", "house", "finish"))
        self.assertEqual((early["far"]["act"], early["far"]["on"], early["far"]["order"]), ("walk", "house", "finish"))
        self.assertEqual(early["site"]["act"], "foundation")
        self.assertEqual([a for a, *_ in self.acts("far")][:3], ["walk", "build", "idle"])
        # Standing still keeps the last heading.
        face = [r["far"]["face"] for r in self.rows if r["far"]["act"] == "build"][-1]
        self.assertEqual({r["far"]["face"] for r in self.rows if r["far"]["act"] == "idle"}, {face})

    def test_shots_match_the_engine_and_turn_with_the_target(self):
        fired = {e["tick"] for e in self.events if e["event"] == "fire" and e["actor"] == self.ids["archer"]}
        shown = {i for i, r in enumerate(self.rows, 1) if r["archer"]["act"] == "strike"}
        self.assertEqual(shown, {t for t in fired if t <= len(self.rows)})
        faces = [r["archer"]["face"] for r in self.rows if r["archer"]["act"] == "strike"]
        self.assertEqual((faces[0], faces[-1]), (E, S))
        self.assertGreater(len(fired), 3)
        for tick, row in enumerate(self.rows, 1):
            u = row["archer"]
            self.assertEqual("aimIn" in u, u["act"] == "aim")
            if "struck" in u:
                self.assertIn(u["struck"], fired)
                self.assertLessEqual(tick - u["struck"], self.world.hz)
        ram = [a for a, *_ in self.acts("ram")]
        self.assertEqual(ram[0], "walk")
        self.assertIn("strike", ram)
        self.assertEqual([a for a, *_ in self.acts("knight")], ["walk", "idle"])

    def test_a_seat_learns_its_own_activity_only(self):
        seen = set()
        for both, row in zip(self.seats, self.rows):
            for seat, frame in both.items():
                for u in frame["units"]:
                    if u["owner"] == str(seat):
                        same = self.names.get(int(u["id"][1:]))
                        if same:
                            self.assertEqual({k: u[k] for k in KEYS & u.keys()},
                                             {k: row[same][k] for k in KEYS & row[same].keys()})
                        self.assertIn(u["act"], ACTS)
                    else:
                        self.assertEqual(u.keys(), {"id", "owner", "kind", "pos", "hp", "size", "group", "finished"})
                        seen.add(u["kind"])
        self.assertGreaterEqual(seen, {"villager", "militia"})   # the working enemy was in sight

    def test_rows_are_json_and_leave_the_world_alone(self):
        battle = Battle(scene(standin.profiles()["match"])[0])
        battle.advance(20)
        for k in (1, 2):
            battle.world.observe(k)
        before = frozen(battle.world)
        for k in (1, 2):
            rows = activity.rows(battle.world, battle.tracks, k)
            self.assertEqual(json.loads(json.dumps(list(rows.values()))), list(rows.values()))
        self.assertEqual(frozen(battle.world), before)


class Unchanged(Case):
    def test_world_events_and_frames_are_the_same_without_a_witness(self):
        for config, ticks in ((ARENA, 60), (MATCH, 90)):
            with self.subTest(mode=config["mode"]):
                battle, plain = Battle(build(config, standin.profiles()[config["mode"]], scripts={})), bare(config, ticks)
                battle.advance(ticks)
                self.assertEqual(battle.world.checksum(), plain.world.checksum())
                self.assertEqual(battle.world.events, plain.world.events)
                self.assertEqual(battle.world.counts, plain.world.counts)

                def old(frame):
                    return dict(frame, units=[{k: v for k, v in u.items() if k not in KEYS} for u in frame["units"]])
                self.assertEqual(old(battle.snapshot()), old(plain.snapshot()))
                self.assertTrue(battle.tracks)

    def test_a_failing_step_leaves_no_listener(self):
        battle = Battle(build(MATCH, standin.profiles()["match"], scripts={}))
        w = battle.world
        with patch("sim.combat.resolve", side_effect=ValueError("stop")):
            battle.advance(1)
        self.assertEqual(battle.error, "stop")
        for target, name in ((w, "event"), (w.construction, "contribute"), (w.construction, "plan"), (w.harvest, "work")):
            self.assertNotIn(name, vars(target))

    def test_first_frame_of_a_restored_battle_shows_the_same_activity(self):
        battle = Battle(build(MATCH, standin.profiles()["match"], scripts={}))
        battle.advance(41)
        shown = battle.snapshot()
        self.assertTrue(any(u.get("act") in WORK and "face" in u for u in shown["units"]))
        copy = restore(freeze(battle), Battle(build(MATCH, standin.profiles()["match"], scripts={})))
        self.assertEqual(copy.snapshot(), shown)
        battle.advance(5)
        copy.advance(5)
        self.assertEqual(copy.snapshot(), battle.snapshot())

    def test_nothing_is_shown_before_the_first_tick_or_after_a_move_by_hand(self):
        battle = Battle(build(ARENA, standin.profiles()["arena"], scripts={}))
        self.assertTrue(all(u["act"] == "idle" and "face" not in u for u in battle.snapshot()["units"]))
        battle.advance(12)
        unit = next(u for u in battle.snapshot()["units"] if u["act"] == "walk")
        battle.amend(dict(op="move", units=[dict(owner=int(unit["owner"]), id=int(unit["id"][1:]), pos=[15, 15])]))
        after = {u["id"]: u for u in battle.snapshot()["units"] if u["owner"] == unit["owner"]}
        self.assertEqual((after[unit["id"]]["act"], "face" in after[unit["id"]]), ("idle", False))
        self.assertTrue(any("face" in u for u in after.values()))


class Heading(unittest.TestCase):
    def test_eight_directions_and_a_steady_border(self):
        for i in range(8):
            self.assertEqual(heading(cos(i * pi / 4), sin(i * pi / 4)), i)
        self.assertEqual((heading(0, 0), heading(0, 0, 5)), (None, 5))
        border = pi / 8
        for old in (0, 1):
            self.assertEqual({heading(cos(border + d), sin(border + d), old) for d in (-.1, 0, .1)}, {old})
        self.assertEqual(heading(cos(border + .2), sin(border + .2), 0), 1)
        self.assertEqual(heading(cos(-.1), sin(-.1), 7), 0)


if __name__ == "__main__":
    unittest.main()
