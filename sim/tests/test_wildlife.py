"""Separate animals: placement, behavior, food ledger, privacy, records and frozen old profiles."""
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from math import dist
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase

from sim import Grid, Order, Slot, World, batch, converted, preflight, scenario, wildlife
from sim.__main__ import execute, parser
from sim.accounting import summarize
from sim.economy import audit
from sim.harvest import default_config as harvest_defaults
from sim.map import CARDINAL
from sim.match import Match, openings, play, setup
from sim.model import LivestockView, WILDLIFE_VIEWS
from sim.per import Seat, host_snapshot
from sim.per.host_catalog import Catalog
from sim.per.host_controller import HostController
from sim.per.host_match import Package, ScriptMatch
from sim.per.sources import MappingSource
from sim.rules import Rules, digest
from sim.session import ReplayError, Session
from sim.session.__main__ import main as session_cli
from sim.session.codec import decode as session_decode, document as session_document, Limits
from sim.studio.activity import witness
from sim.tests import studio_standin as standin
from sim.tests.test_host_vm import script
from sim.tests.test_native_profiles import _mock_native_runtime
from sim.viewer import frame
from sim.viewer.__main__ import generate as viewer_generate, parser as viewer_parser

SIM = Path(__file__).resolve().parents[1]
RULES = Rules.load(SIM / "standard.json")
REF_RULES = Rules.load(SIM / "reference.json")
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
            root = Path(folder)
            standin.write(root)
            pair = converted.load("match", root)
            self.assertEqual(digest(converted.wildlife_opening(pair)), digest(BOOK))
            # Unpinned candidate release outside live-v1 is NEVER silently enabled.
            rel_dir, pin = standin.write_wildlife_release(root)
            self.assertEqual(digest(converted.wildlife_opening(pair)), digest(BOOK))
            with self.assertRaisesRegex(ValueError, "未核验|已核验"):
                converted.wildlife_opening(pair, source=rel_dir, mode="converted")
            # Loose live-v1/wildlife.json overwrite is rejected rather than silently accepted.
            stray = pair.rules_path.with_name("wildlife.json")
            stray.write_text(json.dumps(wildlife.load()), encoding="utf8")
            with self.assertRaisesRegex(ValueError, "live-v1"):
                converted.wildlife_opening(pair)
            # Explicit demonstration mode still works cleanly without touching live-v1.
            self.assertEqual(digest(converted.wildlife_opening(pair, mode="illustrative")), digest(BOOK))
            stray.unlink()
        # With the public stand-in release pinned in-process, verified selection succeeds.
        with TemporaryDirectory() as folder:
            root = Path(folder)
            standin.write(root)
            rel_dir, pin = standin.write_wildlife_release(root)
            with standin.pinned(wildlife_pin=pin):
                pair = converted.load("match", root)
                book = converted.wildlife_opening(pair, mode="converted")
                self.assertEqual(book["systems"]["wildlife"]["provenance"]["kind"], "converted")
                self.assertIn("release", book["systems"]["wildlife"]["provenance"])
                w, _ = setup(Match(limit_s=6), seed=1, rules=pair.rules, book=book)
                card = w.systems.wildlife.card()
                self.assertTrue(card["verified"])
                self.assertFalse(card["calibrated"])
                self.assertFalse(card["training_eligible"])


def herd_book():
    book = openings()
    book["systems"] = {"harvest": {}, "livestock": {"speed": 1, "capture_radius": 4}}
    book["site_sources"] = ["herd"] + [None]*(len(book["sites"])-1)
    return book


def converted_profile(sha, **extra):
    doc = wildlife.load()
    doc["provenance"] = dict(kind="converted", rules_sha256=sha, build="test")
    doc.update(extra)
    return doc


def preexisting_book(species="boar", food=300, *, jitter=0, groups=(), site_group=None,
                     replaces=None, prep_seconds=0, offset=(-3.5, 2.5)):
    book = deepcopy(BASE)
    book["site_variation"] = jitter
    hcfg = harvest_defaults()
    base_src = "herd" if species == "sheep" else "hunt"
    hcfg["sources"][species] = deepcopy(hcfg["sources"][base_src])
    if species in ("deer", "boar"):
        hcfg["sources"][species]["prep_seconds"] = prep_seconds
    book["systems"]["harvest"] = {**hcfg, **book["systems"]["harvest"]}
    book["sites"].append(["food", offset[0], offset[1], food])
    book["site_sources"].append(species)
    if site_group is not None:
        book["site_groups"] = [None] * (len(book["sites"]) - 1) + [site_group]
    profile = wildlife.load()
    profile["groups"] = list(groups)
    if replaces is not None:
        profile["replaces"] = list(replaces)
    return wildlife.opening(book, profile)


class RuleBinding(TestCase):
    def _scenario(self, config):
        return {
            "schema": "sim.scenario.v1",
            "map": {"width": 24, "height": 18},
            "slots": [{"id": 1}, {"id": 2}],
            "hz": 2,
            "limit_s": 10,
            "units": [
                {"label": "v1", "owner": 1, "kind": "villager", "pos": [8.5, 8.5]},
                {"label": "v2", "owner": 2, "kind": "villager", "pos": [15.5, 8.5]},
            ],
            "nodes": [{"label": "b1", "kind": "food", "pos": [11.5, 8.5], "amount": 300, "source": "boar"}],
            "systems": {"harvest": deepcopy(BOOK["systems"]["harvest"]), "wildlife": deepcopy(config)},
        }

    def test_converted_sha_unknown_fields_and_illustrative_across_direct_apis(self):
        good = converted_profile(RULES.fingerprint)
        book_good = wildlife.opening(BASE, good, rules=RULES)
        res = play(Match(limit_s=2), seed=1, rules=RULES, book=book_good)
        self.assertEqual(res["systems"]["wildlife"]["provenance"]["kind"], "converted")
        self.assertEqual(res["systems"]["wildlife"]["provenance"]["rules_sha256"], RULES.fingerprint)

        # Direct World and scenario.reset accept matching SHA and valid illustrative.
        for cfg, expected_kind in (
            (book_good["systems"]["wildlife"], "converted"),
            (BOOK["systems"]["wildlife"], "illustrative"),
        ):
            w = World(Grid.plain(24, 18), [Slot(1), Slot(2)], rules=RULES, hz=2,
                      systems={"harvest": deepcopy(BOOK["systems"]["harvest"]), "wildlife": deepcopy(cfg)})
            self.assertEqual(w.systems.wildlife.provenance["kind"], expected_kind)
            ws = scenario.reset(self._scenario(cfg), rules=RULES)
            self.assertEqual(ws.systems.wildlife.provenance["kind"], expected_kind)
            audit(ws)

        # Empty, missing, malformed SHA, illustrative+SHA, and unknown fields fail immediately.
        immediate_bad = [
            converted_profile(""),
            converted_profile("0" * 63),
            converted_profile("0" * 65),
            converted_profile("A" * 64),
            converted_profile("z" * 64),
            converted_profile(123),
            dict(wildlife.load(), provenance={"kind": "converted"}),
            dict(wildlife.load(), provenance={"kind": "illustrative", "rules_sha256": RULES.fingerprint}),
            dict(wildlife.load(), provenance={"kind": "illustrative", "extra": 1}),
            converted_profile(RULES.fingerprint, unknown_top=1),
            dict(converted_profile(RULES.fingerprint), provenance={
                "kind": "converted", "rules_sha256": RULES.fingerprint, "extra": "x"
            }),
        ]
        for idx, prof in enumerate(immediate_bad):
            with self.subTest(immediate=idx):
                with self.assertRaises(ValueError):
                    wildlife.opening(BASE, prof)
                with self.assertRaises(ValueError):
                    wildlife.opening(BASE, prof, rules=RULES)
                cfg = {k: v for k, v in prof.items() if k not in ("sources", "replaces", "groups")}
                with self.assertRaises(ValueError):
                    World(Grid.plain(24, 18), [Slot(1), Slot(2)], rules=RULES, hz=2,
                          systems={"harvest": deepcopy(BOOK["systems"]["harvest"]), "wildlife": cfg})

        # Syntactically valid but mismatched SHA (64 zeros, or SHA of another ruleset).
        for bad_sha in ("0" * 64, REF_RULES.fingerprint):
            with self.subTest(bad_sha=bad_sha):
                prof = converted_profile(bad_sha)
                with self.assertRaisesRegex(ValueError, "规则指纹"):
                    wildlife.opening(BASE, prof, rules=RULES)
                book_unbound = wildlife.opening(BASE, prof)
                with self.assertRaisesRegex(ValueError, "规则指纹"):
                    setup(Match(limit_s=2), seed=1, rules=RULES, book=book_unbound)
                with self.assertRaisesRegex(ValueError, "规则指纹"):
                    play(Match(limit_s=2), seed=1, rules=RULES, book=book_unbound)
                with self.assertRaisesRegex(ValueError, "规则指纹"):
                    World(Grid.plain(24, 18), [Slot(1), Slot(2)], rules=RULES, hz=2,
                          systems={"harvest": deepcopy(book_unbound["systems"]["harvest"]),
                                   "wildlife": deepcopy(book_unbound["systems"]["wildlife"])})
                with self.assertRaisesRegex(ValueError, "规则指纹"):
                    scenario.reset(self._scenario(book_unbound["systems"]["wildlife"]), rules=RULES)

        # Cross-version check in the opposite direction: standard.json SHA rejected when default reference rules are used.
        ref_book_base = openings()
        ref_book_base["systems"] = {"harvest": {}}
        book_std = wildlife.opening(ref_book_base, converted_profile(RULES.fingerprint))
        with self.assertRaisesRegex(ValueError, "规则指纹"):
            setup(Match(limit_s=2), seed=1, book=book_std)

        # Duplicate keys in a wildlife JSON file are rejected.
        with TemporaryDirectory() as tmp:
            dup = Path(tmp) / "dup.json"
            dup.write_text('{"schema":"sim.wildlife.v1","schema":"sim.wildlife.v1"}', encoding="utf8")
            with self.assertRaises(ValueError):
                wildlife.load(dup)

    def test_headless_cli_enforces_rule_binding_for_all_cases(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)

            def write(name, doc):
                p = root / name
                p.write_text(json.dumps(doc), encoding="utf8")
                return p

            good_std = write("good_std.json", converted_profile(RULES.fingerprint))
            zero_sha = write("zero_sha.json", converted_profile("0" * 64))
            empty_sha = write("empty_sha.json", converted_profile(""))
            wrong_ref = write("wrong_ref.json", converted_profile(REF_RULES.fingerprint))
            unknown_f = write("unknown.json", converted_profile(RULES.fingerprint, bogus=True))
            illus_ok = write("illus_ok.json", wildlife.load())
            illus_spoof = write("illus_spoof.json", dict(
                wildlife.load(), provenance={"kind": "illustrative", "rules_sha256": RULES.fingerprint}
            ))
            ref_openings = openings()
            ref_openings["systems"] = {"harvest": {}}
            ref_book_path = write("ref_book.json", ref_openings)
            bad_sys_path = write("bad_systems.json", {
                "harvest": deepcopy(BOOK["systems"]["harvest"]),
                "wildlife": deepcopy(wildlife.opening(BASE, converted_profile("0" * 64))["systems"]["wildlife"]),
            })

            def cli(*argv):
                return subprocess.run(
                    [sys.executable, "-E", "-S", "-B", "-X", "utf8", "-m", "sim", *argv],
                    capture_output=True, text=True, encoding="utf-8", check=False,
                )

            # Positive cases: matching SHA, explicit illustrative profile, bundled --wildlife.
            for label, extra, expected_kind in (
                ("converted_ok", ["--rules", str(SIM / "standard.json"), "--openings", str(SIM / "combined.json"),
                                  "--wildlife", str(good_std)], "converted"),
                ("illustrative_file", ["--rules", str(SIM / "standard.json"), "--openings", str(SIM / "combined.json"),
                                       "--wildlife", str(illus_ok)], "illustrative"),
                ("illustrative_bundled", ["--rules", str(SIM / "standard.json"), "--openings", str(SIM / "combined.json"),
                                          "--wildlife"], "illustrative"),
            ):
                with self.subTest(ok=label):
                    proc = cli("match", *extra, "--seconds", "2", "--seed", "1", "--stdout-only")
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    out = json.loads(proc.stdout)
                    self.assertEqual(out["systems"]["wildlife"]["provenance"]["kind"], expected_kind)

            # Negative cases: 64 zeros, empty SHA, cross-version SHA (both directions), unknown field, illustrative+SHA, --systems.
            for label, extra in (
                ("zero_sha", ["--rules", str(SIM / "standard.json"), "--openings", str(SIM / "combined.json"),
                              "--wildlife", str(zero_sha)]),
                ("empty_sha", ["--rules", str(SIM / "standard.json"), "--openings", str(SIM / "combined.json"),
                               "--wildlife", str(empty_sha)]),
                ("ref_sha_on_standard", ["--rules", str(SIM / "standard.json"), "--openings", str(SIM / "combined.json"),
                                         "--wildlife", str(wrong_ref)]),
                ("std_sha_on_default_ref", ["--openings", str(ref_book_path), "--wildlife", str(good_std)]),
                ("unknown_field", ["--rules", str(SIM / "standard.json"), "--openings", str(SIM / "combined.json"),
                                   "--wildlife", str(unknown_f)]),
                ("illus_with_sha", ["--rules", str(SIM / "standard.json"), "--openings", str(SIM / "combined.json"),
                                    "--wildlife", str(illus_spoof)]),
                ("bad_systems_file", ["--rules", str(SIM / "standard.json"), "--openings", str(SIM / "openings.json"),
                                      "--systems", str(bad_sys_path)]),
            ):
                with self.subTest(rejected=label):
                    proc = cli("match", *extra, "--seconds", "2", "--seed", "1", "--stdout-only")
                    self.assertNotEqual(proc.returncode, 0, proc.stdout)
                    self.assertTrue(proc.stderr.strip())

    def test_batch_preflight_and_session_enforce_rule_binding(self):
        good_book = wildlife.opening(BASE, converted_profile(RULES.fingerprint), rules=RULES)
        zero_book = wildlife.opening(BASE, converted_profile("0" * 64))
        cross_book = wildlife.opening(BASE, converted_profile(REF_RULES.fingerprint))
        empty_book = deepcopy(good_book)
        empty_book["systems"]["wildlife"]["provenance"]["rules_sha256"] = ""
        unknown_book = deepcopy(good_book)
        unknown_book["systems"]["wildlife"]["provenance"]["extra"] = "bad"
        spoof_book = deepcopy(BOOK)
        spoof_book["systems"]["wildlife"]["provenance"]["rules_sha256"] = RULES.fingerprint

        cfg = dict(limit_s=2, hz=2, interval=1)
        jobs = [
            dict(id="good", mode="match", seed=1, config=cfg, book=good_book),
            dict(id="illus", mode="match", seed=1, config=cfg, book=BOOK),
            dict(id="zero", mode="match", seed=1, config=cfg, book=zero_book),
            dict(id="cross", mode="match", seed=1, config=cfg, book=cross_book),
            dict(id="empty", mode="match", seed=1, config=cfg, book=empty_book),
            dict(id="unknown", mode="match", seed=1, config=cfg, book=unknown_book),
            dict(id="spoof", mode="match", seed=1, config=cfg, book=spoof_book),
            dict(id="scn_zero", mode="scenario", seed=1, config=self._scenario(zero_book["systems"]["wildlife"])),
        ]
        res = batch.run_batch(jobs, rules=RULES)
        rows = {r["id"]: r for r in res["rows"]}
        self.assertEqual(rows["good"]["status"], "ok")
        self.assertEqual(rows["good"]["result"]["systems"]["wildlife"]["provenance"]["kind"], "converted")
        self.assertEqual(rows["illus"]["status"], "ok")
        self.assertEqual(rows["illus"]["result"]["systems"]["wildlife"]["provenance"]["kind"], "illustrative")
        for bad_id in ("zero", "cross", "empty", "unknown", "spoof", "scn_zero"):
            self.assertEqual(rows[bad_id]["status"], "unsupported", rows[bad_id])

        # Preflight validates wildlife rule binding statically and in startup checks.
        self.assertTrue(preflight.preflight(RULES, good_book)["ok"])
        self.assertTrue(preflight.preflight(RULES, BOOK)["ok"])
        for bad_book in (zero_book, cross_book, empty_book, unknown_book, spoof_book):
            rep = preflight.preflight(RULES, bad_book)
            self.assertFalse(rep["ok"])
            self.assertTrue(rep["errors"])

        # Session create, save, load, fork, and tampered re-signed archives.
        game = Session.match(Match(limit_s=12), seed=5, rules=RULES, book=good_book, manual=(1, 2))
        game.step({1: [], 2: []})
        blob = game.dumps()
        reloaded = Session.loads(blob)
        self.assertEqual(reloaded.checksum, game.checksum)
        forked = reloaded.fork()
        game.step({1: [], 2: []})
        forked.step({1: [], 2: []})
        self.assertEqual(forked.checksum, game.checksum)

        for bad_book in (zero_book, cross_book, empty_book, unknown_book, spoof_book):
            with self.assertRaises(ValueError):
                Session.match(Match(limit_s=12), seed=5, rules=RULES, book=bad_book)

        # Re-sign a tampered archive where rules_sha256 is altered to 64 zeros or rules are swapped.
        limits = Limits()
        envelope = session_decode(blob, limits)
        tampered_sha = deepcopy(envelope["payload"])
        tampered_sha["start"]["book"]["systems"]["wildlife"]["provenance"]["rules_sha256"] = "0" * 64
        with self.assertRaises(ReplayError):
            Session.loads(session_document(tampered_sha, limits))

        tampered_rules = deepcopy(envelope["payload"])
        tampered_rules["start"]["rules"] = REF_RULES.export()
        with self.assertRaises(ReplayError):
            Session.loads(session_document(tampered_rules, limits))

        # Old archive without wildlife continues to save, load, and fork cleanly.
        legacy = Session.match(Match(limit_s=12), seed=5, rules=RULES, book=BASE, manual=(1, 2))
        legacy.step({1: [], 2: []})
        legacy_loaded = Session.loads(legacy.dumps())
        self.assertEqual(legacy_loaded.checksum, legacy.checksum)

        # Viewer, Session CLI, and PER host_snapshot all enforce wildlife rule binding.
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            good_path = root / "good_book.json"
            bad_path = root / "bad_book.json"
            good_path.write_text(json.dumps(good_book), encoding="utf8")
            bad_path.write_text(json.dumps(zero_book), encoding="utf8")

            v_ok = viewer_generate(viewer_parser().parse_args([
                "match", "--rules", str(SIM / "standard.json"), "--openings", str(good_path),
                "--seconds", "2", "--seed", "1",
            ]))
            self.assertTrue(v_ok["frames"])
            with self.assertRaisesRegex(ValueError, "规则指纹"):
                viewer_generate(viewer_parser().parse_args([
                    "match", "--rules", str(SIM / "standard.json"), "--openings", str(bad_path),
                    "--seconds", "2", "--seed", "1",
                ]))

            out_ok = root / "ok.session.json"
            out_bad = root / "bad.session.json"
            with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                session_cli(["new", "match", str(out_ok), "--rules", str(SIM / "standard.json"),
                             "--book", str(good_path), "--seed", "1"])
            self.assertTrue(out_ok.is_file())
            with redirect_stdout(StringIO()), redirect_stderr(StringIO()), self.assertRaises(SystemExit) as ctx:
                session_cli(["new", "match", str(out_bad), "--rules", str(SIM / "standard.json"),
                             "--book", str(bad_path), "--seed", "1"])
            self.assertEqual(ctx.exception.code, 2)
            self.assertFalse(out_bad.exists())

        pkg = Package(MappingSource({"ai.per": b"(defrule (true) => (do-nothing))"}), "ai.per")
        cat = Catalog(RULES)
        sm = ScriptMatch(Match(limit_s=20), {1: pkg, 2: pkg}, catalog=cat, book=good_book, seed=3)
        sm.step()
        sm.step()
        snap = host_snapshot.dumps(sm)
        template = ScriptMatch(Match(limit_s=20), {1: pkg, 2: pkg}, catalog=cat, book=good_book, seed=3)
        restored = host_snapshot.loads(template, snap)
        sm.step()
        restored.step()
        self.assertEqual(restored._game.checksum, sm._game.checksum)

        tampered_snap = deepcopy(session_decode(snap, limits)["payload"])
        raw_state = json.dumps(tampered_snap["state"]).replace(RULES.fingerprint, "0" * 64)
        tampered_snap["state"] = json.loads(raw_state)
        with self.assertRaises(ReplayError):
            host_snapshot.loads(template, session_document(tampered_snap, limits))


class PreexistingSpecies(TestCase):
    def test_preexisting_boar_site_sources_both_mirrors_hunt_harvest_and_ledger(self):
        for jitter in (0, 0.08):
            book = preexisting_book("boar", 300, jitter=jitter, groups=())
            reports = []
            homes_by_rev = {}
            for rev in (False, True):
                with self.subTest(jitter=jitter, reverse=rev):
                    w, _ = setup(Match(limit_s=120), seed=1, rules=RULES, book=book, reverse=rev, trace=True)
                    audit(w)
                    self.assertEqual(w.livestock.tally["boar/placed"], 2)
                    self.assertEqual(len(w.livestock.animals), 2)
                    for uid, a in w.livestock.animals.items():
                        self.assertEqual((a.species, a.hp, a.keeper, a.home),
                                         ("boar", 60, 0, w.nodes[uid].pos))
                    homes_by_rev[rev] = [(uid, a.home) for uid, a in sorted(w.livestock.animals.items())]
                    v = w.observe(1)
                    workers = [u.id for u in v.own if u.kind == "villager"]
                    boar_handle = next(r[0] for r in v.wildlife if r[1] == "boar")
                    receipts = w.issue({1: [Order(u, "gather", boar_handle) for u in workers]})
                    self.assertTrue(all(not r[2] for r in receipts))
                    for _ in range(120):
                        w.step()
                        audit(w)
                    rep = w.livestock.report(w)["species"]["boar"]
                    self.assertEqual(rep["placed"], 2)
                    self.assertGreater(rep["strikes"], 0)
                    self.assertEqual(rep["killed"], 1)
                    self.assertGreater(rep["food_collected"], 0)
                    self.assertEqual(rep["food_left"] + rep["food_collected"] + rep["food_decayed"], 600)
                    self.assertEqual(summarize(w)["reconciliation"]["errors"], [])
                    reports.append(rep)
            self.assertEqual(reports[0], reports[1])
            width = setup(Match(limit_s=120), seed=1, rules=RULES, book=book)[0].grid.width
            self.assertEqual(
                [(uid, (width - pos[0], pos[1])) for uid, pos in homes_by_rev[False]],
                homes_by_rev[True],
            )

        # Verify Python vs mock-native parity on both mirrors with pre-existing boars.
        book = preexisting_book("boar", 300, jitter=0, groups=())
        with TemporaryDirectory() as tmp:
            fake_lib = Path(tmp) / "mock_native.so"
            fake_lib.write_bytes(b"mock")
            from sim import native as sim_native
            for rev in (False, True):
                def run_short(use_mock):
                    if use_mock:
                        with _mock_native_runtime(), sim_native.use_native(fake_lib):
                            return self._drive_boar(book, rev)
                    return self._drive_boar(book, rev)
                self.assertEqual(run_short(False), run_short(True))

    @staticmethod
    def _drive_boar(book, rev):
        w, _ = setup(Match(limit_s=120), seed=1, rules=RULES, book=book, reverse=rev, trace=True)
        v = w.observe(1)
        workers = [u.id for u in v.own if u.kind == "villager"]
        boar_handle = next(r[0] for r in v.wildlife if r[1] == "boar")
        receipts = w.issue({1: [Order(u, "gather", boar_handle) for u in workers]})
        for _ in range(80):
            w.step()
        audit(w)
        return w.checksum(), receipts, w.livestock.report(w), w.observe(1), w.observe(2)

    def test_preexisting_sheep_deer_mixed_groups_direct_resource_and_scenario(self):
        # Pre-existing sheep (herd): initialized with home, placed, captured by nearby seat, movable & harvestable.
        sheep_book = preexisting_book("sheep", 120, jitter=0.08, groups=(), offset=(-2.5, 0.5))
        ws, _ = setup(Match(limit_s=60), seed=2, rules=RULES, book=sheep_book, trace=True)
        audit(ws)
        self.assertEqual(ws.livestock.tally["sheep/placed"], 2)
        self.assertTrue(all(a.home == ws.nodes[uid].pos and a.keeper in (1, 2)
                            for uid, a in ws.livestock.animals.items()))
        v1 = ws.observe(1)
        self.assertTrue(any(row[1] == 1 and row[2] for row in v1.livestock))
        worker = next(u.id for u in v1.own if u.kind == "villager")
        ws.step({1: [Order(worker, "gather", v1.livestock[0][0])]})
        steps(ws, 40)
        audit(ws)
        srep = ws.livestock.report(ws)["species"]["sheep"]
        self.assertGreater(srep["food_collected"], 0)
        self.assertEqual(srep["food_left"] + srep["food_collected"] + srep["food_decayed"], 240)
        self.assertEqual(summarize(ws)["reconciliation"]["errors"], [])

        # Pre-existing deer (prey): initialized with home, placed, flees, killed, harvested.
        deer_book = preexisting_book("deer", 150, jitter=0.08, groups=(), offset=(-3.5, 2.5))
        wd, _ = setup(Match(limit_s=60), seed=2, rules=RULES, book=deer_book, trace=True)
        audit(wd)
        self.assertEqual(wd.livestock.tally["deer/placed"], 2)
        v1d = wd.observe(1)
        workers_d = [u.id for u in v1d.own if u.kind == "villager"]
        deer_h = next(r[0] for r in v1d.wildlife if r[1] == "deer")
        wd.step({1: [Order(u, "gather", deer_h) for u in workers_d]})
        steps(wd, 60)
        audit(wd)
        drep = wd.livestock.report(wd)["species"]["deer"]
        self.assertEqual(drep["killed"], 1)
        self.assertEqual(drep["food_left"] + drep["food_collected"] + drep["food_decayed"], 300)
        self.assertEqual(summarize(wd)["reconciliation"]["errors"], [])

        # Pre-existing boar + additional boar group: no duplicate init or duplicate food nodes.
        mixed_book = preexisting_book(
            "boar", 300, jitter=0,
            groups=[{"species": "boar", "count": 1, "distance": [10, 14], "spread": 0}],
        )
        wm, _ = setup(Match(limit_s=60), seed=4, rules=RULES, book=mixed_book)
        audit(wm)
        self.assertEqual(wm.livestock.tally["boar/placed"], 4)
        self.assertEqual(len(wm.livestock.animals), 4)
        boar_nodes = [uid for uid in wm.nodes if wm.harvest.source(uid) == "boar"]
        self.assertEqual(len(boar_nodes), 4)
        self.assertEqual(wm.livestock.report(wm)["species"]["boar"]["food_left"], 1200)

        # Direct w.resource("food", pos, sp.food, source=sp.kind) produces exact same state as Wildlife.add.
        w_add, w_res = world(), world()
        w_add.livestock.add(w_add, "boar", (13.5, 10.5))
        w_res.resource("food", (13.5, 10.5), 300, source="boar")
        self.assertEqual(w_add.checksum(), w_res.checksum())
        audit(w_res)

        # Scenario nodes with source="boar" initialize home and placed and hunt cleanly.
        scn = {
            "schema": "sim.scenario.v1",
            "map": {"width": 24, "height": 18},
            "slots": [{"id": 1}, {"id": 2}],
            "hz": 4,
            "limit_s": 40,
            "units": [
                {"label": f"v{i}", "owner": 1, "kind": "villager", "pos": [9.5, 7.5 + i]}
                for i in range(4)
            ] + [{"label": "e1", "owner": 2, "kind": "villager", "pos": [20.5, 8.5]}],
            "nodes": [{"label": "boar1", "kind": "food", "pos": [12.5, 9.5], "amount": 300, "source": "boar"}],
            "orders": [{"owner": 1, "actor": f"v{i}", "verb": "gather", "target": "boar1"} for i in range(4)],
            "systems": deepcopy(SYSTEMS),
        }
        wsc = scenario.reset(scn, rules=RULES)
        audit(wsc)
        self.assertEqual(wsc.livestock.tally["boar/placed"], 1)
        steps(wsc, 80)
        audit(wsc)
        self.assertEqual(wsc.livestock.report(wsc)["species"]["boar"]["killed"], 1)
        self.assertEqual(summarize(wsc)["reconciliation"]["errors"], [])

    def test_preexisting_boar_session_save_load_fork_and_ledger(self):
        book = preexisting_book("boar", 300, jitter=0, groups=())
        game = Session.match(Match(limit_s=120), seed=1, rules=RULES, book=book, manual=(1, 2))
        v = game.observe(1)
        workers = [u.id for u in v.own if u.kind == "villager"]
        boar_handle = next(r[0] for r in v.wildlife if r[1] == "boar")
        game.step({1: [Order(u, "gather", boar_handle) for u in workers], 2: []}, ticks=10)
        blob = game.dumps()
        loaded = Session.loads(blob)
        self.assertEqual(loaded.checksum, game.checksum)
        branch = loaded.fork()
        for _ in range(15):
            game.step({1: [], 2: []}, ticks=6)
            loaded.step({1: [], 2: []}, ticks=6)
            branch.step({1: [], 2: []}, ticks=6)
        self.assertEqual(loaded.checksum, game.checksum)
        self.assertEqual(branch.checksum, game.checksum)
        self.assertEqual(branch.observe(1), game.observe(1))
        rep = branch.referee_report()["systems"]["wildlife"]["species"]["boar"]
        self.assertEqual(rep["placed"], 2)
        self.assertEqual(rep["killed"], 1)
        self.assertEqual(rep["food_left"] + rep["food_collected"] + rep["food_decayed"], 600)

    def test_unsupported_preexisting_wildlife_inputs_are_rejected_cleanly(self):
        # Wrong food amount in opening site_sources (exact or uneven site_group split).
        for label, food, sgroup in (
            ("too_little", 250, None),
            ("too_much", 301, None),
            ("uneven_group", 599, [[0, 0], [1, 0]]),
            ("over_group", 601, [[0, 0], [1, 0]]),
        ):
            with self.subTest(amount_case=label):
                bad_book = preexisting_book("boar", food, jitter=0, groups=(), site_group=sgroup)
                with self.assertRaises(ValueError):
                    setup(Match(limit_s=10), seed=1, rules=RULES, book=bad_book)

        # Even valid group split of 2 * 300 = 600 succeeds cleanly.
        ok_group_book = preexisting_book("boar", 600, jitter=0, groups=(), site_group=[[0, 0], [0, -1]])
        wg, _ = setup(Match(limit_s=10), seed=1, rules=RULES, book=ok_group_book)
        audit(wg)
        self.assertEqual(wg.livestock.tally["boar/placed"], 4)

        # Direct w.resource with wrong amount leaves world state untouched.
        w = world()
        before = w.checksum()
        with self.assertRaises(ValueError):
            w.resource("food", (10.5, 10.5), 250, source="boar")
        self.assertEqual(w.checksum(), before)
        self.assertEqual(w.livestock.animals, {})
        self.assertEqual(dict(w.livestock.tally), {})

        # Predator or alias manually added to harvest sources cannot be registered as a food site.
        for bad_source in ("wolf", "javelina"):
            sys_bad = deepcopy(SYSTEMS)
            sys_bad["harvest"]["sources"][bad_source] = deepcopy(sys_bad["harvest"]["sources"]["boar"])
            wb = World(Grid.plain(24, 18), [Slot(1), Slot(2)], rules=RULES, hz=2, systems=sys_bad)
            snap = wb.checksum()
            with self.subTest(bad_source=bad_source), self.assertRaises(ValueError):
                wb.resource("food", (10.5, 10.5), 300, source=bad_source)
            self.assertEqual(wb.checksum(), snap)

        # landscape_sources using a wildlife species is rejected before start.
        bad_land = preexisting_book("boar", 300, groups=())
        bad_land["landscape_sources"] = {**bad_land["landscape_sources"], "food": "boar"}
        with self.assertRaises(ValueError):
            setup(Match(limit_s=10), seed=1, rules=RULES, book=bad_land)

        # farm_sources using a wildlife species is rejected at bind time.
        bad_farm = deepcopy(SYSTEMS)
        bad_farm["harvest"]["farm_sources"] = {"farm": "boar"}
        with self.assertRaises(ValueError):
            World(Grid.plain(24, 18), [Slot(1), Slot(2)], rules=RULES, hz=2, systems=bad_farm)

        # Wildlife harvest source with regrowing supply is rejected at bind time.
        bad_growth = deepcopy(SYSTEMS)
        bad_growth["harvest"]["sources"]["boar"]["growth"] = {
            "mode": "linear", "initial_fraction": 0.5, "rate_per_second": 1.0,
        }
        with self.assertRaises(ValueError):
            World(Grid.plain(24, 18), [Slot(1), Slot(2)], rules=RULES, hz=2, systems=bad_growth)

        # Direct Wildlife.register rejects missing home or duplicate uid.
        w2 = world()
        uid = w2.livestock.add(w2, "boar", (10.5, 10.5))
        with self.assertRaises(ValueError):
            w2.livestock.register(-99, "boar")
        with self.assertRaises(ValueError):
            w2.livestock.register(uid, "boar", (10.5, 10.5))

        # Wildlife.audit catches missing home, inconsistent placed tally, unregistered node, and tampered SHA.
        w_bad_home = w2.fork()
        w_bad_home.livestock.animals[uid].home = None
        with self.assertRaises(AssertionError):
            audit(w_bad_home)

        w_bad_tally = w2.fork()
        w_bad_tally.livestock.tally["boar/placed"] = 0
        with self.assertRaises(AssertionError):
            audit(w_bad_tally)

        w_unreg = w2.fork()
        del w_unreg.livestock.animals[uid]
        w_unreg.livestock.tally["boar/placed"] = 0
        with self.assertRaises(AssertionError):
            audit(w_unreg)

        w_bad_sha = w2.fork()
        w_bad_sha.livestock.provenance = {"kind": "converted", "rules_sha256": "0" * 64}
        with self.assertRaises(AssertionError):
            audit(w_bad_sha)


FROZEN = json.loads((SIM / "tests" / "wildlife_frozen.json").read_text(encoding="utf8"))
