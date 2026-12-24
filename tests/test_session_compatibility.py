"""Exchange small public saves with a real earlier version. No game files or private data.

The earlier engine is read from this repository's own history. Without Git or that
commit the comparison is skipped, which is not a pass.
"""
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
# The public parent of 85603a4, which changed automatic layouts and damage events.
EARLIER = "3df69fa0b3b5cdc25ade1e6dda9bd51aaf20ddbb"

# The last version before timed bursts (issue #33).
BEFORE_BURSTS = "d031ef43db6bc07f37e11a69560ade10bf943c2f"

# The reviewed head of PR #36. It ended the plan of an eliminated seat one tick later (issue #37).
BEFORE_SEAT_ENDINGS = "d5a4fb7e6189515be072c3c73dbb668861d0c8cc"

# Three seats under conquest. Seat 1 owns a tower only, so it is out in the first tick.
SEAT_PROBE = r'''
import json, sys
from pathlib import Path
from sim.session import ReplayError, Session

PLAN = {"source": "synthetic", "interrupt": "commit", "segments": [{"at": 0, "shots": 2, "attack": 5},
                                                                   {"at": 0.5, "shots": 1, "attack": 5}]}


def game(victory, eliminated, ticks):
    game = Session.scenario(dict(
        schema="sim.scenario.v1", map=dict(width=40, height=24), seed=5, hz=10, limit_s=60, victory=victory,
        slots=[dict(id=k, age=3) for k in (1, 2, 3)],
        units=[dict(label="t", kind="tower", owner=1, pos=[10, 8]),
               dict(label="b", kind="knight", owner=2, pos=[15, 8]),
               dict(label="c", kind="villager", owner=3, pos=[30, 20])],
        systems={"bursts": {"schema": "sim.bursts.v1", "weapons": {"tower": PLAN}},
                 "endgame": {"eliminated": eliminated}}))
    while not game._world.counts["fire"]:
        game.step({k: [] for k in game.required}, ticks=1)
    game.step({k: [] for k in game.required}, ticks=ticks)
    return game


def verify(path):
    try:
        Session.load(path)
    except ReplayError as exc:
        return str(exc)
    return "ok"


out, *others = map(Path, sys.argv[1:])
if others:
    print(json.dumps({p.stem: verify(p) for p in others}))
else:
    result = {}
    for name, args in (("active", ("sandbox", "keep", 8)), ("kept", ("conquest", "keep", 8)),
                       ("cleared", ("conquest", "remove", 8))):
        play = game(*args)
        play.save(out / (name + ".json"))
        world = play._world
        result[name] = dict(own=verify(out / (name + ".json")), out=world.players[1].defeated,
                            ends=world.counts["burst_end"], checksum=play.checksum)
    print(json.dumps(result))
'''

# Runs unchanged under either version, in a fresh process started in its directory.
BURST_PROBE = r'''
import json, sys
from pathlib import Path
from sim.arena import Arena, Army
from sim.session import ReplayError, Session

BURST = {"bursts": {"schema": "sim.bursts.v1", "weapons": {"archer": {"source": "synthetic", "interrupt": "commit",
         "segments": [{"at": 0, "shots": 1, "attack": 5}, {"at": 0.5, "shots": 1, "attack": 5}]}}}}
GAMES = {"plain": None, "timing": {"timing": {}},
         "missiles": {"timing": {}, "projectiles": {}, "volley": {"weapons": {}}},
         "splash": {"battlefield": {"weapons": {"archer": {"radius": 1}}}}, "bursts": BURST}


def verify(path):
    try:
        Session.load(path)
    except ReplayError as exc:
        return str(exc)
    return "ok"


out, *others = map(Path, sys.argv[1:])
if others:
    print(json.dumps({p.stem: verify(p) for p in others}))
else:
    result = {}
    for name, systems in GAMES.items():
        try:
            game = Session.arena(Arena(Army("archer:3,knight:1"), Army("archer:3,ram:1"), distance=4,
                                       systems=systems), seed=8)
        except ValueError as exc:
            result[name] = str(exc)
            continue
        for _ in range(8):
            game.step()
        result[name] = dict(damage=game._world.counts["damage"], fork=game.fork().checksum, own=game.checksum)
        game.save(out / (name + ".json"))
    print(json.dumps(result))
'''

PROBE = r'''
import json, sys
from math import hypot
from pathlib import Path
from sim import Rules
from sim.arena import Arena, Army
from sim.armies import session_factory
from sim.session import ReplayError, Session

FACTORIES = {"armies": session_factory()}


def rams(techs):
    raw = Rules.load().export()
    raw["types"]["battering_ram"] = dict(raw["types"]["ram"], radius=.9)
    raw["techs"]["up"] = dict(producer="workshop", age=3, seconds=1, cost=[1, 0, 0, 0],
                              convert=["ram", "battering_ram"])
    seats = [dict(id=1, age=3, techs=techs, roster={"ram": 4}), dict(id=2, age=3, roster={"ram": 1})]
    return Session.create("armies", dict(seats=seats), rules=Rules.from_dict(raw), factories=FACTORIES)


def duel(systems):
    game = Session.arena(Arena(Army("archer:3"), Army("archer:3"), distance=4, systems=systems), seed=8)
    for _ in range(8):
        game.step()
    return game


def facts(game):
    world = game._world
    own = [u for u in world.units.values() if u.owner == 1]
    return dict(tick=world.tick, damage=sum(e["event"] == "damage" for e in world.events),
                kinds=sorted({u.kind for u in own}),
                gap=min(hypot(a.x-b.x, a.y-b.y) for i, a in enumerate(own) for b in own[:i]))


def verify(path):
    try:
        Session.load(path, factories=FACTORIES)
    except ReplayError as exc:
        return str(exc)
    return "ok"


out, *others = map(Path, sys.argv[1:])
if others:
    print(json.dumps({p.stem: verify(p) for p in others}))
else:
    line = {"projectiles": {"weapons": {"archer": {"mode": "line"}}, "default": None}}
    result = {}
    for name, game in (("plain_rams", rams([])), ("upgraded_rams", rams(["up"])),
                       ("plain_fight", duel(None)), ("missile_fight", duel(line))):
        path = out / (name + ".json")
        game.save(path)
        result[name] = dict(facts(game), own=verify(path))
    print(json.dumps(result))
'''


def probe(home, *paths, code=PROBE):
    run = subprocess.run([sys.executable, "-E", "-S", "-B", "-c", code, *map(str, paths)],
                         cwd=home, capture_output=True, text=True, timeout=120)
    if run.returncode:
        raise AssertionError(run.stderr)
    return json.loads(run.stdout)


class CrossVersion:
    """Play the same games in both versions, then let each one read the other's saves."""

    @classmethod
    def setUpClass(cls):
        try:
            pack = subprocess.run(["git", "-C", str(ROOT), "archive", cls.commit, "sim"],
                                  capture_output=True, timeout=60)
        except OSError:
            raise unittest.SkipTest("needs Git to read the earlier version") from None
        if pack.returncode:
            raise unittest.SkipTest("the earlier version is not in this checkout's history")
        temp = TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        base = Path(temp.name)
        homes = dict(old=base / "engine", new=ROOT)
        with tarfile.open(fileobj=io.BytesIO(pack.stdout)) as tree:
            tree.extractall(homes["old"], filter="data")
        cls.facts, cls.crossed = {}, {}
        for name, home in homes.items():
            (base / name).mkdir()
            cls.facts[name] = probe(home, base / name, code=cls.code)
        for name, home in homes.items():
            other = base / ("new" if name == "old" else "old")
            cls.crossed[name] = probe(home, base / name, *sorted(other.glob("*.json")), code=cls.code)


class EarlierVersionTests(CrossVersion, unittest.TestCase):
    commit, code = EARLIER, PROBE

    def test_each_version_verifies_its_own_saves(self):
        for name, games in self.facts.items():
            with self.subTest(version=name):
                self.assertEqual({k: v["own"] for k, v in games.items()}, dict.fromkeys(games, "ok"))

    def test_unaffected_saves_verify_in_both_directions(self):
        for name, games in self.crossed.items():
            with self.subTest(reader=name):
                self.assertEqual((games["plain_rams"], games["plain_fight"]), ("ok", "ok"))
                self.assertGreater(self.facts[name]["plain_fight"]["damage"], 0)
                self.assertAlmostEqual(self.facts[name]["plain_rams"]["gap"], 1.1)

    def test_an_upgraded_automatic_layout_is_refused_at_tick_zero(self):
        for name, gap in (("old", 1.1), ("new", 1.86)):
            with self.subTest(version=name):
                game = self.facts[name]["upgraded_rams"]
                self.assertEqual((game["tick"], game["damage"], game["kinds"]), (0, 0, ["battering_ram"]))
                self.assertAlmostEqual(game["gap"], gap)
                self.assertIn("replay mismatch at initial.state", self.crossed[name]["upgraded_rams"])

    def test_missile_damage_is_refused_for_its_event_digest(self):
        for name, games in self.crossed.items():
            with self.subTest(reader=name):
                self.assertGreater(self.facts[name]["missile_fight"]["damage"], 0)
                self.assertRegex(games["missile_fight"], r"replay mismatch at turn \d+\.checkpoint\.events")


class BeforeBurstsTests(CrossVersion, unittest.TestCase):
    commit, code = BEFORE_BURSTS, BURST_PROBE

    def test_worlds_without_bursts_are_byte_identical_in_both_directions(self):
        names = {"plain", "timing", "missiles", "splash"}
        for name in names:
            with self.subTest(game=name):
                self.assertEqual(self.facts["old"][name], self.facts["new"][name])
                self.assertGreater(self.facts["new"][name]["damage"], 0)
        for reader, games in self.crossed.items():
            with self.subTest(reader=reader):
                self.assertEqual({k: v for k, v in games.items() if k in names}, dict.fromkeys(names, "ok"))

    def test_the_earlier_version_refuses_a_burst_save(self):
        self.assertIn("unknown systems", self.facts["old"]["bursts"])
        self.assertGreater(self.facts["new"]["bursts"]["damage"], 0)
        self.assertIn("unknown systems", self.crossed["old"]["bursts"])


class BeforeSeatEndingTests(CrossVersion, unittest.TestCase):
    commit, code = BEFORE_SEAT_ENDINGS, SEAT_PROBE

    def test_only_kept_seats_with_an_open_plan_changed(self):
        for name, games in self.facts.items():
            with self.subTest(version=name):
                self.assertEqual({k: (v["own"], v["ends"]) for k, v in games.items()}, dict.fromkeys(games, ("ok", 1)))
                self.assertEqual({k: v["out"] for k, v in games.items()}, dict(active=False, kept=True, cleared=True))
        for reader, games in self.crossed.items():
            with self.subTest(reader=reader):
                self.assertEqual((games["active"], games["cleared"]), ("ok", "ok"))
                self.assertIn("replay mismatch", games["kept"])


if __name__ == "__main__":
    unittest.main()
