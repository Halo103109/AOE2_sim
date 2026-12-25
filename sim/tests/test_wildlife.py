"""Separate animals: placement, behavior, food ledger, privacy, records and frozen old profiles."""
from collections import Counter
from copy import deepcopy
import json
from math import dist
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from sim import Grid, Order, Slot, World, converted, wildlife
from sim.__main__ import execute, parser
from sim.accounting import summarize
from sim.economy import audit
from sim.map import CARDINAL
from sim.match import Match, openings, play, setup
from sim.model import LivestockView, WILDLIFE_VIEWS
from sim.per import Seat
from sim.per.host_controller import HostController
from sim.rules import Rules, digest
from sim.session import Session
from sim.studio.activity import witness
from sim.tests import studio_standin as standin
from sim.tests.test_host_vm import script
from sim.viewer import frame

SIM = Path(__file__).resolve().parents[1]
RULES = Rules.load(SIM / "standard.json")
BASE = json.loads((SIM / "combined.json").read_text(encoding="utf8"))
BOOK = wildlife.opening(BASE)
SYSTEMS = {k: BOOK["systems"][k] for k in ("harvest", "wildlife")}


def world(*, width=48, height=30, **species):
    """An empty field. Keyword arguments change single species values."""
    systems = deepcopy(SYSTEMS)
    for name, values in species.items():
        systems["wildlife"]["species"][name].update(values)
    return World(Grid.plain(width, height), [Slot(1), Slot(2)], hz=4, systems=systems)


def steps(w, n):
    for _ in range(n):
        w.step()


class Placement(TestCase):
    def test_every_terrain_and_seat_count_is_fair_reachable_and_dry(self):
        for terrain, teams in (("open", (None, None)), ("open", (1, 1, 2)), ("coast", (None, None)),
                               ("islands", (1, 2, 3))):
            for seed in (0, 17):
                with self.subTest(terrain=terrain, seats=len(teams), seed=seed):
                    w, control = setup(Match(teams=teams, terrain=terrain), seed=seed, rules=RULES, book=BOOK)
                    beasts = w.livestock
                    self.assertEqual(beasts.unplaced, [])
                    homes = {k: next(u.pos for u in w.units.values() if u.owner == k and u.kind == "town_center")
                             for k in w.players}
                    rows, shares = beasts.referee(w), {k: Counter() for k in homes}
                    cells = [(int(r[4][0]), int(r[4][1])) for _, r in rows]
                    self.assertEqual(len(cells), len(set(cells)))
                    for (_, (_, species, behavior, _, pos, *_)), (x, y) in zip(rows, cells):
                        self.assertEqual(w.grid.rows[y][x], ".")
                        nearest = min(homes, key=lambda k: dist(homes[k], pos))
                        shares[nearest][species] += 1
                        self.assertIn((x, y), self.reached(w, nearest))
                        if behavior == "predator":
                            self.assertGreater(min(dist(h, pos) for h in homes.values()), 14)
                    self.assertEqual(len({tuple(sorted(s.items())) for s in shares.values()}), 1, shares)
                    behaviors = {r[2] for _, r in rows}
                    self.assertEqual(behaviors, {"open": {"herd", "prey", "defensive", "predator"},
                                                 "coast": {"herd", "prey", "defensive"},
                                                 "islands": {"herd", "prey"}}[terrain])
                    audit(w)

    def reached(self, w, owner):
        u = next(u for u in w.units.values() if u.owner == owner and u.kind == "villager")
        seen, todo = {(int(u.x), int(u.y))}, [(int(u.x), int(u.y))]
        while todo:
            x, y = todo.pop()
            for dx, dy in CARDINAL:
                cell = x+dx, y+dy
                if cell not in seen and w.grid.open(*cell, "land"):
                    seen.add(cell)
                    todo.append(cell)
        return seen

    def test_same_seed_repeats_and_reverse_is_the_exact_mirror(self):
        for terrain in ("open", "coast", "islands"):
            cfg = Match(terrain=terrain)
            w, again, flip = (setup(cfg, seed=5, rules=RULES, book=BOOK, reverse=r)[0] for r in (False, False, True))
            self.assertEqual(w.checksum(), again.checksum())
            here, there = (x.livestock.referee(x) for x in (w, flip))
            self.assertTrue(here)
            self.assertEqual([(k, r[1], (w.grid.width-r[4][0], r[4][1]), r[7]) for k, r in here],
                             [(k, r[1], r[4], r[7]) for k, r in there])
            other = setup(cfg, seed=6, rules=RULES, book=BOOK)[0]
            self.assertNotEqual([r[4] for _, r in here], [r[4] for _, r in other.livestock.referee(other)])

    def test_a_group_without_room_is_recorded_and_left_out_for_everyone(self):
        book = deepcopy(BOOK)
        book["wildlife"]["groups"] = [dict(species="deer", count=2, distance=[200, 210])]
        w, _ = setup(Match(), seed=1, rules=RULES, book=book)
        self.assertEqual(w.livestock.unplaced, ["deer:0"])
        self.assertEqual(w.livestock.referee(w), [])


class Behavior(TestCase):
    def test_deer_is_killed_then_flees_no_more_and_food_is_collected_once(self):
        w = world()
        self.addCleanup(audit, w)
        worker = w.spawn(1, "villager", (10.5, 10.5))
        w.spawn(1, "town_center", (6, 10))
        deer = w.livestock.add(w, "deer", (15.5, 10.5))
        w.step()
        w.step({1: [Order(worker, "gather", -1)]})
        acts, first = [], None
        for _ in range(400):
            w.step()
            a = w.livestock.animals[deer]
            acts.append(a.act)
            if a.live:
                self.assertEqual((w.nodes[deer].amount, w.units[worker].cargo), (150, 0))
            elif first is None:
                first = w.tick
        self.assertIn("flee", acts)
        self.assertGreater(w.nodes[deer].pos[0], 17)       # it ran away from the hunter
        self.assertEqual(w.counts["wildlife_killed"], 1)
        entry = w.harvest._nodes[deer]
        self.assertGreater(w.players[1].totals["delivered"][0], 0)
        self.assertEqual(entry.collected + entry.decayed + w.nodes[deer].amount, 150)
        self.assertEqual(entry.collected, w.players[1].totals["collected"][0])

    def test_boar_fights_back_can_be_lured_and_can_kill(self):
        w = world()
        self.addCleanup(audit, w)
        worker = w.spawn(1, "villager", (10.5, 10.5))
        boar = w.livestock.add(w, "boar", (13.5, 10.5))
        steps(w, 8)
        self.assertEqual((w.nodes[boar].pos, w.units[worker].hp), ((13.5, 10.5), 25))   # left alone
        w.step({1: [Order(worker, "gather", -1)]})
        self.assertEqual(w.counts["hunt_strike"], 1)
        w.step({1: [Order(worker, "move", point=(4.5, 10.5))]})
        steps(w, 12)
        self.assertEqual(w.livestock.animals[boar].act, "chase")
        self.assertLess(w.nodes[boar].pos[0], 12.5)
        while worker in w.units:
            w.step()
            self.assertLess(w.tick, 400)
        death = next(e for e in w.events if e["event"] == "death")
        self.assertEqual((death["reason"], w.losses[1, "villager"]), ("wildlife", 1))
        steps(w, 80)
        self.assertEqual((w.nodes[boar].pos, w.livestock.animals[boar].act), ((13.5, 10.5), "idle"))
        self.assertEqual(w.nodes[boar].amount, 300)

    def test_a_group_of_hunters_kills_the_boar(self):
        w = world()
        self.addCleanup(audit, w)
        workers = [w.spawn(1, "villager", (9.5, 7.5+i)) for i in range(6)]
        boar = w.livestock.add(w, "boar", (13.5, 10.5))
        w.step()
        w.step({1: [Order(u, "gather", -1) for u in workers]})
        steps(w, 60)
        self.assertFalse(w.livestock.animals[boar].live)
        self.assertGreater(sum(u.cargo for u in w.units.values()), 0)

    def test_wolf_attacks_on_sight_within_its_leash_and_soldiers_defend(self):
        w = world()
        self.addCleanup(audit, w)
        far = w.spawn(1, "villager", (30.5, 10.5))
        w.livestock.add(w, "wolf", (13.5, 10.5))
        steps(w, 20)
        self.assertEqual(w.livestock.predators[1].act, "idle")
        near = w.spawn(2, "villager", (10.5, 10.5))
        steps(w, 60)
        self.assertGreater(w.counts["damage"], 0)
        self.assertEqual(w.units[far].hp, 25)
        self.assertLess(w.units[near].hp if near in w.units else 0, 25)
        w.spawn(2, "knight", (14.5, 11.5))
        steps(w, 60)
        self.assertEqual(w.livestock.predators, {})
        self.assertEqual(w.counts["wildlife_killed"], 1)
        self.assertFalse(any(n.amount for n in w.nodes.values()))       # a wolf is no food

    def test_herd_is_owned_moved_and_prepared_like_livestock(self):
        w = world()
        self.addCleanup(audit, w)
        worker = w.spawn(1, "villager", (10.5, 10.5))
        sheep = w.livestock.add(w, "sheep", (12.5, 10.5))
        w.livestock.add(w, "deer", (13.5, 13.5))
        w.step()
        view = w.observe(1)
        self.assertEqual(view.livestock, ((-1, 1, True, None),))        # the deer cannot be owned
        self.assertEqual(w.issue({1: [Order(-2, "move", point=(9, 9))]})[0][2], "unavailable")
        w.step({1: [Order(-1, "move", point=(8.5, 10.5))]})
        steps(w, 8)
        self.assertLess(w.nodes[sheep].pos[0], 12)
        w.step({1: [Order(worker, "gather", -1)]})
        steps(w, 60)
        self.assertEqual(w.livestock.animals[sheep].act, "carcass")
        self.assertGreater(w.units[worker].cargo, 0)

    def test_foundation_over_a_wolf_and_rough_ground_keep_animals_on_open_land(self):
        w = World(Grid(["." * 24]*6 + ["~" * 10 + "." + "~" * 13] + ["." * 24]*8), [Slot(1), Slot(2)], hz=4,
                  systems=deepcopy(SYSTEMS))
        self.addCleanup(audit, w)
        w.livestock.add(w, "wolf", (10.5, 3.5))
        w.spawn(1, "house", (11, 4))
        w.spawn(1, "villager", (10.5, 7.5))
        for _ in range(80):
            w.step()
            for a in w.livestock.predators.values():
                self.assertTrue(w.grid.allows(a.pos, "land"))
        self.assertGreater(w.livestock.tally["wolf/bites"], 0)          # it used the one crossing


class Sight(TestCase):
    def scene(self):
        w = world()
        w.spawn(1, "villager", (6.5, 6.5))
        w.spawn(2, "villager", (40.5, 6.5))
        for name, x in (("sheep", 9.5), ("deer", 8.5), ("wolf", 38.5), ("boar", 24.5)):
            w.livestock.add(w, name, (x, 8.5))
        w.livestock.predators[1].rest = 10**6       # stay in place
        return w

    def test_each_seat_sees_only_animals_in_its_own_sight(self):
        w = self.scene()
        self.assertEqual(type(w.observe(1)), WILDLIFE_VIEWS[LivestockView])
        self.assertEqual({r[1] for r in w.observe(1).wildlife}, {"sheep", "deer"})
        self.assertEqual({(r[0], r[1]) for r in w.observe(2).wildlife}, {(0, "wolf")})
        pictures = {k: frame(w, k)["views"][str(k)] for k in (1, 2)}
        self.assertEqual({a["species"] for a in pictures[1]["wildlife"]}, {"sheep", "deer"})
        self.assertEqual({a["species"] for a in pictures[2]["wildlife"]}, {"wolf"})
        self.assertNotIn("boar", json.dumps(pictures))
        everything = frame(w)["views"]["ref"]
        self.assertEqual({a["species"] for a in everything["wildlife"]}, {"sheep", "deer", "boar", "wolf"})
        self.assertEqual({n["species"] for n in everything["nodes"]}, {"sheep", "deer", "boar"})

    def test_an_animal_that_walks_into_fog_is_only_remembered(self):
        w = self.scene()
        w.observe(1)
        deer = next(k for k, a in w.livestock.animals.items() if a.species == "deer")
        w.nodes[deer].pos = (30.5, 20.5)
        w._dirty = True
        view = w.observe(1)
        self.assertEqual([r[1] for r in view.wildlife], ["sheep"])
        self.assertNotIn((30.5, 20.5), [r[2] for r in view.resources])

    def test_public_scripts_tell_deer_and_boar_from_herds(self):
        grid = Grid.plain(42, 24)
        w = World(grid, [Slot(1), Slot(2)], hz=2, systems=deepcopy(SYSTEMS))
        w.spawn(1, "town_center", (5, 7))
        w.spawn(1, "villager", (8.5, 8.5))
        w.spawn(2, "town_center", (34, 12))
        for name, x in (("sheep", 9.5), ("deer", 10.5), ("javelina", 11.5)):
            w.livestock.add(w, name, (x, 9.5))
        w.step()
        ai = HostController(script("""
          (defrule (true) => (up-full-reset-search) (up-find-resource c: class-prey-animal c: 5)
            (up-get-search-state 51) (up-full-reset-search) (up-find-resource c: class-boar c: 5)
            (up-get-search-state 61) (up-get-fact unit-type-count sheep 71))"""),
                            Seat(1, grid.rows, {1: (5, 7), 2: (34, 12)}), rules=w.rules)
        ai(w.observe(1))
        self.assertEqual((ai.goals[53], ai.goals[63], ai.goals[71]), (1, 1, 1))


class Records(TestCase):
    def test_snapshot_fork_and_session_replay_agree(self):
        game = Session.match(Match(limit_s=120), seed=17, rules=RULES, book=BOOK, manual=(1, 2))
        view = game.observe(1)
        deer = [r[0] for r in view.wildlife if r[2] == "herd"][0]
        hunters = [u.id for u in view.own if u.kind == "villager"]
        game.step({1: [Order(u, "gather", deer) for u in hunters], 2: []})
        for _ in range(12):
            game.step({1: [], 2: []})
        loaded = Session.loads(game.dumps())
        self.assertEqual(loaded.checksum, game.checksum)
        for side in (game, loaded):
            side.step({1: [], 2: []})
        self.assertEqual(loaded.checksum, game.checksum)
        self.assertEqual(loaded.observe(1), game.observe(1))

    def test_fork_in_the_middle_of_a_fight_is_independent(self):
        w = world()
        workers = [w.spawn(1, "villager", (9.5, 8.5+i)) for i in range(3)]
        w.livestock.add(w, "boar", (13.5, 10.5))
        w.livestock.add(w, "wolf", (17.5, 10.5))
        w.step()
        w.step({1: [Order(u, "gather", -1) for u in workers]})
        steps(w, 10)
        twin, idle = w.fork(), w.checksum()
        steps(twin, 30)
        self.assertEqual(w.checksum(), idle)
        steps(w, 30)
        self.assertEqual(w.checksum(), twin.checksum())
        w.livestock.clocks[workers[0]] = 10**6
        self.assertNotEqual(w.checksum(), twin.checksum())

    def test_builtin_players_hunt_in_a_regular_match_and_every_ledger_closes(self):
        w, control = setup(Match(limit_s=560), seed=3, rules=RULES, book=BOOK, trace=True)
        from sim.run import run
        result = run(w, control, interval=3)            # audits the world at its end
        rows = result["systems"]["wildlife"]
        self.assertEqual(rows["provenance"]["kind"], "illustrative")
        herd = next(r for r in rows["species"].values() if r["behavior"] == "herd")
        self.assertGreater(herd["food_collected"], 0)
        self.assertGreater(sum(r.get("killed", 0) for r in rows["species"].values()), 0)
        for name, row in rows["species"].items():
            if "food_left" in row:
                supply = w.livestock.species[name].food * row["placed"]
                self.assertEqual(row["food_left"] + row["food_collected"] + row["food_decayed"], supply)
        self.assertEqual(summarize(w)["reconciliation"]["errors"], [])

    def test_hunting_is_shown_as_work_of_the_own_unit(self):
        w = world()
        worker = w.spawn(1, "villager", (10.5, 10.5))
        w.livestock.add(w, "boar", (13.5, 10.5))
        w.step()
        w.issue({1: [Order(worker, "gather", -1)]})
        tracks = {}
        with witness(w, tracks):
            w.step()
        self.assertEqual((tracks[worker]["act"], tracks[worker]["on"], tracks[worker]["face"]), ("hunt", "food", 0))


class Profiles(TestCase):
    def test_unknown_values_are_named_and_never_filled_in(self):
        profile = wildlife.load()
        profile["species"]["boar"]["hp"] = profile["species"]["wolf"]["attack"] = None
        del profile["species"]["deer"]["speed"]
        with self.assertRaises(wildlife.UnknownParameter) as caught:
            wildlife.opening(BASE, profile)
        for name in ("boar.hp", "wolf.attack", "deer.speed"):
            self.assertIn(name, str(caught.exception))
        profile = wildlife.load()
        profile["sources"]["deer"] = "missing"
        with self.assertRaisesRegex(wildlife.UnknownParameter, "deer"):
            wildlife.opening(BASE, profile)

    def test_values_of_a_converted_opening_are_used_for_herds(self):
        profile, book = wildlife.load(), deepcopy(BASE)
        profile["species"]["sheep"].update(speed=None, capture_radius=None)
        book["systems"]["livestock"] = dict(speed=.55, capture_radius=3.5)
        new = wildlife.opening(book, profile)
        self.assertNotIn("livestock", new["systems"])
        sheep = wildlife.parse(new["systems"]["wildlife"])[0]["sheep"]
        self.assertEqual((sheep.speed, sheep.capture_radius), (.55, 3.5))
        herd = new["systems"]["harvest"]["sources"]
        self.assertEqual(herd["sheep"], herd["herd"])       # gathering rates stay those of the opening

    def test_malformed_profiles(self):
        def change(path, value):
            doc = wildlife.load()
            *head, last = path
            node = doc
            for key in head:
                node = node[key]
            node[last] = value
            return doc
        for path, value in ((("schema",), "x"), (("species", "deer", "behavior"), "pet"), (("hunters",), {}),
                            (("species", "deer", "color"), 1), (("species", "goat"), {"as": "turkey"}),
                            (("species", "boar", "leash"), 2), (("provenance",), {"kind": "official"}),
                            (("provenance",), {"kind": "converted"}), (("species", "wolf", "hp"), 0),
                            (("groups", 0, "species"), "cow"), (("groups", 0, "distance"), [5, 4])):
            with self.subTest(path=path), self.assertRaises(ValueError):
                setup(Match(), rules=RULES, book=wildlife.opening(BASE, change(path, value)))
        with self.assertRaises(ValueError):
            wildlife.opening(openings())        # no harvest system to keep the food ledger
        with self.assertRaises(ValueError):
            wildlife.opening(BOOK)

    def test_old_openings_and_worlds_keep_their_fingerprints(self):
        # Recorded on main at 76dbf96, before this module existed.
        self.assertEqual(digest(openings()), FROZEN["openings"])
        self.assertEqual(digest(BASE), FROZEN["combined"])
        before = deepcopy(BASE)
        wildlife.opening(BASE)
        self.assertEqual(BASE, before)
        self.assertNotEqual(digest(BOOK), digest(BASE))
        for name, options in (("plain", dict()), ("systems", dict(rules=RULES, book=BASE)),
                              ("herd", dict(book=herd_book()))):
            w, control = setup(Match(limit_s=60), seed=11, **options)
            from sim.run import run
            run(w, control, interval=3)
            self.assertEqual(w.checksum(), FROZEN[name], name)

    def test_command_line_and_verified_conversion(self):
        args = parser().parse_args(["match", "--rules", str(SIM / "standard.json"), "--openings",
                                    str(SIM / "combined.json"), "--seconds", "6", "--wildlife"])
        result = execute(args)
        self.assertEqual(result["openings"], digest(BOOK))
        self.assertEqual(result["checksum"] if "checksum" in result else None, None)
        self.assertEqual(play(Match(limit_s=6), rules=RULES, book=BOOK), result)
        with standin.pinned(), TemporaryDirectory() as folder:
            standin.write(folder)
            pair = converted.load("match", Path(folder))
            self.assertEqual(digest(converted.wildlife_opening(pair)), digest(BOOK))
            path = pair.rules_path.with_name("wildlife.json")
            local = wildlife.load()
            path.write_text(json.dumps(local), encoding="utf8")
            with self.assertRaisesRegex(ValueError, "规则指纹"):
                converted.wildlife_opening(pair)
            local["provenance"] = dict(kind="converted", rules_sha256=RULES.fingerprint, build="stand-in")
            path.write_text(json.dumps(local), encoding="utf8")
            book = converted.wildlife_opening(pair)
            self.assertEqual(book["systems"]["wildlife"]["provenance"]["kind"], "converted")


def herd_book():
    book = openings()
    book["systems"] = {"harvest": {}, "livestock": {"speed": 1, "capture_radius": 4}}
    book["site_sources"] = ["herd"] + [None]*(len(book["sites"])-1)
    return book


FROZEN = json.loads((SIM / "tests" / "wildlife_frozen.json").read_text(encoding="utf8"))
