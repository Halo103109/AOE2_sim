"""Displayed activity must be what the engine executed, and must change nothing. Public data."""
from __future__ import annotations

from contextlib import nullcontext
import json
from math import pi, sin, cos
import unittest
from unittest.mock import patch

from sim import Grid, Order, Slot, World
from sim.studio import activity, branch
from sim.studio.activity import ACTS, WORK, heading
from sim.studio.battle import Battle
from sim.studio.branch import freeze, restore
from sim.studio.scenes import build
from sim.tests import studio_standin as standin
from sim.tests.studio_activity import scene
from sim.tests.test_studio_branch import ARENA, MATCH
from sim.tests.test_studio_inspection import frozen

KEYS = {"act", "face", "on", "struck", "aimIn", "why"}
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


class Orders:
    """A seat that only plays back fixed orders. Plain data, so a restore point can hold it."""
    def __init__(self, ticks):
        self.ticks = ticks

    def __call__(self, view):
        return self.ticks.get(view.tick, ())


def staged(mode, rows, units, orders, seed=3):
    """A small public world. ``units``: role -> spawn arguments. ``orders``: tick -> (role, verb, target role)."""
    profile = standin.profiles()[mode]
    form = build(dict(arena=ARENA, match=MATCH)[mode], profile, scripts={})
    systems = profile.options["systems"] if mode == "match" else profile.options
    w = World(Grid(rows), [Slot(k, stock=(500,) * 4) for k in (1, 2)], seed=seed, rules=profile.rules, hz=2,
              victory="sandbox", limit_s=600, systems=systems)
    ids = {role: w.spawn(owner, kind, pos, **more) for role, (owner, kind, pos, more) in units.items()}
    target = {role: ids[role] if units[role][0] == 1 else w.contact_id(1, ids[role]) for role in units}
    plan = {tick: tuple(Order(ids[role], verb, *([target[goal]] if goal else [])) for role, verb, goal in rows)
            for tick, rows in orders.items()}
    form.world, form.controllers, form.periods = w, {1: Orders(plan), 2: Orders({})}, {1: 1, 2: 1}
    return Battle(form), ids


def shown(battle, ids, seat=None):
    names = {f"u{uid}": role for role, uid in ids.items()}
    return {names[u["id"]]: u for u in battle.snapshot(seat)["units"] if "maxHp" in u and u["id"] in names}


class Reported(Case):
    """The three wrong displays found in review, in both modes and on real worlds."""
    FIELD = ["." * 30] * 30

    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(branch._CLASSES, {"tests.Orders": Orders}))

    def test_a_blocked_builder_does_not_borrow_the_progress_of_another(self):
        river = ["." * 10 + "~~" + "." * 12] * 16
        units = dict(site=(1, "house", (7, 7), dict(foundation=True)), near=(1, "villager", (5.5, 7), {}),
                     far=(1, "villager", (13.5, 7), {}))
        for mode in ("arena", "match"):
            with self.subTest(mode=mode):
                battle, ids = staged(mode, river, units, {0: [("near", "finish", "site"), ("far", "finish", "site")]})
                w = battle.world
                self.assertEqual(w.construction is None, mode == "arena")
                for tick in range(1, 7):
                    left = w.units[ids["site"]].builders_needed
                    battle.advance(1)
                    row, far = shown(battle, ids), w.units[ids["far"]]
                    self.assertEqual((battle.error, left - w.units[ids["site"]].builders_needed), ("", 1))
                    self.assertEqual((far.pos, far.blocked, far.order.verb), ((13.5, 7), tick, "finish"))
                    self.assertEqual((row["near"]["act"], row["far"]["act"]), ("build", "wait"))
                    self.assertNotIn("face", row["far"])

    def test_without_the_module_the_named_builders_are_the_work_done(self):
        # Three in reach and 50 ticks of work: the last tick has work for two of them only.
        units = dict(site=(1, "house", (7, 7), dict(foundation=True)), west=(1, "villager", (5.5, 7), {}),
                     east=(1, "villager", (8.5, 7), {}), north=(1, "villager", (7, 5.5), {}),
                     late=(1, "villager", (20, 7), {}))
        crew = ("west", "east", "north", "late")
        battle, ids = staged("arena", self.FIELD, units, {0: [(role, "finish", "site") for role in crew]})
        site, done = battle.world.units[ids["site"]], []
        while site.builders_needed:
            left = site.builders_needed
            battle.advance(1)
            row = shown(battle, ids)
            done.append(sum(row[role]["act"] == "build" for role in crew))
            self.assertEqual(done[-1], left - site.builders_needed)
            self.assertLess(len(done), 40)
        self.assertEqual((done[0], sum(done), done[-1]), (3, 50, 2))
        battle.advance(1)
        self.assertNotIn("build", {shown(battle, ids)[role]["act"] for role in crew})

    def test_a_cancelled_aim_keeps_its_heading(self):
        for mode in ("arena", "match"):
            for face in range(8):
                with self.subTest(mode=mode, face=face):
                    goal = 15 + 3.5 * cos(face * pi / 4), 15 + 3.5 * sin(face * pi / 4)
                    units = dict(archer=(1, "archer", (15, 15), {}), foe=(2, "villager", goal, {}))

                    def start():
                        return staged(mode, self.FIELD, units, {0: [("archer", "attack", "foe")], 1: [("archer", "idle", None)]})
                    battle, ids = start()
                    battle.advance(1)
                    aimed, point = shown(battle, ids)["archer"], freeze(battle)
                    self.assertEqual((aimed["act"], aimed["face"]), ("aim", face))
                    battle.advance(3)
                    self.assertEqual((battle.world.units[ids["archer"]].pos, battle.world.counts["fire"]), ((15, 15), 0))
                    after = shown(battle, ids)["archer"]
                    self.assertEqual((after["act"], after["order"], after["face"]), ("idle", "idle", face))
                    self.assertEqual(shown(battle, ids, 1)["archer"]["face"], face)
                    # Nobody looked at an earlier frame, or the battle went on from a point: the same picture.
                    blind, resumed = start()[0], restore(point, start()[0])
                    blind.advance(4)
                    resumed.advance(3)
                    self.assertEqual(blind.snapshot(), battle.snapshot())
                    self.assertEqual(resumed.snapshot(), battle.snapshot())
                    self.assertEqual(restore(freeze(battle), start()[0]).snapshot(), battle.snapshot())

    def test_an_order_dropped_by_hand_on_the_spot_keeps_the_heading(self):
        units = dict(archer=(1, "archer", (15, 15), {}), foe=(2, "villager", (15, 18.5), {}))
        battle, ids = staged("arena", self.FIELD, units, {0: [("archer", "attack", "foe")]})
        battle.advance(1)
        battle.amend(dict(op="move", units=[dict(owner=1, id=ids["archer"], pos=[15, 15])]))
        row = shown(battle, ids)["archer"]
        self.assertEqual((row["act"], row["order"], row["face"]), ("idle", "idle", S))

    def test_a_firing_building_says_so(self):
        units = dict(tower=(1, "tower", (8, 15), {}), castle=(1, "castle", (20, 15), {}),
                     first=(2, "house", (8, 19), {}), second=(2, "house", (20, 20), {}))
        for mode in ("arena", "match"):
            with self.subTest(mode=mode):
                battle, ids = staged(mode, self.FIELD, units, {0: [("tower", "attack", "first"), ("castle", "attack", "second")]})
                w, strikes = battle.world, 0
                for tick in range(1, 13):
                    battle.advance(1)
                    fired = {e["actor"] for e in w.events if e["event"] == "fire" and e["tick"] == tick}
                    row = shown(battle, ids)
                    for role in ("tower", "castle"):
                        u = row[role]
                        self.assertEqual(u["act"] == "strike", ids[role] in fired, (tick, role, u))
                        self.assertFalse("struck" in u and u["act"] == "wait", (tick, role, u))
                        self.assertNotIn("face", u)
                        if u["act"] == "strike":
                            self.assertEqual((u["struck"], u["on"]), (tick, "house"))
                            strikes += 1
                    if tick == 1:
                        self.assertEqual(len(fired), 2)
                    for u in battle.snapshot(2)["units"]:
                        if u["owner"] == "1":
                            self.assertFalse((KEYS | {"order"}) & u.keys())
                self.assertGreater(strikes, 2)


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
                    out = dict(frame, units=[{k: v for k, v in u.items() if k not in KEYS} for u in frame["units"]])
                    out.pop("fallen", None)      # display only, too: the last pictures of the dead
                    return out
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
