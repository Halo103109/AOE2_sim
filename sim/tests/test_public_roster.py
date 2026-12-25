"""The optional scoreboard adds seat, civilization, age and entry tick, and nothing else."""
from copy import copy, deepcopy
from dataclasses import FrozenInstanceError, asdict, fields, replace
import pickle
from unittest import TestCase

from sim import Grid, Order, Rules, Slot, World, model, wildlife
from sim.economy import audit
from sim.match import Match, openings, setup
from sim.session import Session


INCOMING = {"posture": {}, "projectiles": {}, "incoming": {"threats": "damage", "reactions": True}}
HERD = {"harvest": {}, "livestock": {"speed": .7, "capture_radius": 3}}
SCHEMAS = {
    model.View: None,
    model.SystemsView: {"construction": {}, "exchange": {}, "relations": {}},
    model.LivestockView: HERD,
    model.IncomingView: {"incoming": {}},
    model.LivestockIncomingView: HERD | {"incoming": {}},
    model.ThreatView: {"incoming": {"threats": "damage"}},
    model.LivestockThreatView: HERD | {"incoming": {"threats": "release"}},
    model.ReactionView: INCOMING,
    model.LivestockReactionView: HERD | INCOMING,
}
WILD = wildlife.opening({"systems": {"harvest": {}}})["systems"]
SCHEMAS |= {model.WILDLIFE_VIEWS[base]: {k: v for k, v in SCHEMAS[base].items() if k != "livestock"} | WILD
            for base in model.WILDLIFE_VIEWS}
RULES = Rules.from_dict({"schema": "sim.rules.v1", "label": "roster", "extends": "reference",
                         "civilizations": {k: {"label": k} for k in ("britons", "burmese")}})
START = ((3, "burmese", 1, 0), (9, "britons", 1, 0))


def world(*, roster=True, systems=None, stock=(600, 0, 0, 0), extra=(), **options):
    """Two towns out of sight. Slots are deliberately given in descending order."""
    w = World(Grid.plain(48, 24), [Slot(9, stock=stock, civ="britons"), Slot(3, civ="burmese")],
              rules=RULES, hz=2, systems=systems, public_roster=roster, **options)
    for owner, x in ((3, 6), (9, 40)):
        w.spawn(owner, "town_center", (x, 12))
    for unit in ("mill", (36, 5)), ("lumber_camp", (43, 5)), *extra:
        w.spawn(9, *unit)
    return w


def plain(view):
    data = asdict(view)
    del data["public_roster"]
    return data


class PublicRosterTests(TestCase):
    def test_every_observation_schema_gains_one_immutable_field(self):
        self.assertEqual(set(SCHEMAS), set(model.ROSTER_VIEWS))
        for base, systems in SCHEMAS.items():
            with self.subTest(schema=base.__name__):
                off = world(roster=False, systems=systems).observe(3)
                w = world(systems=systems)
                view = w.observe(3)
                self.assertIs(type(off), base)
                self.assertFalse(hasattr(off, "public_roster"))
                self.assertIsInstance(view, base)
                self.assertIs(getattr(model, type(view).__name__), type(view))
                self.assertEqual([f.name for f in fields(view)],
                                 [f.name for f in fields(base)] + ["public_roster"])
                self.assertEqual(view.public_roster, START)
                self.assertEqual(plain(view), asdict(off))
                with self.assertRaises(FrozenInstanceError):
                    view.public_roster = ()
                self.assertFalse(hasattr(view, "__dict__"))
                for same in (copy(view), deepcopy(view), pickle.loads(pickle.dumps(view)), replace(view)):
                    self.assertIs(type(same), type(view))
                    self.assertEqual(same, view)
                later = replace(view, tick=7)
                self.assertEqual((later.tick, later.public_roster), (7, START))

    def test_real_age_up_is_public_only_from_its_completion_without_sight(self):
        w = world()
        hall, = [u.id for u in w.observe(9).own if u.kind == "town_center"]
        self.assertEqual(w.issue({9: [Order(hall, "research", item="feudal")]}), ((9, hall, ""),))
        due = w.ticks(RULES.techs["feudal"].seconds)
        # The other town is richer, idle and larger. Seat 3 cannot tell them apart.
        idle = world(stock=(9000, 80, 70, 60), extra=[("barracks", (40.5, 19.5))])
        while w.tick < due-1:
            w.step()
            idle.step()
            self.assertEqual(w.observe(3), idle.observe(3))
            self.assertEqual(w.observe(3).public_roster, START)
        branch = w.fork()
        w.step()
        entered = (START[0], (9, "britons", 2, due))
        self.assertEqual(branch.observe(3).public_roster, START)
        for seat in (3, 9):
            self.assertEqual(w.observe(seat).public_roster, entered)
        self.assertFalse(w.observe(3).visible or w.observe(3).memory)
        self.assertEqual((w.observe(3).age, w.observe(9).age), (1, 2))
        w.step()
        self.assertEqual(w.observe(3).public_roster, entered)
        branch.advance(until=w.time)
        self.assertEqual(branch.checksum(), w.checksum())
        audit(w)

    def test_retired_seat_keeps_its_last_row(self):
        w = world(systems={"endgame": {}}, victory="conquest")
        hall, = [u.id for u in w.observe(9).own if u.kind == "town_center"]
        w.advance({9: [Order(hall, "research", item="feudal")]}, until=RULES.techs["feudal"].seconds)
        before = w.observe(3).public_roster
        self.assertEqual(before[1][2:], (2, w.tick))
        self.assertEqual(w.issue({9: [Order(hall, "resign")]}), ((9, hall, ""),))
        w.step()
        self.assertTrue(w.players[9].defeated)
        for seat in (3, 9):
            view = w.observe(seat)
            self.assertEqual(view.active_players, (3,))
            self.assertEqual(view.public_roster, before)

    def test_strict_flag_defaults_off_and_only_enabled_worlds_change_checksum(self):
        def bare(**options):
            return World(Grid.plain(12, 12), [Slot(1)], **options)
        self.assertEqual(bare().checksum(), bare(public_roster=False).checksum())
        self.assertNotEqual(bare().checksum(), bare(public_roster=True).checksum())
        self.assertIs(type(bare().observe(1)), model.View)
        cfg, book = Match(limit_s=20), openings()
        sums = []
        for change in ({}, {"public_roster": False}, {"public_roster": True}):
            w, _ = setup(cfg, book=book | change)
            sums.append(w.checksum())
            self.assertEqual(hasattr(w.observe(1), "public_roster"), change.get("public_roster", False))
        self.assertEqual(sums[0], sums[1])
        self.assertNotEqual(sums[0], sums[2])
        for bad in (None, 0, 1, "true", [], {}):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(ValueError, "public_roster"):
                    bare(public_roster=bad)
                with self.assertRaisesRegex(ValueError, "public_roster"):
                    setup(cfg, book=book | {"public_roster": bad})

    def test_seats_reversal_and_archives_keep_the_same_public_rows(self):
        book = openings() | {"public_roster": True}
        for order in (1, -1):
            cfg = Match(teams=(1, 1, 2)[::order], civs=("britons", "", "burmese")[::order],
                        ages=(1, 3, 2)[::order], limit_s=20, rotation=1)
            rows = tuple((i, civ, age, 0) for i, (civ, age) in enumerate(zip(cfg.civs, cfg.ages), 1))
            for reverse in (False, True):
                w, _ = setup(cfg, book=book, rules=RULES, reverse=reverse)
                self.assertEqual({w.observe(k).public_roster for k in w.players}, {rows})
        options = dict(seed=4, rules=RULES, manual=(1,))
        game, off = (Session.match(cfg, book=b, **options) for b in (book, openings()))
        for g in (game, off):
            for _ in range(3):
                g.step({1: []}, ticks=2)
        # The extra field changes no native decision, only what is recorded.
        self.assertEqual(plain(game.observe(2)), asdict(off.observe(2)))
        self.assertNotEqual(game.checksum, off.checksum)
        loaded = Session.loads(game.dumps(), expected=game.checksum)
        self.assertEqual(loaded.dumps(), game.dumps())
        for copied in (loaded, game.fork()):
            self.assertEqual([copied.observe(k) for k in copied.seats], [game.observe(k) for k in game.seats])
            self.assertEqual(copied.observe(3).public_roster, rows)
